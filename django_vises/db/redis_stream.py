"""基于 Redis Stream 的通用异步封装。

- 提供流级读写与维护（`RedisStream`）、生产与背压（`RedisStreamProducer`）、
  消费组与 PEL 操作（`RedisStreamConsumer`）以及 `StreamEntry` / `PendingEntry` /
  `PendingSummary` / `GroupInfo` 等数据载体；`fields` 保持 bytes 键值映射，
  不负责消息帧与 schema 编解码。
- 每个实例构造时创建专属 `ConnectionPool`，不缓存 client，不执行 Redis 命令、
  不建立 TCP 连接；所有命令经 `_client()` 现取池上薄 client，`aclose()` 幂等关闭池，
  也可用 `async with` 管理生命周期。
- 响应强制使用 bytes 与 RESP2（连接池显式设置 `protocol=2` 与
  `decode_responses=False`；URI 中显式 `protocol != 2` 或任何 `decode_responses`
  选项均拒绝），空 fields 条目统一归一为 `fields={}` 并保留原位；读取与认领路径
  均不自动 ack。
- 仅 `ackdel` 的 XACKDEL KEEPREF 需要 Redis >= 8.2 与 redis-py 8.2；其余命令
  复用 redis-py 异步客户端及其默认行为。
"""

from __future__ import annotations

import asyncio
import math
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from logging import getLogger
from types import TracebackType
from typing import Any, Literal, Self, cast

import redis.exceptions
from redis.asyncio import ConnectionPool
from redis.asyncio import Redis as AsyncRedis
from redis.asyncio.connection import parse_url

from .redis_set import DEFAULT_REDIS_URI

logger = getLogger(__name__)

__all__ = [
    "DEFAULT_REDIS_URI",
    "StreamEntry",
    "PendingEntry",
    "PendingSummary",
    "GroupInfo",
    "RedisStream",
    "RedisStreamProducer",
    "RedisStreamConsumer",
]

# redis-py 异步响应标注过宽，这里收窄为单 stream 的实际形状。
_StreamMessages = list[tuple[bytes, dict[bytes, bytes]]]
_GroupRecords = list[tuple[bytes, _StreamMessages]]


@dataclass(frozen=True)
class StreamEntry:
    """读侧单条目：Redis 条目 ID 与原始 bytes fields 映射。"""

    entry_id: bytes
    fields: dict[bytes, bytes]


@dataclass(frozen=True)
class PendingEntry:
    """PEL 详情条目：所属 consumer、空闲毫秒数与投递次数。"""

    entry_id: bytes
    consumer: str
    idle_ms: int
    delivery_count: int


@dataclass(frozen=True)
class PendingSummary:
    """消费组 PEL 摘要：总数、最旧/最新 ID 与按 consumer 的待确认数量。"""

    pending_count: int
    min_id: bytes | None
    max_id: bytes | None
    consumer_counts: dict[str, int]


@dataclass(frozen=True)
class GroupInfo:
    """消费组信息快照（对应 XINFO GROUPS 的核心字段）。"""

    name: str
    consumer_count: int
    pending_count: int
    last_delivered_id: bytes
    entries_read: int | None
    lag: int | None


def _validate_non_empty_str(name: str, value: object) -> None:
    """校验非空字符串参数，非法抛 ValueError。"""
    if not isinstance(value, str) or not value:
        raise ValueError(f"{name} 必须为非空字符串: {value!r}")


def _validate_int(name: str, value: object, *, minimum: int) -> None:
    """校验不带 bool 的整数参数，非法抛 ValueError。"""
    if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
        raise ValueError(f"{name} 必须为 >= {minimum} 的整数: {value!r}")


def _validate_bool(name: str, value: object) -> None:
    """校验 bool 参数，非法抛 ValueError。"""
    if not isinstance(value, bool):
        raise ValueError(f"{name} 必须为 bool: {value!r}")


def _validate_block_milliseconds(value: object) -> None:
    """校验阻塞毫秒数：None 或 >= 0 的整数，非法抛 ValueError。"""
    if value is not None:
        _validate_int("block_milliseconds", value, minimum=0)


def _validate_wait_seconds(value: float) -> None:
    """校验等待秒数为大于 0 的有限数值，非法抛 ValueError。"""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"wait_seconds 必须为大于 0 的有限数值: {value!r}")
    try:
        finite = math.isfinite(value)
    except OverflowError:
        finite = False
    if not finite or value <= 0:
        raise ValueError(f"wait_seconds 必须为大于 0 的有限数值: {value!r}")


def _validate_and_copy_fields(fields: object) -> dict[bytes, bytes]:
    """校验 fields 为非空 bytes 映射并复制为普通字典。"""
    if not isinstance(fields, Mapping):
        raise ValueError(f"fields 必须为 Mapping: {type(fields).__name__}")
    if not fields:
        raise ValueError("fields 不能为空")
    copied: dict[bytes, bytes] = {}
    for key, value in fields.items():
        if not isinstance(key, bytes) or not isinstance(value, bytes):
            raise ValueError("fields 的键与值必须为 bytes")
        copied[key] = value
    return copied


def _validate_entry_ids(entry_ids: object) -> tuple[bytes, ...]:
    """校验 entry_ids 为 bytes 序列（拒绝单个 bytes/str），返回元组。"""
    if isinstance(entry_ids, (bytes, bytearray, str)) or not isinstance(
        entry_ids, Sequence
    ):
        raise ValueError("entry_ids 必须为 bytes 序列")
    validated: list[bytes] = []
    for entry_id in entry_ids:
        if not isinstance(entry_id, bytes) or not entry_id:
            raise ValueError(f"entry_ids 元素必须为非空 bytes: {entry_id!r}")
        validated.append(entry_id)
    return tuple(validated)


def _validate_connection_options(connection_kwargs: Mapping[str, Any]) -> None:
    """拒绝会破坏 bytes/RESP2 响应契约的连接池选项。"""
    decode_responses = connection_kwargs.get("decode_responses")
    if decode_responses is not None and decode_responses is not False:
        raise ValueError("redis_uri 不能启用 decode_responses，响应需保持 bytes")
    protocol = connection_kwargs.get("protocol")
    if protocol not in (None, 2):
        raise ValueError(f"仅支持 RESP2 协议（protocol=2）: {protocol!r}")


def _normalize_redis_name(name: object) -> str:
    """将 Redis 返回的名称（consumer 或消费组）归一为字符串（bytes 按默认编码解码）。"""
    if isinstance(name, bytes):
        return name.decode()
    return str(name)


def _entries_from_messages(messages: _StreamMessages) -> list[StreamEntry]:
    """将 redis-py 的条目列表转换为 `StreamEntry`，空 fields 归一为 `{}`。"""
    return [
        StreamEntry(entry_id=entry_id, fields=dict(fields or {}))
        for entry_id, fields in messages
    ]


def _entries_from_group_records(records: _GroupRecords | None) -> list[StreamEntry]:
    """从单 stream 的 XREAD/XREADGROUP 响应中取出条目，无消息时返回空列表。"""
    if not records:
        return []
    _, messages = records[0]
    return _entries_from_messages(messages)


class RedisStream:
    """流级基础角色：范围读取、尾读、删除、裁剪、XLEN 与生命周期管理。"""

    def __init__(self, stream_name: str, *, redis_uri: str = DEFAULT_REDIS_URI) -> None:
        """校验 stream 名与连接选项并创建惰性连接池；不执行 Redis 命令。"""
        _validate_non_empty_str("stream_name", stream_name)
        self._stream_name = stream_name
        self._redis_uri = redis_uri
        connection_options: dict[str, Any] = dict(parse_url(redis_uri))
        _validate_connection_options(connection_options)
        connection_options["protocol"] = 2
        connection_options["decode_responses"] = False
        self._connection_pool = ConnectionPool(**connection_options)

    @property
    def stream_name(self) -> str:
        """返回 Redis Stream 名称。"""
        return self._stream_name

    @property
    def redis_uri(self) -> str:
        """返回连接使用的 Redis URI。"""
        return self._redis_uri

    async def __aenter__(self) -> Self:
        """进入异步上下文并返回实例自身。"""
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        """退出异步上下文时关闭专属连接池，异常继续传播。"""
        await self.aclose()

    def _client(self) -> AsyncRedis:
        """返回池上薄 client：无状态 facade，不缓存，连接由池管理。"""
        return AsyncRedis(connection_pool=self._connection_pool)

    async def aclose(self) -> None:
        """关闭专属连接池；可重复调用（幂等），关闭后不应继续使用实例。"""
        await self._connection_pool.aclose()

    async def xlen(self) -> int:
        """对应 XLEN：返回当前流条目数（不含 PEL）。"""
        return int(await self._client().xlen(self._stream_name))

    async def read_range(
        self,
        start: str = "-",
        end: str = "+",
        *,
        count: int | None = None,
        reverse: bool = False,
    ) -> list[StreamEntry]:
        """对应 XRANGE / XREVRANGE：按边界读取条目。

        - `start` 始终为下界、`end` 始终为上界（`-`、`+`、`(id` 等语法透传）；
          `reverse=True` 使用 XREVRANGE 降序返回。
        - `count` 为 None 时不限制数量，由调用方控制范围；流不存在返回空列表。
        """
        _validate_non_empty_str("start", start)
        _validate_non_empty_str("end", end)
        if count is not None:
            _validate_int("count", count, minimum=1)
        _validate_bool("reverse", reverse)

        client = self._client()
        if reverse:
            entries = cast(
                "_StreamMessages | None",
                await client.xrevrange(
                    self._stream_name, max=end, min=start, count=count
                ),
            )
        else:
            entries = cast(
                "_StreamMessages | None",
                await client.xrange(self._stream_name, min=start, max=end, count=count),
            )
        return _entries_from_messages(entries or [])

    async def read_after(
        self,
        last_id: str,
        *,
        count: int | None = None,
        block_milliseconds: int | None = None,
    ) -> list[StreamEntry]:
        """对应 XREAD：读取单流中 ID 大于 `last_id` 的条目（非消费组）。

        - `last_id` 可为 `"0"`、`"$"` 或具体 ID；`count` 为 None 时不限制数量。
        - `block_milliseconds` 为 None 时非阻塞，0 为 `BLOCK 0` 无限阻塞，
          正数表示毫秒超时；阻塞到期、无新条目或流不存在均返回空列表。
        """
        _validate_non_empty_str("last_id", last_id)
        if count is not None:
            _validate_int("count", count, minimum=1)
        _validate_block_milliseconds(block_milliseconds)

        records = cast(
            "_GroupRecords | None",
            await self._client().xread(
                streams={self._stream_name: last_id},
                count=count,
                block=block_milliseconds,
            ),
        )
        return _entries_from_group_records(records)

    async def delete(self, entry_ids: Sequence[bytes]) -> int:
        """对应 XDEL：删除指定条目，返回实际删除数量；空序列返回 0 且不发命令。

        删除流条目不会清理消费组 PEL 引用。
        """
        ids = _validate_entry_ids(entry_ids)
        if not ids:
            return 0
        return int(await self._client().xdel(self._stream_name, *ids))

    async def trim(
        self,
        *,
        max_length: int | None = None,
        min_id: str | None = None,
        approximate: bool = True,
        limit: int | None = None,
    ) -> int:
        """对应 XTRIM：按长度或最小 ID 裁剪流，返回被裁剪条目数。

        - `max_length` 与 `min_id` 必须且只能指定一个；`min_id` 裁剪 ID 小于该值
          的条目；`max_length` 按长度裁剪。
        - `approximate=True` 发送 `~` 近似裁剪（可能残留多于目标，`limit` 限制单次
          裁剪量）；`approximate=False` 精确裁剪且不允许 `limit`。
        - 流不存在返回 0；不自动 ack 消费组 PEL 引用。
        """
        if (max_length is None) == (min_id is None):
            raise ValueError("max_length 与 min_id 必须且只能指定一个")
        if max_length is not None:
            _validate_int("max_length", max_length, minimum=1)
        if min_id is not None:
            _validate_non_empty_str("min_id", min_id)
        _validate_bool("approximate", approximate)
        if limit is not None:
            _validate_int("limit", limit, minimum=1)
            if not approximate:
                raise ValueError("limit 仅支持 approximate=True")

        return int(
            await self._client().xtrim(
                name=self._stream_name,
                maxlen=max_length,
                approximate=approximate,
                minid=min_id,
                limit=limit,
            )
        )

    def __repr__(self) -> str:
        """返回仅含类型名与 stream_name 的表示，不访问 Redis。"""
        return f"{type(self).__name__}(stream_name={self._stream_name!r})"


class RedisStreamProducer(RedisStream):
    """生产角色：单条 / pipeline 批量写入与背压水位等待。"""

    def __init__(
        self,
        stream_name: str,
        *,
        redis_uri: str = DEFAULT_REDIS_URI,
        max_length: int | None = None,
    ) -> None:
        """校验参数并创建惰性连接池；max_length 非空时必须为正整数。"""
        if max_length is not None:
            _validate_int("max_length", max_length, minimum=1)
        super().__init__(stream_name, redis_uri=redis_uri)
        self._max_length = max_length

    @property
    def max_length(self) -> int | None:
        """返回 XADD 的近似截断上限；None 表示不截断。"""
        return self._max_length

    async def add(self, fields: Mapping[bytes, bytes]) -> bytes:
        """对应 XADD：写入单条原始 bytes fields，返回生成的条目 ID。

        `max_length` 非空时传 `maxlen`，沿用 redis-py 默认近似截断
        （`approximate=True`，即 `MAXLEN ~`），流长度可能高于上限。
        """
        copied_fields = _validate_and_copy_fields(fields)
        entry_id = await self._client().xadd(
            name=self._stream_name,
            fields=cast("dict[Any, Any]", copied_fields),
            maxlen=self._max_length,
        )
        return cast("bytes", entry_id)

    async def add_batch(
        self, fields_list: Sequence[Mapping[bytes, bytes]]
    ) -> list[bytes]:
        """使用 `transaction=False` pipeline 单次往返批量 XADD。

        - `fields_list` 必须为非 str/bytes/bytearray 的映射序列，所有 fields 映射
          先校验；任一项非法立即抛 ValueError 且不发命令。
        - 空批不发命令并返回 `[]`；返回与输入顺序一致的条目 ID 列表。
        - 失败可能已部分写入，不承诺整批回滚，异常原样上抛。
        """
        if isinstance(fields_list, (str, bytes, bytearray)) or not isinstance(
            fields_list, Sequence
        ):
            raise ValueError("fields_list 必须为映射序列")
        copied_fields = [_validate_and_copy_fields(fields) for fields in fields_list]
        if not copied_fields:
            return []

        client = self._client()
        async with client.pipeline(transaction=False) as pipe:
            for fields in copied_fields:
                pipe.xadd(
                    name=self._stream_name,
                    fields=cast("dict[Any, Any]", fields),
                    maxlen=self._max_length,
                )
            results = await pipe.execute()
        return cast("list[bytes]", results)

    async def wait_capacity(
        self,
        *,
        high_water: int,
        low_water: int | None = None,
        wait_seconds: float = 2.0,
        cancelled: Callable[[], Awaitable[bool]] | None = None,
        notify: (
            Callable[[str, Literal["pause", "resume"]], Awaitable[None]] | None
        ) = None,
    ) -> bool:
        """队列水位背压原语：以生效低水位为阈值暂停与恢复。

        - 校验：`high_water` 为正整数，`low_water` 为 None 或正整数且不大于
          `high_water`，`wait_seconds` 为大于 0 的有限数值，非法抛 ValueError。
        - 生效低水位：`low_water` 缺省时取 `high_water`（无迟滞），否则取
          `low_water`。暂停与放行均以生效低水位为阈值：`XLEN >= 生效低水位` 暂停，
          `XLEN < 生效低水位` 放行；`high_water` 用于约束 `low_water` 上限。
        - 每轮探测前先查 `cancelled`（先于首次 XLEN）；`cancelled` 返回 True
          时记日志并返回 False，不触发 resume 通知；`cancelled` / `notify`
          回调异常原样传播，asyncio 任务取消仍以 CancelledError 传播。
        - 暂停/恢复仅在状态切换沿各通知一次；`notify` 缺省时用模块 logger
          以 INFO 级别记录。
        - 水位是轮询信号，不是原子预留：整批投递或其他生产者可能越过阈值。
        """
        _validate_wait_seconds(wait_seconds)
        _validate_int("high_water", high_water, minimum=1)
        if low_water is not None:
            _validate_int("low_water", low_water, minimum=1)
            effective_low_water = low_water
        else:
            effective_low_water = high_water
        if effective_low_water > high_water:
            raise ValueError("水位约束: 0 < low_water <= high_water")

        async def _emit(action: Literal["pause", "resume"]) -> None:
            if notify is not None:
                await notify(self._stream_name, action)
            elif action == "pause":
                logger.info(
                    f"队列背压暂停: {self._stream_name} "
                    f"(XLEN >= {effective_low_water}, 等待消费)"
                )
            else:
                logger.info(
                    f"队列背压恢复: {self._stream_name} "
                    f"(XLEN < {effective_low_water})"
                )

        waited = False
        while True:
            if cancelled is not None and await cancelled():
                logger.info(f"队列背压等待被取消: {self._stream_name}")
                return False

            xlen = await self.xlen()
            if xlen < effective_low_water:
                if waited:
                    await _emit("resume")
                return True

            if not waited:
                await _emit("pause")
                waited = True

            await asyncio.sleep(wait_seconds)


class RedisStreamConsumer(RedisStream):
    """消费角色：消费组管理、读取、PEL 迭代与观测、认领及确认。"""

    def __init__(
        self,
        stream_name: str,
        *,
        group_name: str,
        consumer_name: str,
        redis_uri: str = DEFAULT_REDIS_URI,
        read_count: int = 10,
        block_milliseconds: int | None = 2000,
    ) -> None:
        """校验参数并创建惰性连接池，不执行 Redis 命令。

        `block_milliseconds` 为 None 时非阻塞；`0` 对应 XREADGROUP `BLOCK 0`，
        语义为无限阻塞直到有消息或连接断开；正数为毫秒超时。
        """
        _validate_non_empty_str("group_name", group_name)
        _validate_non_empty_str("consumer_name", consumer_name)
        _validate_int("read_count", read_count, minimum=1)
        _validate_block_milliseconds(block_milliseconds)
        super().__init__(stream_name, redis_uri=redis_uri)
        self._group_name = group_name
        self._consumer_name = consumer_name
        self._read_count = read_count
        self._block_milliseconds = block_milliseconds

    @property
    def group_name(self) -> str:
        """返回消费组名称。"""
        return self._group_name

    @property
    def consumer_name(self) -> str:
        """返回当前 consumer 名称。"""
        return self._consumer_name

    async def ensure_group(self, start_id: str = "0") -> None:
        """对应 XGROUP CREATE `MKSTREAM` 创建消费组。

        仅将 `BUSYGROUP` 视为已存在并记录 INFO 日志（不重置存量组），其他
        Redis 异常原样上抛；`start_id="0"` 读既有未消费条目，`"$"` 只读后续
        新消息。成功创建与已存在分支各记录一条 INFO 日志。
        """
        _validate_non_empty_str("start_id", start_id)
        try:
            await self._client().xgroup_create(
                self._stream_name, self._group_name, id=start_id, mkstream=True
            )
            logger.info(f"消费组 {self._group_name} 创建成功！")
        except redis.exceptions.ResponseError as e:
            if "BUSYGROUP" in str(e):
                logger.info(f"消费组 {self._group_name} 已存在，跳过创建。")
            else:
                raise

    async def _xreadgroup(
        self, stream_id: str, *, count: int, block: int | None = None
    ) -> list[StreamEntry]:
        """调用 XREADGROUP 读取单流并归一响应。"""
        records = cast(
            "_GroupRecords | None",
            await self._client().xreadgroup(
                groupname=self._group_name,
                consumername=self._consumer_name,
                streams={self._stream_name: stream_id},
                count=count,
                block=block,
            ),
        )
        return _entries_from_group_records(records)

    async def read_new(self) -> list[StreamEntry]:
        """对应 XREADGROUP `>` 读取新投递条目，按 Redis 顺序返回原始字段。

        使用配置的 `read_count` 与 `block_milliseconds`（None 非阻塞、0 无限
        阻塞、正数毫秒超时）；阻塞到期/无消息返回空列表；空 fields 条目归一为
        `fields={}` 并保留原位，不自动 ack。
        """
        return await self._xreadgroup(
            ">", count=self._read_count, block=self._block_milliseconds
        )

    def iter_pending(self, batch_size: int) -> AsyncIterator[list[StreamEntry]]:
        """返回本 consumer PEL 中未 ack 条目的异步迭代器；调用时立即校验参数。

        `batch_size` 必须为非 bool 且 >= 1 的整数，非法抛 ValueError。迭代从
        `"0"` 按批读取，每轮只产出此前未见的 entry_id，一轮无新 ID 即终止
        （防止刻意不 ack 的消息造成启动期死循环）；已知限制：首页被长期未
        ack/空条目占满时，更靠后的 PEL 条目在该轮可能未被扫描。空 fields 条目
        归一为 `fields={}` 并保留原位，不自动 ack。
        """
        _validate_int("batch_size", batch_size, minimum=1)
        return self._iter_pending(batch_size)

    async def _iter_pending(self, batch_size: int) -> AsyncIterator[list[StreamEntry]]:
        """`iter_pending` 的内部异步生成器：应用已见 ID 守卫并逐批产出。"""
        seen_ids: set[bytes] = set()
        while True:
            page = await self._read_pending_page(batch_size)
            new_items = [item for item in page if item.entry_id not in seen_ids]
            if not new_items:
                return

            seen_ids.update(item.entry_id for item in new_items)
            yield new_items

    async def _read_pending_page(self, batch_size: int) -> list[StreamEntry]:
        """读取本 consumer PEL 从 `"0"` 起始的一页原始条目（含空 fields，不发送 BLOCK，不 ack）。"""
        return await self._xreadgroup("0", count=batch_size)

    async def claim_orphans(self, *, min_idle_ms: int, count: int) -> list[StreamEntry]:
        """认领其他 consumer 名下 idle 超阈值的 pending 消息（XCLAIM 过户）。

        - 参数：`min_idle_ms` 为非 bool 且 >= 0 的整数，`count` 为非 bool 且
          >= 1 的整数，非法抛 ValueError。
        - 先经 XPENDING range（`idle=min_idle_ms`，`count` 为扫描上限）排除
          自己名下的 pending（在途消息由调用方 ACK 超时重发负责，避免认领
          叠加造成重复发送；不使用无法排除自身的 XAUTOCLAIM），再用 XCLAIM
          `min_idle_time=min_idle_ms` 二次校验过户。
        - 已删除的 pending 条目在 Redis 服务端行为：XPENDING 仍可见，但 XCLAIM
          只返回流中仍存在的条目，缺失条目被服务端静默从 PEL 移除，不返回
          `fields={}` 空条目；结构校验由调用方负责，本方法不自动 ack。
        """
        _validate_int("min_idle_ms", min_idle_ms, minimum=0)
        _validate_int("count", count, minimum=1)

        pending_entries = cast(
            "list[dict[str, Any]]",
            await self._client().xpending_range(
                name=self._stream_name,
                groupname=self._group_name,
                min="-",
                max="+",
                count=count,
                idle=min_idle_ms,
            ),
        )
        orphan_ids = [
            entry["message_id"]
            for entry in pending_entries
            if _normalize_redis_name(entry["consumer"]) != self._consumer_name
        ]
        if not orphan_ids:
            return []

        claimed = cast(
            "_StreamMessages | None",
            await self._client().xclaim(
                name=self._stream_name,
                groupname=self._group_name,
                consumername=self._consumer_name,
                min_idle_time=min_idle_ms,
                message_ids=orphan_ids,
            ),
        )
        return _entries_from_messages(claimed or [])

    async def ack(self, entry_ids: Sequence[bytes]) -> int:
        """对应 XACK：确认本消费组 pending 条目，返回实际确认数量。

        空序列返回 0 且不发命令；非 pending 或未知 ID 被忽略；只更新本消费组
        PEL，不删除流条目。
        """
        ids = _validate_entry_ids(entry_ids)
        if not ids:
            return 0
        return int(await self._client().xack(self._stream_name, self._group_name, *ids))

    async def ackdel(self, entry_ids: Sequence[bytes]) -> None:
        """使用 XACKDEL KEEPREF 确认并删除消息；空序列返回 None 且不发命令。

        确认当前消费组 pending 并删除流条目，引用策略固定 KEEPREF；不解释
        服务端逐条结果，不返回成功条数，Redis 异常原样上抛；XACKDEL 需要
        Redis >= 8.2 与 redis-py 8.2。
        """
        ids = _validate_entry_ids(entry_ids)
        if not ids:
            return
        await self._client().xackdel(
            self._stream_name,
            self._group_name,
            *ids,
            ref_policy="KEEPREF",
        )

    async def pending_summary(self) -> PendingSummary:
        """对应 XPENDING 摘要模式：返回本消费组 PEL 摘要，不修改 PEL。

        空 PEL 返回 `pending_count=0`、`min_id=None`、`max_id=None`、
        `consumer_counts={}`；consumer 名归一化为 `str`。
        """
        summary = (
            cast(
                "dict[str, Any] | None",
                await self._client().xpending(self._stream_name, self._group_name),
            )
            or {}
        )
        consumer_counts = {
            _normalize_redis_name(entry.get("name")): int(entry.get("pending", 0))
            for entry in (summary.get("consumers") or [])
        }
        return PendingSummary(
            pending_count=int(summary.get("pending", 0)),
            min_id=cast("bytes | None", summary.get("min")),
            max_id=cast("bytes | None", summary.get("max")),
            consumer_counts=consumer_counts,
        )

    async def pending_entries(
        self,
        *,
        count: int,
        min_idle_ms: int = 0,
        consumer_name: str | None = None,
    ) -> list[PendingEntry]:
        """对应 XPENDING 详情模式：按 Redis 顺序返回最多 `count` 条 pending 记录。

        - `min_idle_ms` 过滤最小空闲毫秒数；`consumer_name` 可选限定单个 consumer。
        - 只返回条目 ID、consumer 名、空闲毫秒与投递次数，不读取 fields、不修改 PEL。
        - 空 PEL 返回空列表。
        """
        _validate_int("count", count, minimum=1)
        _validate_int("min_idle_ms", min_idle_ms, minimum=0)
        if consumer_name is not None:
            _validate_non_empty_str("consumer_name", consumer_name)

        raw_entries = (
            cast(
                "list[dict[str, Any]]",
                await self._client().xpending_range(
                    name=self._stream_name,
                    groupname=self._group_name,
                    min="-",
                    max="+",
                    count=count,
                    consumername=consumer_name,
                    idle=min_idle_ms,
                ),
            )
            or []
        )
        return [
            PendingEntry(
                entry_id=cast("bytes", entry["message_id"]),
                consumer=_normalize_redis_name(entry["consumer"]),
                idle_ms=int(entry["time_since_delivered"]),
                delivery_count=int(entry["times_delivered"]),
            )
            for entry in raw_entries
        ]

    async def group_info(self) -> GroupInfo:
        """对应 XINFO GROUPS：返回当前 `group_name` 的 GroupInfo 快照。

        流存在但组不存在抛 `LookupError(group_name)`；流不存在时 Redis
        ResponseError 原样上抛；Redis 未提供 `entries-read` / `lag` 字段时
        对应值为 None；不修改状态。
        """
        groups = await self._client().xinfo_groups(self._stream_name)
        for group in groups:
            if _normalize_redis_name(group.get("name")) == self._group_name:
                entries_read = group.get("entries-read")
                lag = group.get("lag")
                return GroupInfo(
                    name=self._group_name,
                    consumer_count=int(group.get("consumers", 0)),
                    pending_count=int(group.get("pending", 0)),
                    last_delivered_id=cast("bytes", group["last-delivered-id"]),
                    entries_read=(
                        int(entries_read) if entries_read is not None else None
                    ),
                    lag=int(lag) if lag is not None else None,
                )
        raise LookupError(self._group_name)

    async def reset_group(self, start_id: str = "0") -> None:
        """对应 XGROUP SETID：重置消费组下一投递 ID。

        `"0"` 重放既有条目、`"$"` 跳过积压；仅改游标，不清空既有 PEL，重放
        可能使同一条目再次投递；成功返回 None，流/组不存在等 Redis 异常原样上抛。
        """
        _validate_non_empty_str("start_id", start_id)
        await self._client().xgroup_setid(
            self._stream_name, self._group_name, id=start_id
        )

    async def delete_group(self) -> bool:
        """对应 XGROUP DESTROY：删除当前消费组及 PEL。

        流存在且组存在返回 True、组不存在返回 False；流不存在时 Redis
        ResponseError 上抛；流条目保留。
        """
        return bool(
            await self._client().xgroup_destroy(self._stream_name, self._group_name)
        )

    async def delete_consumer(self) -> int:
        """对应 XGROUP DELCONSUMER：删除当前 consumer 及其名下 pending 条目。

        返回被删除的 pending 数量；不影响其他 consumer 与流条目；consumer
        不存在返回 0；流/组不存在等 Redis 异常原样上抛。
        """
        return int(
            await self._client().xgroup_delconsumer(
                self._stream_name, self._group_name, self._consumer_name
            )
        )
