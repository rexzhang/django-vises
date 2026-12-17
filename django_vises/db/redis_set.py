"""基于 Redis 的集合封装。

- 所有集合操作显式对应单一 Redis 命令，不继承 MutableSet，不实现 __iter__，
  避免隐式全量读取；members() 是唯一全量读取接口。
- 构造函数仅绑定 key 并创建 Redis 客户端，不执行 Redis 命令，无写入或删除副作用。
- 非法类型在 add/discard 发命令前抛 TypeError；__contains__ 对非法类型直接返回 False。
- 编码规则：字符串按 UTF-8 原样写入；整数按十进制 ASCII 写入且拒绝 bool；
  UUID 按标准带连字符字符串写入。
- pop() 使用 SPOP，空集合抛 KeyError；__repr__ 仅包含类型名与 key，不访问 Redis。
"""

from abc import ABC, abstractmethod
from typing import cast
from uuid import UUID

import redis

DEFAULT_REDIS_URI = "redis://localhost:6379/0"


class RedisSet[T](ABC):
    """Redis 集合抽象基类，由子类实现具体类型的编解码与校验。"""

    def __init__(self, key: str, *, redis_uri: str = DEFAULT_REDIS_URI) -> None:
        """绑定 Redis 键名并创建客户端；key 为空时抛 ValueError，不访问 Redis。"""
        if not key:
            raise ValueError("key must not be empty")

        self._key = key
        self._conn = redis.from_url(url=redis_uri)

    @property
    def key(self) -> str:
        """返回 Redis 键名。"""
        return self._key

    def add(self, value: T) -> bool:
        """对应 SADD：新增返回 True，已存在返回 False；非法类型抛 TypeError。"""
        return self._sadd(self._encode(value)) == 1

    def discard(self, value: T) -> bool:
        """对应 SREM：删除返回 True，不存在返回 False；非法类型抛 TypeError。"""
        return self._srem(self._encode(value)) == 1

    def pop(self) -> T:
        """对应 SPOP：随机弹出一项并移除；空集合抛 KeyError。"""
        raw = self._spop()
        if raw is None:
            raise KeyError(self.key)
        return self._decode(raw)

    def clear(self) -> bool:
        """对应 DEL：删除键返回 True，键不存在返回 False。"""
        return self._delete() == 1

    def members(self) -> set[T]:
        """对应 SMEMBERS：返回解码后的成员快照，是唯一全量读取接口。"""
        return {self._decode(raw) for raw in self._smembers()}

    def __contains__(self, value: object) -> bool:
        """对应 SISMEMBER：非法类型直接返回 False 且不发送 Redis 命令。"""
        encoded = self._try_encode(value)
        if encoded is None:
            return False
        return self._sismember(encoded) == 1

    def __len__(self) -> int:
        """对应 SCARD：返回集合元素数量。"""
        return self._scard()

    def __repr__(self) -> str:
        """返回仅含类型名与 key 的表示，不访问 Redis。"""
        return f"{type(self).__name__}(key={self.key!r})"

    def _encode(self, value: T) -> str:
        """校验并编码待写入的值；非法类型抛 TypeError。"""
        encoded = self._try_encode(value)
        if encoded is None:
            raise TypeError(
                f"{type(self).__name__} does not accept {type(value).__name__}"
            )
        return encoded

    @abstractmethod
    def _try_encode(self, value: object) -> str | None:
        """尝试将值编码为 Redis 字符串；类型不符返回 None。"""
        ...

    @abstractmethod
    def _decode(self, raw: bytes) -> T:
        """将 Redis 返回的字节解码为对应元素类型。"""
        ...

    # Redis 命令访问器：redis-py 返回标注含同步/异步联合，在基类集中收窄。
    def _sadd(self, item: str) -> int:
        """执行 SADD 并返回整数结果。"""
        return self._conn.sadd(self._key, item)

    def _srem(self, item: str) -> int:
        """执行 SREM 并返回整数结果。"""
        return self._conn.srem(self._key, item)

    def _sismember(self, item: str) -> int:
        """执行 SISMEMBER 并返回 0 或 1。"""
        return cast("int", self._conn.sismember(self._key, item))

    def _spop(self) -> bytes | None:
        """执行单元素 SPOP，键为空时返回 None。"""
        return cast("bytes | None", self._conn.spop(self._key))

    def _delete(self) -> int:
        """执行 DEL 并返回删除键数量。"""
        return self._conn.delete(self._key)

    def _smembers(self) -> set[bytes]:
        """执行 SMEMBERS 并返回原始字节集合。"""
        return cast("set[bytes]", self._conn.smembers(self._key))

    def _scard(self) -> int:
        """执行 SCARD 并返回集合大小。"""
        return self._conn.scard(self._key)


class RedisSetStr(RedisSet[str]):
    """字符串集合：仅接受 str，按 UTF-8 原样编解码。"""

    def _try_encode(self, value: object) -> str | None:
        if not isinstance(value, str):
            return None
        return value

    def _decode(self, raw: bytes) -> str:
        return raw.decode("utf-8")


class RedisSetInt(RedisSet[int]):
    """整数集合：仅接受 int 且拒绝 bool，按十进制 ASCII 编解码。"""

    def _try_encode(self, value: object) -> str | None:
        if isinstance(value, bool) or not isinstance(value, int):
            return None
        return str(value)

    def _decode(self, raw: bytes) -> int:
        return int(raw.decode("ascii"))


class RedisSetUUID(RedisSet[UUID]):
    """UUID 集合：仅接受 UUID，按标准带连字符字符串编解码。"""

    def _try_encode(self, value: object) -> str | None:
        if not isinstance(value, UUID):
            return None
        return str(value)

    def _decode(self, raw: bytes) -> UUID:
        return UUID(raw.decode("ascii"))
