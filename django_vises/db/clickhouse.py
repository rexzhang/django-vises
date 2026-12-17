"""ClickHouse 客户端原语封装 (项目无关, 可独立接入)。

- 外部值一律经 `parameters` + `{name:Type}` 服务端绑定; 表名/列名/窗口等
  SQL 片段仅由调用方以可信常量提供。
- 读边界统一 UTC: 结果行内 naive `datetime` 按 UTC 解释 (`tz_mode` 的连接级
  时区由驱动负责, 本封装只补结果值的时区标注)。
- 驱动异常原样抛出, 由调用方处理; 写入在单次调用内按 batch 切分提交,
  无跨调用缓冲。AsyncClient 绑定创建时的事件循环, 长驻复用限同一循环。
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from types import TracebackType
from typing import TYPE_CHECKING, Any, Self
from urllib.parse import urlparse

import clickhouse_connect
from clickhouse_connect.driver.client import Client
from clickhouse_connect.driver.query import QueryResult

if TYPE_CHECKING:
    from clickhouse_connect.driver.asyncclient import AsyncClient

logger = logging.getLogger(__name__)

__all__ = [
    "AsyncClickHouseClient",
    "ClickHouseClient",
    "ClickHouseConfig",
    "ClickHouseQueryResult",
    "batch_failure_hook",
]

batch_failure_hook: Callable[[str], None] | None = None
"""批写入首次失败与恢复的通知钩子 (默认仅日志); 钩子自身的异常会被记录并吞掉,
不影响写入结果与原驱动异常。"""


def _notify(message: str) -> None:
    """通知钩子的安全执行: 记录钩子自身异常, 不向上传播。"""
    if batch_failure_hook is None:
        return
    try:
        batch_failure_hook(message)
    except Exception:
        logger.exception("batch_failure_hook raised; ignored")


# 写入失败状态沿 (模块级, sync/async 分状态): 跨实例去重首败通知并在恢复时上报。
@dataclass
class _WriteFailureState:
    mode: str
    failed: bool = False

    def record_failure(self, table: str, written: int, exc: Exception) -> None:
        logger.error(
            f"batch insert failed after {written} rows: table={table} error={exc}"
        )
        if self.failed:
            return
        self.failed = True
        _notify(f"clickhouse {self.mode} batch write failed: {table}")

    def record_recovery(self, table: str) -> None:
        if not self.failed:
            return
        self.failed = False
        logger.info(f"clickhouse {self.mode} batch write recovered: table={table}")
        _notify(f"clickhouse {self.mode} batch write recovered: {table}")


_sync_write_state = _WriteFailureState("sync")
_async_write_state = _WriteFailureState("async")


_RESERVED_DRIVER_OPTION_KEYS: frozenset[str] = frozenset(
    {
        "dsn",
        "host",
        "port",
        "interface",
        "username",
        "user",
        "user_name",
        "password",
        "database",
        "access_token",
        "token_provider",
        "connect_timeout",
        "send_receive_timeout",
    }
)


def _validate_positive_int(name: str, value: int) -> None:
    if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
        raise ValueError(f"{name} 必须为正整数: {value!r}")


@dataclass(frozen=True)
class ClickHouseConfig:
    """ClickHouse 连接配置。

    通过 url 与分字段配置连接，或通过 dsn 透传整段 DSN；
    超时与分批大小必须为正整数，driver_options 作为驱动工厂 kwargs 缺省值；
    各字段校验与保留键限制见 __post_init__。
    """

    url: str
    user: str = "default"
    password: str = ""
    database: str = ""
    connect_timeout_s: int = 10
    """连接超时秒数；必须为正整数。"""
    send_receive_timeout_s: int = 300
    """发送与接收超时秒数；必须为正整数。"""
    insert_batch_size: int = 1_000
    """单次 insert 分批写入大小；必须为正整数。"""
    dsn: str = ""
    """带凭据的整段 DSN (非空时原样透传驱动 `dsn` 参数, 优先于分字段)。"""
    driver_options: Mapping[str, Any] = field(default_factory=dict)
    """驱动工厂 kwargs 缺省值; DSN 查询参数在驱动侧覆盖同名 kwargs。"""

    def __post_init__(self) -> None:
        # 去除 url 与 dsn 首尾空白
        object.__setattr__(self, "url", self.url.strip())
        object.__setattr__(self, "dsn", self.dsn.strip())
        # url 与 dsn 至少需要一个非空
        if not (self.url or self.dsn):
            raise ValueError("url 与 dsn 至少需要一个非空")
        # 超时与分批大小必须为正整数
        _validate_positive_int("connect_timeout_s", self.connect_timeout_s)
        _validate_positive_int("send_receive_timeout_s", self.send_receive_timeout_s)
        _validate_positive_int("insert_batch_size", self.insert_batch_size)
        # driver_options 必须为字符串键的 Mapping，且不允许保留键
        if not isinstance(self.driver_options, Mapping):
            raise ValueError(
                f"driver_options 必须为 Mapping: {type(self.driver_options).__name__}"
            )
        for key in self.driver_options:
            if not isinstance(key, str):
                raise ValueError(f"driver_options 的键必须为字符串: {key!r}")
            if key in _RESERVED_DRIVER_OPTION_KEYS:
                raise ValueError(f"driver_options 不允许包含保留键: {key}")
        # 复制为普通 dict，避免外部映射变化影响冻结配置
        object.__setattr__(self, "driver_options", dict(self.driver_options))


@dataclass(frozen=True)
class ClickHouseQueryResult:
    column_names: tuple[str, ...]
    rows: list[tuple[Any, ...]]
    column_types: tuple[str, ...] = ()
    """各列的驱动类型名 (如 Nullable(String)); 由 query 结果填充。"""

    def as_dicts(self) -> list[dict[str, Any]]:
        """按列名将结果行转换为字典列表。"""
        return [dict(zip(self.column_names, row)) for row in self.rows]


def _normalize_utc(value: Any) -> Any:
    """递归补 UTC: 嵌套 tuple/list/dict 内的 naive datetime 均按 UTC 解释。"""
    if isinstance(value, datetime):
        return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value
    if type(value) is tuple:
        return tuple(_normalize_utc(item) for item in value)
    if type(value) is list:
        return [_normalize_utc(item) for item in value]
    if type(value) is dict:
        return {key: _normalize_utc(item) for key, item in value.items()}
    return value


@dataclass(frozen=True)
class _Endpoint:
    interface: str
    host: str
    port: int


def _parse_endpoint(url: str) -> _Endpoint:
    parsed = urlparse(url)
    interface = (parsed.scheme or "http").lower()
    host = parsed.hostname or "localhost"
    if parsed.port:
        port = parsed.port
    else:
        port = 8443 if interface == "https" else 8123
    return _Endpoint(interface, host, port)


def _client_kwargs(config: ClickHouseConfig) -> dict[str, Any]:
    kwargs: dict[str, Any] = dict(config.driver_options)
    kwargs["connect_timeout"] = config.connect_timeout_s
    kwargs["send_receive_timeout"] = config.send_receive_timeout_s
    if config.dsn:
        kwargs["dsn"] = config.dsn
        kwargs["database"] = config.database
        return kwargs
    endpoint = _parse_endpoint(config.url)
    kwargs.update(
        host=endpoint.host,
        port=endpoint.port,
        interface=endpoint.interface,
        username=config.user,
        password=config.password,
        database=config.database,
    )
    return kwargs


def _map_query_result(result: QueryResult) -> ClickHouseQueryResult:
    rows = [tuple(_normalize_utc(v) for v in row) for row in result.result_rows]
    column_types = tuple(col_type.name for col_type in result.column_types)
    return ClickHouseQueryResult(
        column_names=tuple(result.column_names),
        rows=rows,
        column_types=column_types,
    )


def _bound_parameters(parameters: Mapping[str, Any] | None) -> dict[str, Any] | None:
    return dict(parameters) if parameters else None


def _batches(
    rows: Sequence[Sequence[Any]], size: int
) -> Iterator[list[tuple[Any, ...]]]:
    for start in range(0, len(rows), size):
        yield [tuple(row) for row in rows[start : start + size]]


class ClickHouseClient:
    """同步客户端封装。显式 `open()`/`close()` 长驻复用, 或 `with` 语法糖。"""

    def __init__(self, config: ClickHouseConfig) -> None:
        self._config = config
        self._client: Client | None = None

    def open(self) -> None:
        """幂等建连: 已连接时无操作。"""
        if self._client is not None:
            return
        self._client = clickhouse_connect.get_client(**_client_kwargs(self._config))

    def close(self) -> None:
        """幂等关闭: 未连接时无操作; 驱动关闭成功后清空引用。"""
        if self._client is None:
            return
        self._client.close()
        self._client = None

    def __enter__(self) -> Self:
        self.open()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        self.close()

    def _require_client(self) -> Client:
        if self._client is None:
            raise RuntimeError("客户端未连接: 先使用 with 语句或调用 open()")
        return self._client

    def query(
        self, sql: str, parameters: Mapping[str, Any] | None = None
    ) -> ClickHouseQueryResult:
        """执行查询并返回 ClickHouseQueryResult；parameters 使用服务端参数绑定。"""
        result = self._require_client().query(
            sql, parameters=_bound_parameters(parameters)
        )
        return _map_query_result(result)

    def command(self, sql: str, parameters: Mapping[str, Any] | None = None) -> str:
        """执行不返回结果集的 SQL 命令并返回字符串结果。"""
        result = self._require_client().command(
            sql, parameters=_bound_parameters(parameters)
        )
        return str(result)

    def insert(
        self, table: str, columns: Sequence[str], rows: Sequence[Sequence[Any]]
    ) -> int:
        """按 insert_batch_size 分批写入并返回实际写入行数；空 rows 返回 0。"""
        client = self._require_client()
        if not rows:
            return 0
        written = 0
        try:
            for batch in _batches(rows, self._config.insert_batch_size):
                client.insert(table=table, data=batch, column_names=list(columns))
                written += len(batch)
        except Exception as exc:
            _sync_write_state.record_failure(table, written, exc)
            raise
        _sync_write_state.record_recovery(table)
        return written


class AsyncClickHouseClient:
    """异步客户端封装 (AsyncClient 绑定事件循环, 长驻复用限同一循环)。

    建连与关闭经 `asyncio.Lock` 串行化, 防并发空引用竞态。
    """

    def __init__(self, config: ClickHouseConfig) -> None:
        self._config = config
        self._aclient: AsyncClient | None = None
        self._lock = asyncio.Lock()

    async def open(self) -> None:
        async with self._lock:
            if self._aclient is not None:
                return
            self._aclient = await clickhouse_connect.get_async_client(
                **_client_kwargs(self._config)
            )

    async def close(self) -> None:
        async with self._lock:
            if self._aclient is None:
                return
            await self._aclient.close()
            self._aclient = None

    async def __aenter__(self) -> Self:
        await self.open()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        await self.close()

    def _require_client(self) -> AsyncClient:
        if self._aclient is None:
            raise RuntimeError("客户端未连接: 先使用 async with 语句或 await open()")
        return self._aclient

    async def query(
        self, sql: str, parameters: Mapping[str, Any] | None = None
    ) -> ClickHouseQueryResult:
        """异步执行查询并返回 ClickHouseQueryResult；parameters 使用服务端参数绑定。"""
        result = await self._require_client().query(
            sql, parameters=_bound_parameters(parameters)
        )
        return _map_query_result(result)

    async def command(
        self, sql: str, parameters: Mapping[str, Any] | None = None
    ) -> str:
        """异步执行不返回结果集的 SQL 命令并返回字符串结果。"""
        result = await self._require_client().command(
            sql, parameters=_bound_parameters(parameters)
        )
        return str(result)

    async def insert(
        self, table: str, columns: Sequence[str], rows: Sequence[Sequence[Any]]
    ) -> int:
        """异步按 insert_batch_size 分批写入并返回实际写入行数；空 rows 返回 0。"""
        aclient = self._require_client()
        if not rows:
            return 0
        written = 0
        try:
            for batch in _batches(rows, self._config.insert_batch_size):
                await aclient.insert(
                    table=table, data=batch, column_names=list(columns)
                )
                written += len(batch)
        except Exception as exc:
            _async_write_state.record_failure(table, written, exc)
            raise
        _async_write_state.record_recovery(table)
        return written
