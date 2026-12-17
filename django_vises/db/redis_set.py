from abc import ABC, abstractmethod
from typing import cast
from uuid import UUID

import redis

DEFAULT_REDIS_URI = "redis://localhost:6379/0"


class RedisSet[T](ABC):
    def __init__(self, key: str, *, redis_uri: str = DEFAULT_REDIS_URI) -> None:
        if not key:
            raise ValueError("key must not be empty")

        self._key = key
        self._conn = redis.from_url(url=redis_uri)

    @property
    def key(self) -> str:
        return self._key

    def add(self, value: T) -> bool:
        return self._sadd(self._encode(value)) == 1

    def discard(self, value: T) -> bool:
        return self._srem(self._encode(value)) == 1

    def pop(self) -> T:
        raw = self._spop()
        if raw is None:
            raise KeyError(self.key)
        return self._decode(raw)

    def clear(self) -> bool:
        return self._delete() == 1

    def members(self) -> set[T]:
        return {self._decode(raw) for raw in self._smembers()}

    def __contains__(self, value: object) -> bool:
        encoded = self._try_encode(value)
        if encoded is None:
            return False
        return self._sismember(encoded) == 1

    def __len__(self) -> int:
        return self._scard()

    def __repr__(self) -> str:
        return f"{type(self).__name__}(key={self.key!r})"

    def _encode(self, value: T) -> str:
        encoded = self._try_encode(value)
        if encoded is None:
            raise TypeError(
                f"{type(self).__name__} does not accept {type(value).__name__}"
            )
        return encoded

    @abstractmethod
    def _try_encode(self, value: object) -> str | None: ...

    @abstractmethod
    def _decode(self, raw: bytes) -> T: ...

    def _sadd(self, item: str) -> int:
        return self._conn.sadd(self._key, item)

    def _srem(self, item: str) -> int:
        return self._conn.srem(self._key, item)

    def _sismember(self, item: str) -> int:
        return cast("int", self._conn.sismember(self._key, item))

    def _spop(self) -> bytes | None:
        return cast("bytes | None", self._conn.spop(self._key))

    def _delete(self) -> int:
        return self._conn.delete(self._key)

    def _smembers(self) -> set[bytes]:
        return cast("set[bytes]", self._conn.smembers(self._key))

    def _scard(self) -> int:
        return self._conn.scard(self._key)


class RedisSetStr(RedisSet[str]):
    def _try_encode(self, value: object) -> str | None:
        if not isinstance(value, str):
            return None
        return value

    def _decode(self, raw: bytes) -> str:
        return raw.decode("utf-8")


class RedisSetInt(RedisSet[int]):
    def _try_encode(self, value: object) -> str | None:
        if isinstance(value, bool) or not isinstance(value, int):
            return None
        return str(value)

    def _decode(self, raw: bytes) -> int:
        return int(raw.decode("ascii"))


class RedisSetUUID(RedisSet[UUID]):
    def _try_encode(self, value: object) -> str | None:
        if not isinstance(value, UUID):
            return None
        return str(value)

    def _decode(self, raw: bytes) -> UUID:
        return UUID(raw.decode("ascii"))
