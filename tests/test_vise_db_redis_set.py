from collections.abc import Callable, Iterator, MutableSet
from typing import Any
from uuid import UUID, uuid4

import pytest
import redis

from django_vises.db.redis_set import (
    DEFAULT_REDIS_URI,
    RedisSetInt,
    RedisSetStr,
    RedisSetUUID,
)

from .common import REDIS_URI

_KEY_PREFIX = "test:redis_set"
_STR_APPLE = "apple"
_STR_BANANA = "banana"
_STR_CHERRY = "cherry"
_INT_TEN = 10
_INT_TWENTY = 20
_INT_THIRTY = 30
_UUID_VALUE = UUID("12345678-1234-5678-1234-567812345678")
_UUID_STRING_LENGTH = 36
_UNICODE_VALUE = "café-你好"


class RecordingClient:
    def __init__(self, client: redis.Redis) -> None:
        self._client = client
        self.calls: list[str] = []

    def __getattr__(self, name: str) -> Any:
        attr = getattr(self._client, name)
        if not callable(attr):
            return attr

        def record(*args: object, **kwargs: object) -> object:
            self.calls.append(name)
            return attr(*args, **kwargs)

        return record


@pytest.fixture
def raw_client() -> Iterator[redis.Redis]:
    client = redis.from_url(REDIS_URI)
    yield client
    client.close()


@pytest.fixture
def key(raw_client: redis.Redis) -> Iterator[str]:
    value = f"{_KEY_PREFIX}:{uuid4().hex}"
    yield value
    raw_client.delete(value)


@pytest.fixture
def set_str(key: str) -> RedisSetStr:
    return RedisSetStr(key, redis_uri=REDIS_URI)


@pytest.fixture
def set_int(key: str) -> RedisSetInt:
    return RedisSetInt(key, redis_uri=REDIS_URI)


@pytest.fixture
def set_uuid(key: str) -> RedisSetUUID:
    return RedisSetUUID(key, redis_uri=REDIS_URI)


@pytest.fixture
def make_recorded_set(
    monkeypatch: pytest.MonkeyPatch, raw_client: redis.Redis
) -> Callable[[type, str], tuple[Any, RecordingClient]]:
    def make(set_cls: type, set_key: str) -> tuple[Any, RecordingClient]:
        proxy = RecordingClient(raw_client)
        monkeypatch.setattr(redis, "from_url", lambda **kwargs: proxy)
        return set_cls(set_key, redis_uri=REDIS_URI), proxy

    return make


def test_default_redis_uri() -> None:
    assert DEFAULT_REDIS_URI == "redis://localhost:6379/0"


def test_empty_key_raises_value_error() -> None:
    with pytest.raises(ValueError):
        RedisSetStr("", redis_uri=REDIS_URI)


def test_constructor_does_not_clear_existing_members(
    raw_client: redis.Redis, key: str
) -> None:
    raw_client.sadd(key, "existing")

    instance = RedisSetStr(key, redis_uri=REDIS_URI)

    assert raw_client.smembers(key) == {b"existing"}
    assert instance.members() == {"existing"}


def test_constructor_emits_no_commands(
    make_recorded_set: Callable[[type, str], tuple[Any, RecordingClient]], key: str
) -> None:
    instance, proxy = make_recorded_set(RedisSetStr, key)

    assert instance.key == key
    assert proxy.calls == []


@pytest.mark.parametrize(
    ("set_cls", "expected_repr"),
    [
        (RedisSetStr, "RedisSetStr"),
        (RedisSetInt, "RedisSetInt"),
        (RedisSetUUID, "RedisSetUUID"),
    ],
)
def test_repr_exact_without_redis_commands(
    make_recorded_set: Callable[[type, str], tuple[Any, RecordingClient]],
    key: str,
    set_cls: type,
    expected_repr: str,
) -> None:
    instance, proxy = make_recorded_set(set_cls, key)

    assert repr(instance) == f"{expected_repr}(key={key!r})"
    assert proxy.calls == []


class TestRedisSetStr:
    def test_initial_set_is_empty(self, set_str: RedisSetStr) -> None:
        assert len(set_str) == 0
        assert "test" not in set_str
        assert set_str.members() == set()

    def test_add_returns_bool(self, set_str: RedisSetStr) -> None:
        assert set_str.add(_STR_APPLE) is True
        assert set_str.add(_STR_APPLE) is False
        assert set_str.add(_STR_BANANA) is True
        assert len(set_str) == 2
        assert _STR_APPLE in set_str
        assert _STR_CHERRY not in set_str
        assert set_str.members() == {_STR_APPLE, _STR_BANANA}

    def test_discard_returns_bool(self, set_str: RedisSetStr) -> None:
        set_str.add(_STR_APPLE)
        set_str.add(_STR_BANANA)

        assert set_str.discard(_STR_BANANA) is True
        assert set_str.discard(_STR_BANANA) is False
        assert len(set_str) == 1
        assert _STR_BANANA not in set_str
        assert set_str.members() == {_STR_APPLE}

    def test_case_sensitivity(self, set_str: RedisSetStr) -> None:
        set_str.add(_STR_APPLE.capitalize())
        set_str.add(_STR_APPLE)

        assert len(set_str) == 2
        assert _STR_APPLE.capitalize() in set_str
        assert _STR_APPLE in set_str
        assert _STR_APPLE.upper() not in set_str

    def test_empty_string_round_trip(self, set_str: RedisSetStr) -> None:
        assert set_str.add("") is True
        assert len(set_str) == 1
        assert "" in set_str
        assert set_str.members() == {""}
        assert set_str.pop() == ""

    def test_unicode_round_trip_and_raw_encoding(
        self, raw_client: redis.Redis, key: str
    ) -> None:
        instance = RedisSetStr(key, redis_uri=REDIS_URI)

        instance.add(_UNICODE_VALUE)

        assert raw_client.smembers(key) == {_UNICODE_VALUE.encode("utf-8")}
        assert instance.members() == {_UNICODE_VALUE}

    def test_clear_returns_bool(self, set_str: RedisSetStr) -> None:
        set_str.add(_STR_APPLE)
        set_str.add(_STR_BANANA)

        assert set_str.clear() is True
        assert len(set_str) == 0
        assert set_str.clear() is False


class TestRedisSetInt:
    def test_initial_set_is_empty(self, set_int: RedisSetInt) -> None:
        assert len(set_int) == 0
        assert _INT_TEN not in set_int
        assert set_int.members() == set()

    def test_add_returns_bool(self, set_int: RedisSetInt) -> None:
        assert set_int.add(_INT_TEN) is True
        assert set_int.add(_INT_TEN) is False
        assert set_int.add(_INT_TWENTY) is True
        assert len(set_int) == 2
        assert _INT_TEN in set_int
        assert _INT_THIRTY not in set_int
        assert set_int.members() == {_INT_TEN, _INT_TWENTY}

    def test_discard_returns_bool(self, set_int: RedisSetInt) -> None:
        set_int.add(_INT_TEN)
        set_int.add(_INT_TWENTY)

        assert set_int.discard(_INT_TWENTY) is True
        assert set_int.discard(_INT_TWENTY) is False
        assert len(set_int) == 1
        assert _INT_TWENTY not in set_int
        assert set_int.members() == {_INT_TEN}

    def test_zero_and_negative_round_trip(
        self, raw_client: redis.Redis, key: str
    ) -> None:
        instance = RedisSetInt(key, redis_uri=REDIS_URI)

        assert instance.add(0) is True
        assert instance.add(-5) is True

        assert raw_client.smembers(key) == {b"0", b"-5"}
        assert instance.members() == {0, -5}
        assert 0 in instance
        assert -5 in instance

    def test_raw_encoding_is_decimal_ascii(
        self, raw_client: redis.Redis, key: str
    ) -> None:
        instance = RedisSetInt(key, redis_uri=REDIS_URI)

        instance.add(42)

        assert raw_client.smembers(key) == {b"42"}
        assert instance.members() == {42}

    def test_clear_returns_bool(self, set_int: RedisSetInt) -> None:
        set_int.add(_INT_TEN)

        assert set_int.clear() is True
        assert len(set_int) == 0
        assert set_int.clear() is False

    def test_bool_is_rejected(self, set_int: RedisSetInt) -> None:
        with pytest.raises(TypeError):
            set_int.add(True)
        with pytest.raises(TypeError):
            set_int.add(False)
        with pytest.raises(TypeError):
            set_int.discard(True)

        assert True not in set_int
        assert False not in set_int

    def test_bool_rejection_emits_no_commands(
        self,
        make_recorded_set: Callable[[type, str], tuple[Any, RecordingClient]],
        key: str,
    ) -> None:
        instance, proxy = make_recorded_set(RedisSetInt, key)

        with pytest.raises(TypeError):
            instance.add(True)
        with pytest.raises(TypeError):
            instance.discard(False)
        assert True not in instance
        assert False not in instance

        assert proxy.calls == []


def test_uuid_initial_set_is_empty(set_uuid: RedisSetUUID) -> None:
    assert len(set_uuid) == 0
    assert _UUID_VALUE not in set_uuid
    assert set_uuid.members() == set()


def test_uuid_add_discard_and_contains(set_uuid: RedisSetUUID) -> None:
    other = uuid4()

    assert set_uuid.add(_UUID_VALUE) is True
    assert set_uuid.add(_UUID_VALUE) is False
    assert set_uuid.add(other) is True
    assert len(set_uuid) == 2
    assert _UUID_VALUE in set_uuid
    assert set_uuid.members() == {_UUID_VALUE, other}

    assert set_uuid.discard(other) is True
    assert set_uuid.discard(other) is False
    assert len(set_uuid) == 1
    assert other not in set_uuid


def test_uuid_raw_encoding_is_standard_hyphenated_string(
    raw_client: redis.Redis, key: str
) -> None:
    instance = RedisSetUUID(key, redis_uri=REDIS_URI)

    instance.add(_UUID_VALUE)

    expected = str(_UUID_VALUE).encode("ascii")
    assert len(expected) == _UUID_STRING_LENGTH
    assert b"-" in expected
    assert raw_client.smembers(key) == {expected}
    assert instance.members() == {_UUID_VALUE}


def test_uuid_clear_returns_bool(set_uuid: RedisSetUUID) -> None:
    set_uuid.add(_UUID_VALUE)

    assert set_uuid.clear() is True
    assert len(set_uuid) == 0
    assert set_uuid.clear() is False


@pytest.mark.parametrize(
    ("set_cls", "value"),
    [
        (RedisSetStr, "alpha"),
        (RedisSetInt, 42),
        (RedisSetUUID, _UUID_VALUE),
    ],
)
def test_pop_uses_spop_without_smembers(
    make_recorded_set: Callable[[type, str], tuple[Any, RecordingClient]],
    key: str,
    set_cls: type,
    value: object,
) -> None:
    instance, proxy = make_recorded_set(set_cls, key)
    instance.add(value)
    proxy.calls.clear()

    popped = instance.pop()

    assert popped == value
    assert proxy.calls == ["spop"]
    assert "smembers" not in proxy.calls
    assert value not in instance
    assert len(instance) == 0

    proxy.calls.clear()
    with pytest.raises(KeyError) as exc_info:
        instance.pop()
    assert exc_info.value.args == (key,)
    assert proxy.calls == ["spop"]


@pytest.mark.parametrize(
    ("set_cls", "invalid"),
    [
        (RedisSetStr, 123),
        (RedisSetStr, True),
        (RedisSetStr, ["list"]),
        (RedisSetInt, "1"),
        (RedisSetInt, 1.5),
        (RedisSetInt, True),
        (RedisSetUUID, str(_UUID_VALUE)),
        (RedisSetUUID, 1),
    ],
)
def test_invalid_type_add_and_discard_raise_without_commands(
    make_recorded_set: Callable[[type, str], tuple[Any, RecordingClient]],
    key: str,
    set_cls: type,
    invalid: object,
) -> None:
    instance, proxy = make_recorded_set(set_cls, key)

    with pytest.raises(TypeError):
        instance.add(invalid)
    with pytest.raises(TypeError):
        instance.discard(invalid)

    assert proxy.calls == []


@pytest.mark.parametrize(
    ("set_cls", "invalid"),
    [
        (RedisSetStr, 123),
        (RedisSetStr, True),
        (RedisSetInt, "1"),
        (RedisSetInt, True),
        (RedisSetInt, 1.0),
        (RedisSetUUID, str(_UUID_VALUE)),
        (RedisSetUUID, 1),
    ],
)
def test_invalid_type_contains_is_false_without_commands(
    make_recorded_set: Callable[[type, str], tuple[Any, RecordingClient]],
    key: str,
    set_cls: type,
    invalid: object,
) -> None:
    instance, proxy = make_recorded_set(set_cls, key)

    assert invalid not in instance
    assert proxy.calls == []


@pytest.mark.parametrize("set_cls", [RedisSetStr, RedisSetInt, RedisSetUUID])
def test_not_mutableset_and_not_iterable(
    make_recorded_set: Callable[[type, str], tuple[Any, RecordingClient]],
    key: str,
    set_cls: type,
) -> None:
    instance, _ = make_recorded_set(set_cls, key)

    assert not isinstance(instance, MutableSet)
    assert not hasattr(instance, "__iter__")
    with pytest.raises(TypeError):
        iter(instance)
