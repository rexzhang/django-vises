import asyncio
import logging
import time
from collections.abc import AsyncIterator
from contextlib import suppress
from dataclasses import FrozenInstanceError, dataclass, field
from typing import Any
from uuid import uuid4

import pytest
import pytest_asyncio
import redis.asyncio as redis_asyncio
import redis.exceptions

from django_vises.db import redis_set, redis_stream
from django_vises.db.redis_set import DEFAULT_REDIS_URI as REDIS_SET_DEFAULT_URI
from django_vises.db.redis_stream import (
    DEFAULT_REDIS_URI,
    GroupInfo,
    PendingEntry,
    PendingSummary,
    RedisStream,
    RedisStreamConsumer,
    RedisStreamProducer,
    StreamEntry,
)

from .common import REDIS_URI

_STREAM_PREFIX = "test:redis_stream"
_KEY = b"k"
_VALUE = b"payload"
_TAG_KEY = b"tag"
_TAG_VALUE = b"v1"
_BINARY_KEY = b"bin"
_BINARY_VALUE = b"\x00\xff"
_FIELDS_ONE = {_KEY: _VALUE}
_FIELDS_TWO = {_KEY: _VALUE, _TAG_KEY: _TAG_VALUE}
_GROUP_NAME = "g-test"
_CONSUMER_A = "consumer-a"
_CONSUMER_B = "consumer-b"
_MISSING_GROUP = "missing-group"
_SCRIPTED_STREAM = "scripted-stream"
_BLOCK_SHORT_MS = 10
_WAIT_SHORT_SECONDS = 0.01
_HIGH_WATER = 10
_LOW_WATER = 5
_BATCH_SIZE = 10
_MAX_LENGTH = 2
_LOG_CREATED = "创建成功"
_LOG_EXISTS = "已存在"
_LOG_PAUSE = "队列背压暂停"
_LOG_RESUME = "队列背压恢复"
_LOG_CANCEL = "等待被取消"
_READ_AFTER_BLOCK_MS = 2000
_READ_SOCKET_TIMEOUT_SECONDS = 5
_READY_TIMEOUT_SECONDS = 1.0
_READY_POLL_SECONDS = 0.01
_READ_AFTER_OUTER_TIMEOUT_SECONDS = 6.0
_READER_CLIENT_PREFIX = "test-reader"
_ENTRY_ID_1_0 = b"1-0"
_ENTRY_ID_1_1 = b"1-1"
_ENTRY_ID_1_2 = b"1-2"
_ENTRY_ID_2_0 = b"2-0"
_ENTRY_ID_2_1 = b"2-1"
_ENTRY_ID_2_2 = b"2-2"
_ENTRY_ID_3_3 = b"3-3"
_ENTRY_ID_4_4 = b"4-4"
_ENTRY_ID_5_5 = b"5-5"
_ENTRY_ID_9_1 = b"9-1"
_ENTRY_ID_9_2 = b"9-2"


@dataclass
class _StreamContext:
    raw_client: Any
    stream_name: str
    instances: list[RedisStream] = field(default_factory=list)

    def track[T: RedisStream](self, instance: T) -> T:
        self.instances.append(instance)
        return instance

    def stream(self) -> RedisStream:
        return self.track(RedisStream(self.stream_name, redis_uri=REDIS_URI))

    def producer(self, *, max_length: int | None = None) -> RedisStreamProducer:
        return self.track(
            RedisStreamProducer(
                self.stream_name,
                redis_uri=REDIS_URI,
                max_length=max_length,
            )
        )

    def consumer(
        self,
        *,
        group_name: str = _GROUP_NAME,
        consumer_name: str = _CONSUMER_A,
        read_count: int = _BATCH_SIZE,
        block_milliseconds: int | None = _BLOCK_SHORT_MS,
    ) -> RedisStreamConsumer:
        return self.track(
            RedisStreamConsumer(
                self.stream_name,
                group_name=group_name,
                consumer_name=consumer_name,
                redis_uri=REDIS_URI,
                read_count=read_count,
                block_milliseconds=block_milliseconds,
            )
        )

    async def aclose_all(self) -> None:
        for instance in self.instances:
            await instance.aclose()


@dataclass(frozen=True)
class _RecordedCall:
    name: str
    args: tuple[object, ...]
    kwargs: dict[str, object]


class RecordingClient:
    def __init__(self, client: Any) -> None:
        self._client = client
        self.calls: list[_RecordedCall] = []

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self._client, name)
        if not callable(attr):
            return attr

        def record(*args: object, **kwargs: object) -> object:
            self.calls.append(_RecordedCall(name, args, kwargs))
            return attr(*args, **kwargs)

        return record


class _ScriptedPipeline:
    def __init__(self) -> None:
        self.xadd_calls: list[dict[str, object]] = []
        self.execute_calls = 0

    async def __aenter__(self) -> "_ScriptedPipeline":
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    def xadd(self, **kwargs: object) -> "_ScriptedPipeline":
        self.xadd_calls.append(kwargs)
        return self

    async def execute(self) -> list[bytes]:
        self.execute_calls += 1
        return [f"{index}-0".encode() for index in range(1, len(self.xadd_calls) + 1)]


class _ScriptedPipelineClient:
    def __init__(self) -> None:
        self.transactions: list[bool] = []
        self.pipelines: list[_ScriptedPipeline] = []

    def pipeline(
        self, transaction: bool = True, shard_hint: object = None
    ) -> _ScriptedPipeline:
        self.transactions.append(transaction)
        pipeline = _ScriptedPipeline()
        self.pipelines.append(pipeline)
        return pipeline


class _ScriptedReadClient:
    def __init__(
        self,
        *,
        xreadgroup_response: object = None,
        xrange_response: object = None,
        xrevrange_response: object = None,
        xread_response: object = None,
    ) -> None:
        self.xreadgroup_response = xreadgroup_response
        self.xrange_response = xrange_response
        self.xrevrange_response = xrevrange_response
        self.xread_response = xread_response

    async def xreadgroup(self, **kwargs: object) -> object:
        return self.xreadgroup_response

    async def xrange(self, *args: object, **kwargs: object) -> object:
        return self.xrange_response

    async def xrevrange(self, *args: object, **kwargs: object) -> object:
        return self.xrevrange_response

    async def xread(self, *args: object, **kwargs: object) -> object:
        return self.xread_response


class _ScriptedXlenProducer(RedisStreamProducer):
    def __init__(self, xlen_sequence: list[int]) -> None:
        super().__init__(_SCRIPTED_STREAM, redis_uri=REDIS_URI)
        self._sequence = xlen_sequence
        self._index = 0
        self.xlen_calls = 0

    async def xlen(self) -> int:
        self.xlen_calls += 1
        value = self._sequence[min(self._index, len(self._sequence) - 1)]
        self._index += 1
        return value


class _ScriptedPendingConsumer(RedisStreamConsumer):
    def __init__(self, reads: list[list[StreamEntry]]) -> None:
        super().__init__(
            _SCRIPTED_STREAM,
            group_name=_GROUP_NAME,
            consumer_name=_CONSUMER_A,
            redis_uri=REDIS_URI,
            block_milliseconds=_BLOCK_SHORT_MS,
        )
        self._reads = reads
        self._index = 0
        self.read_calls = 0

    async def _read_pending_page(self, batch_size: int) -> list[StreamEntry]:
        del batch_size
        self.read_calls += 1
        if self._index < len(self._reads):
            batch = self._reads[self._index]
        else:
            batch = self._reads[-1]
        self._index += 1
        return batch


def _entry(entry_id: bytes, fields: dict[bytes, bytes] | None = None) -> StreamEntry:
    return StreamEntry(entry_id=entry_id, fields=fields if fields is not None else {})


@dataclass
class _NotifyRecorder:
    notified: list[tuple[str, str]] = field(default_factory=list)

    async def __call__(self, stream_name: str, action: str) -> None:
        self.notified.append((stream_name, action))


@pytest.fixture
def notify_recorder() -> _NotifyRecorder:
    return _NotifyRecorder()


def _append_query_params(uri: str, params: str) -> str:
    separator = "&" if "?" in uri else "?"
    return f"{uri}{separator}{params}"


async def _wait_for_blocked_client(client: Any, client_name: str) -> None:
    deadline = time.monotonic() + _READY_TIMEOUT_SECONDS
    while True:
        clients = await client.client_list()
        if any(
            row.get("name") == client_name
            and row.get("cmd") == "xread"
            and "b" in row.get("flags", "")
            for row in clients
        ):
            return
        if time.monotonic() >= deadline:
            raise AssertionError(f"客户端 {client_name} 未在期限内进入阻塞")
        await asyncio.sleep(_READY_POLL_SECONDS)


@pytest_asyncio.fixture
async def raw_client() -> AsyncIterator[Any]:
    client = redis_asyncio.from_url(REDIS_URI)
    try:
        yield client
    finally:
        await client.aclose()


@pytest_asyncio.fixture
async def ctx(raw_client: Any) -> AsyncIterator[_StreamContext]:
    context = _StreamContext(raw_client, f"{_STREAM_PREFIX}:{uuid4().hex}")
    try:
        yield context
    finally:
        await context.aclose_all()
        await raw_client.delete(context.stream_name)


class TestExportsAndConstruction:
    def test_default_redis_uri_matches_redis_set(self) -> None:
        assert DEFAULT_REDIS_URI == REDIS_SET_DEFAULT_URI
        assert redis_stream.DEFAULT_REDIS_URI is redis_set.DEFAULT_REDIS_URI

    def test_all_exports_exact(self) -> None:
        assert set(redis_stream.__all__) == {
            "DEFAULT_REDIS_URI",
            "StreamEntry",
            "PendingEntry",
            "PendingSummary",
            "GroupInfo",
            "RedisStream",
            "RedisStreamProducer",
            "RedisStreamConsumer",
        }

    def test_dataclass_fields(self) -> None:
        stream_entry = StreamEntry(_ENTRY_ID_1_1, {_KEY: _VALUE})
        pending_entry = PendingEntry(_ENTRY_ID_1_1, _CONSUMER_A, 12, 3)
        pending_summary = PendingSummary(
            2, _ENTRY_ID_1_1, _ENTRY_ID_2_0, {_CONSUMER_A: 2}
        )
        group_info = GroupInfo(_GROUP_NAME, 1, 2, _ENTRY_ID_2_0, 2, 0)

        assert stream_entry == StreamEntry(
            entry_id=_ENTRY_ID_1_1, fields={_KEY: _VALUE}
        )
        assert pending_entry.idle_ms == 12
        assert pending_entry.delivery_count == 3
        assert pending_summary.pending_count == 2
        assert pending_summary.consumer_counts == {_CONSUMER_A: 2}
        assert group_info.consumer_count == 1
        assert group_info.pending_count == 2
        assert group_info.entries_read == 2
        assert group_info.lag == 0

    @pytest.mark.parametrize(
        ("instance", "field_name", "value"),
        [
            (
                StreamEntry(_ENTRY_ID_1_1, {_KEY: _VALUE}),
                "entry_id",
                _ENTRY_ID_2_1,
            ),
            (
                PendingEntry(_ENTRY_ID_1_1, _CONSUMER_A, 12, 3),
                "consumer",
                _CONSUMER_B,
            ),
            (
                PendingSummary(2, _ENTRY_ID_1_1, _ENTRY_ID_2_0, {_CONSUMER_A: 2}),
                "pending_count",
                3,
            ),
            (
                GroupInfo(_GROUP_NAME, 1, 2, _ENTRY_ID_2_0, 2, 0),
                "consumer_count",
                2,
            ),
        ],
    )
    def test_dataclass_fields_cannot_be_reassigned(
        self, instance: object, field_name: str, value: object
    ) -> None:
        with pytest.raises(FrozenInstanceError):
            setattr(instance, field_name, value)

    async def test_properties_and_repr_emit_no_commands(
        self, ctx: _StreamContext, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        proxy = RecordingClient(ctx.raw_client)
        monkeypatch.setattr(redis_stream, "AsyncRedis", lambda **kwargs: proxy)

        stream = ctx.stream()
        producer = ctx.producer(max_length=_MAX_LENGTH)
        consumer = ctx.consumer()

        assert stream.stream_name == ctx.stream_name
        assert stream.redis_uri == REDIS_URI
        assert producer.max_length == _MAX_LENGTH
        assert consumer.group_name == _GROUP_NAME
        assert consumer.consumer_name == _CONSUMER_A
        assert repr(stream) == f"RedisStream(stream_name={ctx.stream_name!r})"
        assert repr(producer) == (
            f"RedisStreamProducer(stream_name={ctx.stream_name!r})"
        )
        assert repr(consumer) == (
            f"RedisStreamConsumer(stream_name={ctx.stream_name!r})"
        )
        assert proxy.calls == []

    async def test_constructor_does_not_change_existing_stream(
        self, ctx: _StreamContext, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        await ctx.raw_client.xadd(ctx.stream_name, _FIELDS_ONE)
        proxy = RecordingClient(ctx.raw_client)
        monkeypatch.setattr(redis_stream, "AsyncRedis", lambda **kwargs: proxy)

        producer = ctx.producer()
        consumer = ctx.consumer()
        stream = ctx.stream()

        assert producer.stream_name == ctx.stream_name
        assert consumer.stream_name == ctx.stream_name
        assert stream.stream_name == ctx.stream_name
        assert proxy.calls == []
        assert await ctx.raw_client.xlen(ctx.stream_name) == 1
        assert await ctx.raw_client.xrange(ctx.stream_name) != []

    def test_constructor_rejects_invalid_names_and_values(self) -> None:
        for value in ("", None, 123, b"stream"):
            with pytest.raises(ValueError):
                RedisStream(value, redis_uri=REDIS_URI)

        for value in ("", None, 123):
            with pytest.raises(ValueError):
                RedisStreamProducer(value, redis_uri=REDIS_URI)
            with pytest.raises(ValueError):
                RedisStreamConsumer(
                    value,
                    group_name=_GROUP_NAME,
                    consumer_name=_CONSUMER_A,
                    redis_uri=REDIS_URI,
                )

        for value in ("", None, 123):
            with pytest.raises(ValueError):
                RedisStreamConsumer(
                    "s",
                    group_name=value,
                    consumer_name=_CONSUMER_A,
                    redis_uri=REDIS_URI,
                )
            with pytest.raises(ValueError):
                RedisStreamConsumer(
                    "s",
                    group_name=_GROUP_NAME,
                    consumer_name=value,
                    redis_uri=REDIS_URI,
                )

        for value in (0, -1, True, False, 1.5, "1"):
            with pytest.raises(ValueError):
                RedisStreamProducer("s", redis_uri=REDIS_URI, max_length=value)
            with pytest.raises(ValueError):
                RedisStreamConsumer(
                    "s",
                    group_name=_GROUP_NAME,
                    consumer_name=_CONSUMER_A,
                    redis_uri=REDIS_URI,
                    read_count=value,
                )
        for value in (-1, True, False, 1.5, "1"):
            with pytest.raises(ValueError):
                RedisStreamConsumer(
                    "s",
                    group_name=_GROUP_NAME,
                    consumer_name=_CONSUMER_A,
                    redis_uri=REDIS_URI,
                    block_milliseconds=value,
                )

    def test_constructor_rejects_invalid_args_before_pool(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def fail_pool(*args: object, **kwargs: object) -> object:
            raise AssertionError("pool should not be created")

        monkeypatch.setattr(redis_stream, "ConnectionPool", fail_pool)
        with pytest.raises(ValueError):
            RedisStream("", redis_uri=REDIS_URI)
        with pytest.raises(ValueError):
            RedisStreamProducer("s", redis_uri=REDIS_URI, max_length=0)
        with pytest.raises(ValueError):
            RedisStreamConsumer(
                "s",
                group_name="",
                consumer_name=_CONSUMER_A,
                redis_uri=REDIS_URI,
            )
        base = REDIS_URI.rstrip("/")
        for option in (
            "?decode_responses=true",
            "?decode_responses=false",
            "?protocol=3",
        ):
            with pytest.raises(ValueError):
                RedisStream("s", redis_uri=f"{base}/0{option}")
        with pytest.raises(ValueError):
            RedisStream("s", redis_uri="http://localhost:6379/0")

    async def test_uri_response_options_rejected_and_valid_options_accepted(
        self, ctx: _StreamContext
    ) -> None:
        base = REDIS_URI.rstrip("/")
        for option in (
            "?decode_responses=true",
            "?decode_responses=false",
            "?protocol=3",
        ):
            with pytest.raises(ValueError):
                RedisStream("s", redis_uri=f"{base}/0{option}")

        for uri in (f"{base}/0", f"{base}/0?protocol=2"):
            stream = ctx.track(RedisStream(ctx.stream_name, redis_uri=uri))
            assert stream.stream_name == ctx.stream_name
            connection_kwargs = stream._connection_pool.connection_kwargs
            assert connection_kwargs["protocol"] == 2
            assert connection_kwargs["decode_responses"] is False
            assert (await stream._client().client_info())["resp"] == "2"

    async def test_uri_connection_classes_and_lazy_pool(
        self, ctx: _StreamContext
    ) -> None:
        rediss = ctx.track(
            RedisStream(ctx.stream_name, redis_uri="rediss://localhost:6379/1")
        )
        unix = ctx.track(
            RedisStream(
                ctx.stream_name,
                redis_uri="unix:///tmp/redis.sock?db=2",
            )
        )

        assert rediss._connection_pool.connection_class is redis_asyncio.SSLConnection
        assert (
            unix._connection_pool.connection_class
            is redis_asyncio.UnixDomainSocketConnection
        )
        for stream in (rediss, unix):
            assert stream._connection_pool._available_connections == []
            assert stream._connection_pool._in_use_connections == set()

    async def test_block_milliseconds_none_and_zero_are_valid(
        self, ctx: _StreamContext
    ) -> None:
        for value in (None, 0):
            consumer = ctx.track(
                RedisStreamConsumer(
                    ctx.stream_name,
                    group_name=_GROUP_NAME,
                    consumer_name=_CONSUMER_A,
                    redis_uri=REDIS_URI,
                    block_milliseconds=value,
                )
            )
            assert consumer.group_name == _GROUP_NAME


class TestLifecycle:
    async def test_aclose_is_idempotent(self, ctx: _StreamContext) -> None:
        producer = ctx.producer()
        consumer = ctx.consumer()
        await producer.aclose()
        await producer.aclose()
        await consumer.aclose()
        await consumer.aclose()

    async def test_async_context_manager_closes_and_propagates(self) -> None:
        class _TrackingStream(RedisStream):
            def __init__(self, stream_name: str) -> None:
                super().__init__(stream_name, redis_uri=REDIS_URI)
                self.closed = 0

            async def aclose(self) -> None:
                self.closed += 1
                await super().aclose()

        stream = _TrackingStream("tracking-stream")
        async with stream as entered:
            assert entered is stream
        assert stream.closed == 1

        failing = _TrackingStream("failing-stream")
        with pytest.raises(RuntimeError):
            async with failing as entered:
                assert entered is failing
                raise RuntimeError("boom")
        assert failing.closed == 1


class TestParameterValidation:
    async def test_iter_pending_validates_immediately(
        self, ctx: _StreamContext
    ) -> None:
        consumer = ctx.consumer()
        for value in (0, -1, True, False, 1.5, "10"):
            with pytest.raises(ValueError):
                consumer.iter_pending(value)
        iterator = consumer.iter_pending(1)
        assert hasattr(iterator, "__anext__")

    async def test_claim_orphans_validates(self, ctx: _StreamContext) -> None:
        consumer = ctx.consumer()
        for value in (-1, True, False, 1.5, "0"):
            with pytest.raises(ValueError):
                await consumer.claim_orphans(min_idle_ms=value, count=_BATCH_SIZE)
        for value in (0, -1, True, False, 1.5, "1"):
            with pytest.raises(ValueError):
                await consumer.claim_orphans(min_idle_ms=0, count=value)

    async def test_read_range_validates(self, ctx: _StreamContext) -> None:
        stream = ctx.stream()
        for bad_start in ("", None, 1):
            with pytest.raises(ValueError):
                await stream.read_range(start=bad_start)
            with pytest.raises(ValueError):
                await stream.read_range(end=bad_start)
        for value in (0, -1, True, False, 1.5, "1"):
            with pytest.raises(ValueError):
                await stream.read_range(count=value)
        for value in (1, "true", None):
            with pytest.raises(ValueError):
                await stream.read_range(reverse=value)

    async def test_read_after_validates(self, ctx: _StreamContext) -> None:
        stream = ctx.stream()
        for bad_last in ("", None, 1):
            with pytest.raises(ValueError):
                await stream.read_after(bad_last)
        for value in (0, -1, True, False, 1.5, "1"):
            with pytest.raises(ValueError):
                await stream.read_after("0", count=value)
        for value in (-1, True, False, 1.5, "0"):
            with pytest.raises(ValueError):
                await stream.read_after("0", block_milliseconds=value)

    async def test_trim_validates(self, ctx: _StreamContext) -> None:
        stream = ctx.stream()
        with pytest.raises(ValueError):
            await stream.trim()
        with pytest.raises(ValueError):
            await stream.trim(max_length=1, min_id="0")
        for value in (0, -1, True, False, 1.5, "1"):
            with pytest.raises(ValueError):
                await stream.trim(max_length=value)
        for value in ("", None, 1, b"0"):
            with pytest.raises(ValueError):
                await stream.trim(min_id=value)
        for value in (1, "true", None):
            with pytest.raises(ValueError):
                await stream.trim(max_length=1, approximate=value)
        for value in (0, -1, True, False, 1.5, "1"):
            with pytest.raises(ValueError):
                await stream.trim(max_length=1, limit=value)
        with pytest.raises(ValueError):
            await stream.trim(max_length=1, approximate=False, limit=1)

    async def test_pending_entries_validates(self, ctx: _StreamContext) -> None:
        consumer = ctx.consumer()
        for value in (0, -1, True, False, 1.5, "1"):
            with pytest.raises(ValueError):
                await consumer.pending_entries(count=value)
        for value in (-1, True, False, 1.5, "0"):
            with pytest.raises(ValueError):
                await consumer.pending_entries(count=1, min_idle_ms=value)
        for value in ("", 1, b"c"):
            with pytest.raises(ValueError):
                await consumer.pending_entries(count=1, consumer_name=value)

    async def test_group_start_id_validates(self, ctx: _StreamContext) -> None:
        consumer = ctx.consumer()
        for value in ("", None, 1):
            with pytest.raises(ValueError):
                await consumer.ensure_group(value)
            with pytest.raises(ValueError):
                await consumer.reset_group(value)

    async def test_wait_capacity_validates(self, ctx: _StreamContext) -> None:
        producer = ctx.track(_ScriptedXlenProducer([0]))
        for value in (0, -1, True, False, 1.5, "10"):
            with pytest.raises(ValueError):
                await producer.wait_capacity(high_water=value)
        for value in (0, -1, True, False, 1.5, "5"):
            with pytest.raises(ValueError):
                await producer.wait_capacity(high_water=_HIGH_WATER, low_water=value)
        with pytest.raises(ValueError):
            await producer.wait_capacity(
                high_water=_HIGH_WATER, low_water=_HIGH_WATER + 1
            )
        for value in (
            0,
            -1,
            True,
            False,
            float("nan"),
            float("inf"),
            float("-inf"),
            "1",
            None,
            10**400,
        ):
            with pytest.raises(ValueError):
                await producer.wait_capacity(high_water=_HIGH_WATER, wait_seconds=value)
        assert producer.xlen_calls == 0
        assert (
            await producer.wait_capacity(high_water=_HIGH_WATER, wait_seconds=1) is True
        )

    async def test_add_and_entry_ids_validate_before_commands(
        self, ctx: _StreamContext, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        proxy = RecordingClient(ctx.raw_client)
        monkeypatch.setattr(redis_stream, "AsyncRedis", lambda **kwargs: proxy)
        producer = ctx.producer()
        consumer = ctx.consumer()
        stream = ctx.stream()

        invalid_fields = [{}, {_KEY: "str"}, {"str": _VALUE}, None, [_KEY]]
        for fields in invalid_fields:
            with pytest.raises(ValueError):
                await producer.add(fields)
        with pytest.raises(ValueError):
            await producer.add_batch([_FIELDS_ONE, {}])
        with pytest.raises(ValueError):
            await producer.add_batch([_FIELDS_ONE, {_KEY: "str"}])
        for fields_list in (
            None,
            "invalid",
            b"invalid",
            bytearray(b"invalid"),
            (_FIELDS_ONE for _ in range(1)),
            [_FIELDS_ONE, None],
        ):
            with pytest.raises(ValueError):
                await producer.add_batch(fields_list)
        assert await producer.add_batch([]) == []
        assert await producer.add_batch(()) == []

        for call in (
            lambda: stream.delete(_ENTRY_ID_1_0),
            lambda: stream.delete([_ENTRY_ID_1_0, ""]),
            lambda: stream.delete([b""]),
            lambda: consumer.ack("1-0"),
            lambda: consumer.ack([_ENTRY_ID_1_0, "2-0"]),
            lambda: consumer.ackdel(_ENTRY_ID_1_0),
            lambda: consumer.ackdel([1]),
        ):
            with pytest.raises(ValueError):
                result = call()
                await result if hasattr(result, "__await__") else result
        assert await stream.delete([]) == 0
        assert await consumer.ack([]) == 0
        assert await consumer.ackdel([]) is None
        assert proxy.calls == []


class TestRealRedisStreamOperations:
    async def test_xlen_and_range_operations(self, ctx: _StreamContext) -> None:
        producer = ctx.producer()
        stream = ctx.stream()

        assert await stream.xlen() == 0
        first_id = await producer.add(_FIELDS_ONE)
        second_id = await producer.add(_FIELDS_TWO)
        third_id = await producer.add({_KEY: b"third"})
        assert await stream.xlen() == 3

        entries = await stream.read_range()
        assert [entry.entry_id for entry in entries] == [
            first_id,
            second_id,
            third_id,
        ]
        assert entries[0].fields == _FIELDS_ONE
        assert entries[1].fields == _FIELDS_TWO

        limited = await stream.read_range(count=2)
        assert [entry.entry_id for entry in limited] == [first_id, second_id]

        reversed_entries = await stream.read_range(reverse=True)
        assert [entry.entry_id for entry in reversed_entries] == [
            third_id,
            second_id,
            first_id,
        ]

        bounded = await stream.read_range(
            start=first_id.decode("ascii"),
            end=second_id.decode("ascii"),
        )
        assert [entry.entry_id for entry in bounded] == [first_id, second_id]

        exclusive = await stream.read_range(start=f"({first_id.decode()}")
        assert [entry.entry_id for entry in exclusive] == [second_id, third_id]

        missing = ctx.track(
            RedisStream(f"{_STREAM_PREFIX}:{uuid4().hex}", redis_uri=REDIS_URI)
        )
        assert await missing.read_range() == []

    async def test_read_after_real_redis(self, ctx: _StreamContext) -> None:
        producer = ctx.producer()
        stream = ctx.stream()
        first_id = await producer.add(_FIELDS_ONE)
        second_id = await producer.add(_FIELDS_TWO)

        entries = await stream.read_after("0")
        assert [entry.entry_id for entry in entries] == [first_id, second_id]

        limited = await stream.read_after(first_id.decode("ascii"), count=1)
        assert [entry.entry_id for entry in limited] == [second_id]

        assert await stream.read_after("$") == []
        third_id = await producer.add({_KEY: b"third"})
        new_entries = await stream.read_after(second_id.decode("ascii"))
        assert [entry.entry_id for entry in new_entries] == [third_id]

        assert await stream.read_after("$", block_milliseconds=_BLOCK_SHORT_MS) == []

        missing = ctx.track(
            RedisStream(f"{_STREAM_PREFIX}:{uuid4().hex}", redis_uri=REDIS_URI)
        )
        assert await missing.read_after("0") == []
        assert await missing.read_after("0", block_milliseconds=_BLOCK_SHORT_MS) == []

    async def test_read_after_dollar_reads_only_subsequent_entries(
        self, ctx: _StreamContext
    ) -> None:
        producer = ctx.producer()
        await producer.add(_FIELDS_ONE)
        client_name = f"{_READER_CLIENT_PREFIX}-{uuid4().hex}"
        reader_uri = _append_query_params(
            REDIS_URI,
            f"client_name={client_name}"
            f"&socket_timeout={_READ_SOCKET_TIMEOUT_SECONDS}",
        )
        reader = ctx.track(RedisStream(ctx.stream_name, redis_uri=reader_uri))
        task = asyncio.create_task(
            reader.read_after("$", block_milliseconds=_READ_AFTER_BLOCK_MS)
        )
        try:
            await _wait_for_blocked_client(ctx.raw_client, client_name)
            new_id = await producer.add(_FIELDS_TWO)
            entries = await asyncio.wait_for(
                task, timeout=_READ_AFTER_OUTER_TIMEOUT_SECONDS
            )
        finally:
            if not task.done():
                task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await task
        assert entries == [StreamEntry(new_id, _FIELDS_TWO)]

    async def test_add_batch_returns_ordered_ids_and_raw_bytes_roundtrip(
        self, ctx: _StreamContext
    ) -> None:
        producer = ctx.producer()
        fields_list = [
            _FIELDS_ONE,
            _FIELDS_TWO,
            {_BINARY_KEY: _BINARY_VALUE},
        ]

        ids = await producer.add_batch(fields_list)

        assert len(ids) == 3
        assert all(isinstance(entry_id, bytes) for entry_id in ids)
        raw_entries = await ctx.raw_client.xrange(ctx.stream_name)
        assert [entry_id for entry_id, _ in raw_entries] == ids
        assert [fields for _, fields in raw_entries] == fields_list
        assert await producer.add_batch([]) == []
        assert await producer.add(_FIELDS_ONE) not in ids
        assert await producer.xlen() == 4

    async def test_add_spy_maxlen_without_explicit_approximate(
        self, ctx: _StreamContext, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        proxy = RecordingClient(ctx.raw_client)
        monkeypatch.setattr(redis_stream, "AsyncRedis", lambda **kwargs: proxy)
        producer = ctx.producer(max_length=_MAX_LENGTH)

        entry_id = await producer.add(_FIELDS_ONE)

        assert isinstance(entry_id, bytes)
        assert [call.name for call in proxy.calls] == ["xadd"]
        kwargs = proxy.calls[0].kwargs
        assert kwargs["maxlen"] == _MAX_LENGTH
        assert "approximate" not in kwargs
        assert kwargs["fields"] == _FIELDS_ONE
        raw_entries = await ctx.raw_client.xrange(ctx.stream_name)
        assert raw_entries == [(entry_id, _FIELDS_ONE)]

    async def test_add_batch_uses_non_transactional_pipeline(
        self, ctx: _StreamContext, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake_client = _ScriptedPipelineClient()
        monkeypatch.setattr(redis_stream, "AsyncRedis", lambda **kwargs: fake_client)
        producer = ctx.producer(max_length=_MAX_LENGTH)

        ids = await producer.add_batch([_FIELDS_ONE, _FIELDS_TWO])

        assert ids == [_ENTRY_ID_1_0, _ENTRY_ID_2_0]
        assert fake_client.transactions == [False]
        assert len(fake_client.pipelines) == 1
        pipeline = fake_client.pipelines[0]
        assert pipeline.execute_calls == 1
        assert len(pipeline.xadd_calls) == 2
        assert all(
            call["maxlen"] == _MAX_LENGTH and "approximate" not in call
            for call in pipeline.xadd_calls
        )

        assert await producer.add_batch([]) == []
        assert len(fake_client.pipelines) == 1

    async def test_delete_returns_count_and_keeps_pel(
        self, ctx: _StreamContext
    ) -> None:
        producer = ctx.producer()
        consumer = ctx.consumer()
        await consumer.ensure_group()
        first_id = await producer.add(_FIELDS_ONE)
        second_id = await producer.add(_FIELDS_TWO)
        assert len(await consumer.read_new()) == 2

        assert await ctx.stream().delete([first_id]) == 1
        assert await ctx.stream().delete([first_id]) == 0
        assert await ctx.stream().delete([]) == 0
        assert await ctx.stream().xlen() == 1
        pending = await ctx.raw_client.xpending(ctx.stream_name, _GROUP_NAME)
        assert pending["pending"] == 2
        assert await ctx.stream().delete([second_id]) == 1
        assert await ctx.stream().xlen() == 0

    async def test_trim_by_max_length_and_min_id(self, ctx: _StreamContext) -> None:
        producer = ctx.producer()
        stream = ctx.stream()
        ids = [await producer.add({_KEY: str(index).encode()}) for index in range(4)]

        removed = await stream.trim(max_length=2, approximate=False)
        assert removed == 2
        assert await stream.xlen() == 2
        remaining = await stream.read_range()
        assert [entry.entry_id for entry in remaining] == ids[2:]

        extra_ids = [
            await producer.add({_KEY: b"extra-1"}),
            await producer.add({_KEY: b"extra-2"}),
        ]
        removed_by_min = await stream.trim(
            min_id=extra_ids[0].decode("ascii"), approximate=False
        )
        assert removed_by_min == 2
        remaining = await stream.read_range()
        assert [entry.entry_id for entry in remaining] == extra_ids

        missing = ctx.track(
            RedisStream(f"{_STREAM_PREFIX}:{uuid4().hex}", redis_uri=REDIS_URI)
        )
        assert await missing.trim(max_length=1, approximate=False) == 0

    async def test_trim_spy_and_preserves_pel(
        self, ctx: _StreamContext, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        producer = ctx.producer()
        consumer = ctx.consumer()
        await consumer.ensure_group()
        await producer.add(_FIELDS_ONE)
        await producer.add(_FIELDS_TWO)
        assert len(await consumer.read_new()) == 2

        proxy = RecordingClient(ctx.raw_client)
        monkeypatch.setattr(redis_stream, "AsyncRedis", lambda **kwargs: proxy)
        stream = ctx.stream()
        trimmed = await stream.trim(max_length=1, approximate=True, limit=1)

        assert isinstance(trimmed, int)
        assert [call.name for call in proxy.calls] == ["xtrim"]
        kwargs = proxy.calls[0].kwargs
        assert kwargs["maxlen"] == 1
        assert kwargs["approximate"] is True
        assert kwargs["limit"] == 1
        assert "ref_policy" not in kwargs
        pending = await ctx.raw_client.xpending(ctx.stream_name, _GROUP_NAME)
        assert pending["pending"] == 2

    async def test_fake_client_normalizes_empty_fields(
        self, ctx: _StreamContext, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        stream_bytes = ctx.stream_name.encode()
        fake_client = _ScriptedReadClient(
            xrange_response=[(_ENTRY_ID_1_1, {}), (_ENTRY_ID_2_2, _FIELDS_ONE)],
            xrevrange_response=[(_ENTRY_ID_2_2, _FIELDS_ONE), (_ENTRY_ID_1_1, {})],
            xread_response=[(stream_bytes, [(_ENTRY_ID_3_3, {})])],
            xreadgroup_response=[
                (stream_bytes, [(_ENTRY_ID_4_4, {}), (_ENTRY_ID_5_5, _FIELDS_TWO)])
            ],
        )
        monkeypatch.setattr(redis_stream, "AsyncRedis", lambda **kwargs: fake_client)
        stream = ctx.stream()
        consumer = ctx.consumer()

        assert await stream.read_range() == [
            StreamEntry(_ENTRY_ID_1_1, {}),
            StreamEntry(_ENTRY_ID_2_2, _FIELDS_ONE),
        ]
        assert await stream.read_range(reverse=True) == [
            StreamEntry(_ENTRY_ID_2_2, _FIELDS_ONE),
            StreamEntry(_ENTRY_ID_1_1, {}),
        ]
        assert await stream.read_after("0") == [StreamEntry(_ENTRY_ID_3_3, {})]
        assert await consumer.read_new() == [
            StreamEntry(_ENTRY_ID_4_4, {}),
            StreamEntry(_ENTRY_ID_5_5, _FIELDS_TWO),
        ]

    async def test_ensure_group_zero_busygroup_and_logs(
        self, ctx: _StreamContext, caplog: pytest.LogCaptureFixture
    ) -> None:
        producer = ctx.producer()
        consumer = ctx.consumer()
        await producer.add(_FIELDS_ONE)

        with caplog.at_level(logging.INFO, logger=redis_stream.__name__):
            await consumer.ensure_group()
            await consumer.ensure_group()

        messages = [
            record.getMessage()
            for record in caplog.records
            if record.name == redis_stream.__name__
        ]
        assert len(messages) == 2
        assert any(_LOG_CREATED in message for message in messages)
        assert any(_LOG_EXISTS in message for message in messages)
        assert all(_GROUP_NAME in message for message in messages)

        entries = await consumer.read_new()
        assert len(entries) == 1
        assert entries[0].fields == _FIELDS_ONE
        await consumer.ackdel([entries[0].entry_id])
        assert (await consumer.pending_summary()).pending_count == 0

    async def test_ensure_group_dollar_skips_existing_messages(
        self, ctx: _StreamContext
    ) -> None:
        producer = ctx.producer()
        consumer = ctx.consumer()
        await producer.add(_FIELDS_ONE)
        await consumer.ensure_group(start_id="$")
        new_id = await producer.add(_FIELDS_TWO)

        entries = await consumer.read_new()
        assert len(entries) == 1
        assert entries[0].entry_id == new_id
        assert entries[0].fields == _FIELDS_TWO
        assert await ctx.stream().xlen() == 2

    async def test_read_new_order_timeout_and_nonblocking(
        self, ctx: _StreamContext
    ) -> None:
        producer = ctx.producer()
        consumer = ctx.consumer()
        await consumer.ensure_group()
        ids = [
            await producer.add({_KEY: b"a"}),
            await producer.add({_KEY: b"b"}),
        ]

        entries = await consumer.read_new()
        assert [entry.entry_id for entry in entries] == ids
        assert [entry.fields[_KEY] for entry in entries] == [b"a", b"b"]
        assert await consumer.read_new() == []

        nonblocking = ctx.consumer(consumer_name=_CONSUMER_B, block_milliseconds=None)
        started = time.monotonic()
        assert await nonblocking.read_new() == []
        assert time.monotonic() - started < 1.0

    async def test_iter_pending_real_redis_replays_until_acked(
        self, ctx: _StreamContext
    ) -> None:
        producer = ctx.producer()
        consumer = ctx.consumer()
        await consumer.ensure_group()
        ids = [await producer.add(_FIELDS_ONE), await producer.add(_FIELDS_TWO)]
        picked = await consumer.read_new()
        assert len(picked) == 2

        round1 = [batch async for batch in consumer.iter_pending(_BATCH_SIZE)]
        round2 = [batch async for batch in consumer.iter_pending(_BATCH_SIZE)]
        assert [[entry.entry_id for entry in batch] for batch in round1] == [ids]
        assert [[entry.entry_id for entry in batch] for batch in round2] == [ids]

        await consumer.ackdel(ids)
        assert [batch async for batch in consumer.iter_pending(_BATCH_SIZE)] == []

    async def test_iter_pending_xdel_retains_empty_entry_in_place(
        self, ctx: _StreamContext
    ) -> None:
        producer = ctx.producer()
        consumer = ctx.consumer()
        await consumer.ensure_group()
        first_id = await producer.add(_FIELDS_ONE)
        second_id = await producer.add(_FIELDS_TWO)
        assert len(await consumer.read_new()) == 2
        await ctx.raw_client.xdel(ctx.stream_name, first_id)

        batches = [batch async for batch in consumer.iter_pending(_BATCH_SIZE)]

        assert batches == [
            [
                StreamEntry(first_id, {}),
                StreamEntry(second_id, _FIELDS_TWO),
            ]
        ]
        assert (await consumer.pending_summary()).pending_count == 2
        await consumer.ackdel([first_id, second_id])


class TestScriptedPendingGuard:
    async def test_empty_pel_yields_nothing(self, ctx: _StreamContext) -> None:
        consumer = ctx.track(_ScriptedPendingConsumer([[]]))

        batches = [batch async for batch in consumer.iter_pending(_BATCH_SIZE)]

        assert batches == []
        assert consumer.read_calls == 1

    async def test_drains_multiple_batches_until_empty(
        self, ctx: _StreamContext
    ) -> None:
        consumer = ctx.track(
            _ScriptedPendingConsumer(
                [
                    [_entry(_ENTRY_ID_1_1), _entry(_ENTRY_ID_1_2)],
                    [_entry(_ENTRY_ID_2_1)],
                    [],
                ]
            )
        )

        batches = [batch async for batch in consumer.iter_pending(_BATCH_SIZE)]

        assert [[entry.entry_id for entry in batch] for batch in batches] == [
            [_ENTRY_ID_1_1, _ENTRY_ID_1_2],
            [_ENTRY_ID_2_1],
        ]
        assert consumer.read_calls == 3

    async def test_repeated_entries_terminate_via_seen_guard(
        self, ctx: _StreamContext
    ) -> None:
        consumer = ctx.track(
            _ScriptedPendingConsumer([[_entry(_ENTRY_ID_9_1), _entry(_ENTRY_ID_9_2)]])
        )

        batches = [batch async for batch in consumer.iter_pending(_BATCH_SIZE)]

        assert [[entry.entry_id for entry in batch] for batch in batches] == [
            [_ENTRY_ID_9_1, _ENTRY_ID_9_2]
        ]
        assert consumer.read_calls == 2

    async def test_all_empty_fields_page_yields_once(self, ctx: _StreamContext) -> None:
        consumer = ctx.track(
            _ScriptedPendingConsumer(
                [[_entry(_ENTRY_ID_9_1, {}), _entry(_ENTRY_ID_9_2, {})]]
            )
        )

        batches = [batch async for batch in consumer.iter_pending(_BATCH_SIZE)]

        assert batches == [
            [StreamEntry(_ENTRY_ID_9_1, {}), StreamEntry(_ENTRY_ID_9_2, {})]
        ]
        assert consumer.read_calls == 2

    async def test_partial_overlap_yields_only_new_entries(
        self, ctx: _StreamContext
    ) -> None:
        consumer = ctx.track(
            _ScriptedPendingConsumer(
                [
                    [_entry(_ENTRY_ID_1_1), _entry(_ENTRY_ID_1_2)],
                    [_entry(_ENTRY_ID_1_1), _entry(_ENTRY_ID_2_1)],
                ]
            )
        )

        batches = [batch async for batch in consumer.iter_pending(_BATCH_SIZE)]

        assert [[entry.entry_id for entry in batch] for batch in batches] == [
            [_ENTRY_ID_1_1, _ENTRY_ID_1_2],
            [_ENTRY_ID_2_1],
        ]
        assert consumer.read_calls == 3


class TestClaimAckPendingAndGroupAdmin:
    async def test_claim_orphans_excludes_self_and_transfers_other(
        self, ctx: _StreamContext
    ) -> None:
        producer = ctx.producer()
        consumer_a = ctx.consumer(consumer_name=_CONSUMER_A)
        consumer_b = ctx.consumer(consumer_name=_CONSUMER_B)
        await consumer_a.ensure_group()
        await producer.add(_FIELDS_ONE)
        await producer.add(_FIELDS_TWO)
        assert len(await consumer_a.read_new()) == 2

        assert await consumer_a.claim_orphans(min_idle_ms=0, count=_BATCH_SIZE) == []

        claimed = await consumer_b.claim_orphans(min_idle_ms=0, count=_BATCH_SIZE)
        assert len(claimed) == 2
        assert [entry.fields for entry in claimed] == [_FIELDS_ONE, _FIELDS_TWO]
        assert all(entry.entry_id for entry in claimed)

    async def test_claim_orphans_deleted_pending_removed_by_server(
        self, ctx: _StreamContext
    ) -> None:
        producer = ctx.producer()
        consumer_a = ctx.consumer(consumer_name=_CONSUMER_A)
        consumer_b = ctx.consumer(consumer_name=_CONSUMER_B)
        await consumer_a.ensure_group()
        entry_id = await producer.add(_FIELDS_ONE)
        picked = await consumer_a.read_new()
        assert picked[0].entry_id == entry_id
        await ctx.raw_client.xdel(ctx.stream_name, entry_id)

        claimed = await consumer_b.claim_orphans(min_idle_ms=0, count=_BATCH_SIZE)

        assert claimed == []
        pending = await ctx.raw_client.xpending(ctx.stream_name, _GROUP_NAME)
        assert pending["pending"] == 0

    async def test_ack_returns_count_and_keeps_stream(
        self, ctx: _StreamContext
    ) -> None:
        producer = ctx.producer()
        consumer = ctx.consumer()
        await consumer.ensure_group()
        ids = [await producer.add(_FIELDS_ONE), await producer.add(_FIELDS_TWO)]
        assert len(await consumer.read_new()) == 2

        assert await consumer.ack([ids[0]]) == 1
        assert await consumer.ack([ids[0]]) == 0
        assert await consumer.ack([b"9999999999999-0"]) == 0
        assert await consumer.ack([]) == 0
        assert await ctx.stream().xlen() == 2
        assert (await consumer.pending_summary()).pending_count == 1

        assert await consumer.ack([ids[1]]) == 1
        assert (await consumer.pending_summary()).pending_count == 0
        assert await ctx.stream().xlen() == 2

    async def test_ackdel_deletes_stream_and_clears_pending(
        self, ctx: _StreamContext
    ) -> None:
        producer = ctx.producer()
        consumer = ctx.consumer()
        await consumer.ensure_group()
        ids = [await producer.add(_FIELDS_ONE), await producer.add(_FIELDS_TWO)]
        assert len(await consumer.read_new()) == 2

        assert await consumer.ackdel([ids[0]]) is None
        assert await ctx.stream().xlen() == 1
        assert (await consumer.pending_summary()).pending_count == 1

        assert await consumer.ackdel(ids[1:]) is None
        assert await ctx.stream().xlen() == 0
        assert (await consumer.pending_summary()).pending_count == 0
        assert await consumer.ackdel([]) is None

    async def test_pending_summary_empty_and_after_read(
        self, ctx: _StreamContext
    ) -> None:
        producer = ctx.producer()
        consumer = ctx.consumer()
        await consumer.ensure_group()

        empty = await consumer.pending_summary()
        assert empty == PendingSummary(0, None, None, {})

        ids = [await producer.add(_FIELDS_ONE), await producer.add(_FIELDS_TWO)]
        assert len(await consumer.read_new()) == 2

        summary = await consumer.pending_summary()
        assert summary.pending_count == 2
        assert summary.min_id == ids[0]
        assert summary.max_id == ids[1]
        assert summary.consumer_counts == {_CONSUMER_A: 2}

        await consumer.ack([ids[0]])
        updated = await consumer.pending_summary()
        assert updated.pending_count == 1
        assert updated.min_id == ids[1]
        assert updated.max_id == ids[1]
        assert updated.consumer_counts == {_CONSUMER_A: 1}

    async def test_pending_entries_returns_details_and_filters(
        self, ctx: _StreamContext
    ) -> None:
        producer = ctx.producer()
        consumer = ctx.consumer()
        await consumer.ensure_group()
        assert await consumer.pending_entries(count=_BATCH_SIZE) == []
        ids = [await producer.add(_FIELDS_ONE), await producer.add(_FIELDS_TWO)]
        assert len(await consumer.read_new()) == 2

        entries = await consumer.pending_entries(count=_BATCH_SIZE)
        assert [entry.entry_id for entry in entries] == ids
        assert all(entry.consumer == _CONSUMER_A for entry in entries)
        assert all(entry.idle_ms >= 0 for entry in entries)
        assert all(entry.delivery_count >= 1 for entry in entries)

        limited = await consumer.pending_entries(count=1)
        assert [entry.entry_id for entry in limited] == [ids[0]]

        by_consumer = await consumer.pending_entries(
            count=_BATCH_SIZE, consumer_name=_CONSUMER_A
        )
        assert [entry.entry_id for entry in by_consumer] == ids
        assert (
            await consumer.pending_entries(count=_BATCH_SIZE, consumer_name=_CONSUMER_B)
            == []
        )
        assert (
            await consumer.pending_entries(count=_BATCH_SIZE, min_idle_ms=1_000_000)
            == []
        )
        assert (await consumer.pending_summary()).pending_count == 2

        consumer_b = ctx.consumer(consumer_name=_CONSUMER_B)
        group_wide = await consumer_b.pending_entries(count=_BATCH_SIZE)
        assert [entry.entry_id for entry in group_wide] == ids
        assert (
            await consumer_b.pending_entries(
                count=_BATCH_SIZE, consumer_name=_CONSUMER_B
            )
            == []
        )

    async def test_group_info_and_missing_group_or_stream(
        self, ctx: _StreamContext
    ) -> None:
        producer = ctx.producer()
        consumer = ctx.consumer()
        await consumer.ensure_group()

        empty_info = await consumer.group_info()
        assert empty_info.name == _GROUP_NAME
        assert empty_info.consumer_count == 0
        assert empty_info.pending_count == 0
        assert empty_info.last_delivered_id == b"0-0"
        assert empty_info.lag == 0

        ids = [await producer.add(_FIELDS_ONE), await producer.add(_FIELDS_TWO)]
        assert len(await consumer.read_new()) == 2
        info = await consumer.group_info()
        assert info.name == _GROUP_NAME
        assert info.consumer_count == 1
        assert info.pending_count == 2
        assert info.last_delivered_id == ids[1]
        assert info.entries_read == 2
        assert info.lag == 0

        missing_group = ctx.consumer(
            consumer_name=_CONSUMER_B, group_name=_MISSING_GROUP
        )
        with pytest.raises(LookupError):
            await missing_group.group_info()

        missing_stream = f"{_STREAM_PREFIX}:{uuid4().hex}"
        missing_consumer = ctx.track(
            RedisStreamConsumer(
                missing_stream,
                group_name=_GROUP_NAME,
                consumer_name=_CONSUMER_A,
                redis_uri=REDIS_URI,
            )
        )
        with pytest.raises(redis.exceptions.ResponseError):
            await missing_consumer.group_info()

    async def test_reset_group_replays_and_skips_backlog_and_keeps_pel(
        self, ctx: _StreamContext
    ) -> None:
        producer = ctx.producer()
        consumer = ctx.consumer()
        await consumer.ensure_group()
        first_id = await producer.add(_FIELDS_ONE)
        second_id = await producer.add(_FIELDS_TWO)
        assert len(await consumer.read_new()) == 2
        assert (await consumer.pending_summary()).pending_count == 2

        await consumer.reset_group("0")
        assert (await consumer.pending_summary()).pending_count == 2
        replayed = await consumer.read_new()
        assert [entry.entry_id for entry in replayed] == [first_id, second_id]

        third_id = await producer.add({_KEY: b"third"})
        await consumer.reset_group("$")
        assert await consumer.read_new() == []
        assert await ctx.stream().xlen() == 3

        await consumer.reset_group("0")
        all_entries = await consumer.read_new()
        assert [entry.entry_id for entry in all_entries] == [
            first_id,
            second_id,
            third_id,
        ]

    async def test_delete_consumer_and_delete_group(self, ctx: _StreamContext) -> None:
        producer = ctx.producer()
        consumer_a = ctx.consumer(consumer_name=_CONSUMER_A)
        consumer_b = ctx.consumer(consumer_name=_CONSUMER_B)
        await consumer_a.ensure_group()
        ids = [await producer.add(_FIELDS_ONE), await producer.add(_FIELDS_TWO)]
        assert len(await consumer_a.read_new()) == 2
        assert await consumer_a.ackdel([ids[0]]) is None
        assert await consumer_a.delete_consumer() == 1
        assert await consumer_a.delete_consumer() == 0

        await producer.add({_KEY: b"third"})
        assert len(await consumer_b.read_new()) == 1
        assert await consumer_a.delete_group() is True
        assert await consumer_a.delete_group() is False
        assert await ctx.stream().xlen() == 2
        with pytest.raises(LookupError):
            await consumer_b.group_info()

    async def test_group_admin_missing_stream_propagates_redis_error(
        self, ctx: _StreamContext
    ) -> None:
        missing_stream = f"{_STREAM_PREFIX}:{uuid4().hex}"
        consumer = ctx.track(
            RedisStreamConsumer(
                missing_stream,
                group_name=_GROUP_NAME,
                consumer_name=_CONSUMER_A,
                redis_uri=REDIS_URI,
            )
        )
        with pytest.raises(redis.exceptions.ResponseError):
            await consumer.reset_group()
        with pytest.raises(redis.exceptions.ResponseError):
            await consumer.delete_group()
        with pytest.raises(redis.exceptions.ResponseError):
            await consumer.delete_consumer()

    async def test_group_admin_missing_group_on_existing_stream(
        self, ctx: _StreamContext
    ) -> None:
        producer = ctx.producer()
        await producer.add(_FIELDS_ONE)
        consumer = ctx.consumer(group_name=_MISSING_GROUP)

        with pytest.raises(redis.exceptions.ResponseError):
            await consumer.reset_group()
        assert await consumer.delete_group() is False
        with pytest.raises(redis.exceptions.ResponseError):
            await consumer.delete_consumer()
        assert await ctx.stream().xlen() == 1

    async def test_delete_consumer_preserves_other_consumer_pending(
        self, ctx: _StreamContext
    ) -> None:
        producer = ctx.producer()
        consumer_a = ctx.consumer(consumer_name=_CONSUMER_A, read_count=1)
        consumer_b = ctx.consumer(consumer_name=_CONSUMER_B, read_count=1)
        await consumer_a.ensure_group()
        ids = [await producer.add(_FIELDS_ONE), await producer.add(_FIELDS_TWO)]

        picked_a = await consumer_a.read_new()
        picked_b = await consumer_b.read_new()
        assert [entry.entry_id for entry in picked_a] == [ids[0]]
        assert [entry.entry_id for entry in picked_b] == [ids[1]]

        assert await consumer_a.delete_consumer() == 1
        assert (
            await consumer_a.pending_entries(
                count=_BATCH_SIZE, consumer_name=_CONSUMER_A
            )
            == []
        )
        remaining = await consumer_b.pending_entries(
            count=_BATCH_SIZE, consumer_name=_CONSUMER_B
        )
        assert len(remaining) == 1
        assert remaining[0].entry_id == ids[1]
        assert remaining[0].consumer == _CONSUMER_B


class TestWaitCapacity:
    async def test_wait_capacity_real_redis_below_threshold(
        self, ctx: _StreamContext
    ) -> None:
        producer = ctx.producer()
        await producer.add(_FIELDS_ONE)

        result = await producer.wait_capacity(
            high_water=_HIGH_WATER, low_water=_LOW_WATER
        )

        assert result is True

    async def test_first_probe_below_high_passes_without_notify(
        self, ctx: _StreamContext, notify_recorder: _NotifyRecorder
    ) -> None:
        producer = ctx.track(_ScriptedXlenProducer([5]))
        result = await producer.wait_capacity(
            high_water=_HIGH_WATER, notify=notify_recorder
        )

        assert result is True
        assert notify_recorder.notified == []

    async def test_pause_and_resume_notify_on_edges(
        self, ctx: _StreamContext, notify_recorder: _NotifyRecorder
    ) -> None:
        producer = ctx.track(_ScriptedXlenProducer([12, 12, 4]))
        result = await producer.wait_capacity(
            high_water=_HIGH_WATER,
            low_water=_LOW_WATER,
            wait_seconds=_WAIT_SHORT_SECONDS,
            notify=notify_recorder,
        )

        assert result is True
        assert notify_recorder.notified == [
            (_SCRIPTED_STREAM, "pause"),
            (_SCRIPTED_STREAM, "resume"),
        ]

    async def test_between_thresholds_does_not_pass_initially(
        self, ctx: _StreamContext, notify_recorder: _NotifyRecorder
    ) -> None:
        producer = ctx.track(_ScriptedXlenProducer([8, 4]))
        result = await producer.wait_capacity(
            high_water=_HIGH_WATER,
            low_water=_LOW_WATER,
            wait_seconds=_WAIT_SHORT_SECONDS,
            notify=notify_recorder,
        )

        assert result is True
        assert notify_recorder.notified == [
            (_SCRIPTED_STREAM, "pause"),
            (_SCRIPTED_STREAM, "resume"),
        ]

    async def test_cancelled_first_check_returns_false_without_notify(
        self, ctx: _StreamContext, notify_recorder: _NotifyRecorder
    ) -> None:
        async def cancelled() -> bool:
            return True

        producer = ctx.track(_ScriptedXlenProducer([12]))
        result = await producer.wait_capacity(
            high_water=_HIGH_WATER,
            cancelled=cancelled,
            notify=notify_recorder,
        )

        assert result is False
        assert notify_recorder.notified == []
        assert producer.xlen_calls == 0

    async def test_cancelled_mid_wait_notifies_only_pause(
        self,
        ctx: _StreamContext,
        caplog: pytest.LogCaptureFixture,
        notify_recorder: _NotifyRecorder,
    ) -> None:
        checks = iter([False, True])

        async def cancelled() -> bool:
            return next(checks)

        producer = ctx.track(_ScriptedXlenProducer([12, 12]))
        with caplog.at_level(logging.INFO, logger=redis_stream.__name__):
            result = await producer.wait_capacity(
                high_water=_HIGH_WATER,
                wait_seconds=_WAIT_SHORT_SECONDS,
                cancelled=cancelled,
                notify=notify_recorder,
            )

        assert result is False
        assert notify_recorder.notified == [(_SCRIPTED_STREAM, "pause")]
        assert any(
            _LOG_CANCEL in record.getMessage()
            for record in caplog.records
            if record.name == redis_stream.__name__
        )

    async def test_callback_exceptions_propagate(self, ctx: _StreamContext) -> None:
        async def failing_cancelled() -> bool:
            raise RuntimeError("cancelled failed")

        async def failing_notify(stream_name: str, action: str) -> None:
            raise RuntimeError("notify failed")

        cancelled_producer = ctx.track(_ScriptedXlenProducer([12]))
        with pytest.raises(RuntimeError, match="cancelled failed"):
            await cancelled_producer.wait_capacity(
                high_water=_HIGH_WATER,
                cancelled=failing_cancelled,
            )

        notify_producer = ctx.track(_ScriptedXlenProducer([12]))
        with pytest.raises(RuntimeError, match="notify failed"):
            await notify_producer.wait_capacity(
                high_water=_HIGH_WATER,
                notify=failing_notify,
            )

    async def test_default_notify_logs_pause_and_resume(
        self, ctx: _StreamContext, caplog: pytest.LogCaptureFixture
    ) -> None:
        producer = ctx.track(_ScriptedXlenProducer([12, 4]))
        with caplog.at_level(logging.INFO, logger=redis_stream.__name__):
            result = await producer.wait_capacity(
                high_water=_HIGH_WATER,
                low_water=_LOW_WATER,
                wait_seconds=_WAIT_SHORT_SECONDS,
            )

        assert result is True
        messages = [
            record.getMessage()
            for record in caplog.records
            if record.name == redis_stream.__name__
        ]
        assert any(_LOG_PAUSE in message for message in messages)
        assert any(_LOG_RESUME in message for message in messages)
        assert all(_SCRIPTED_STREAM in message for message in messages)

    async def test_default_notify_logs_effective_low_water_between_thresholds(
        self, ctx: _StreamContext, caplog: pytest.LogCaptureFixture
    ) -> None:
        producer = ctx.track(_ScriptedXlenProducer([8, 4]))
        with caplog.at_level(logging.INFO, logger=redis_stream.__name__):
            result = await producer.wait_capacity(
                high_water=_HIGH_WATER,
                low_water=_LOW_WATER,
                wait_seconds=_WAIT_SHORT_SECONDS,
            )

        assert result is True
        messages = [
            record.getMessage()
            for record in caplog.records
            if record.name == redis_stream.__name__
        ]
        assert any(
            _LOG_PAUSE in message and f"XLEN >= {_LOW_WATER}" in message
            for message in messages
        )
        assert any(_LOG_RESUME in message for message in messages)
