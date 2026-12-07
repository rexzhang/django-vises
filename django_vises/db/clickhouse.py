"""ClickHouse 客户端原语封装 (项目无关, 可独立接入)。

- 外部值一律经 `parameters` + `{name:Type}` 服务端绑定; 表名/列名/窗口等
  SQL 片段仅由调用方以可信常量提供。
- 读边界统一 UTC: 结果行内 naive `datetime` 按 UTC 解释 (`tz_mode` 的连接级
  时区由驱动负责, 本封装只补结果值的时区标注)。
- 驱动异常原样抛出, 由调用方处理; 写入在单次调用内按 batch 切分提交,
  无跨调用缓冲。AsyncClient 绑定创建时的事件循环, 长驻复用限同一循环。
"""

import asyncio
import logging
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from types import TracebackType
from typing import Any, Self
from urllib.parse import urlparse

import clickhouse_connect
from clickhouse_connect.driver.client import Client

logger = logging.getLogger(__name__)

UTC = timezone.utc

batch_failure_hook: Callable[[str], None] | None = None
"""批写入首次失败与恢复的通知钩子 (默认仅日志); 钩子自身的异常会被记录并吞掉,
不影响写入结果与原驱动异常。"""

# 写入失败状态沿 (模块级, sync/async 分池): 跨实例去重首败通知并在恢复时上报。
_sync_write_failed = False
_async_write_failed = False


def _notify(message: str) -> None:
    """通知钩子的安全执行: 记录钩子自身异常, 不向上传播。"""
    if batch_failure_hook is None:
        return
    try:
        batch_failure_hook(message)
    except Exception:
        logger.exception("batch_failure_hook raised; ignored")


@dataclass(frozen=True)
class ClickHouseConfig:
    url: str
    user: str = "default"
    password: str = ""
    database: str = ""
    timeout_ms: int = 10_000
    insert_batch_size: int = 1_000
    dsn: str = ""
    """带凭据的整段 DSN (非空时原样透传驱动 `dsn` 参数, 优先于分字段)。"""

    def __post_init__(self) -> None:
        if self.insert_batch_size <= 0:
            raise ValueError(f"insert_batch_size 必须为正数: {self.insert_batch_size}")


@dataclass(frozen=True)
class ClickHouseQueryResult:
    column_names: tuple[str, ...]
    rows: list[tuple[Any, ...]]
    column_types: tuple[str, ...] = ()
    """各列的驱动类型名 (如 Nullable(String)); 由 query 结果填充。"""


def _attach_utc(value: Any) -> Any:
    if isinstance(value, datetime) and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def _parse_endpoint(url: str) -> tuple[str, str, int]:
    parsed = urlparse(url)
    interface = (parsed.scheme or "http").lower()
    host = parsed.hostname or "localhost"
    if parsed.port:
        port = parsed.port
    else:
        port = 8443 if interface == "https" else 8123
    return interface, host, port


def _batch_kwargs(config: ClickHouseConfig) -> dict[str, Any]:
    timeout = max(1, config.timeout_ms // 1000)
    return {"connect_timeout": timeout, "send_receive_timeout": timeout}


class ClickHouseConnect:
    """同步客户端封装。显式 `open()`/`close()` 长驻复用, 或 `with` 语法糖。"""

    def __init__(self, config: ClickHouseConfig) -> None:
        self._config = config
        self._client: Client | None = None

    def open(self) -> None:
        """幂等建连: 已连接时无操作。"""
        if self._client is not None:
            return
        kwargs: dict[str, Any] = dict(_batch_kwargs(self._config))
        if self._config.dsn:
            client = clickhouse_connect.get_client(
                dsn=self._config.dsn, database=self._config.database, **kwargs
            )
        else:
            interface, host, port = _parse_endpoint(self._config.url)
            client = clickhouse_connect.get_client(
                host=host,
                port=port,
                interface=interface,
                username=self._config.user,
                password=self._config.password,
                database=self._config.database,
                **kwargs,
            )
        self._client = client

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

    def query(self, sql: str, parameters: Mapping[str, Any] | None = None) -> Any:
        result = self._require_client().query(
            sql, parameters=dict(parameters) if parameters else None
        )
        rows = [tuple(_attach_utc(v) for v in row) for row in result.result_rows]
        column_types = tuple(col_type.name for col_type in result.column_types)
        return ClickHouseQueryResult(
            column_names=tuple(result.column_names),
            rows=rows,
            column_types=column_types,
        )

    def command(self, sql: str, parameters: Mapping[str, Any] | None = None) -> str:
        result = self._require_client().command(
            sql, parameters=dict(parameters) if parameters else None
        )
        return str(result)

    def insert(
        self, table: str, columns: Sequence[str], rows: Sequence[Sequence[Any]]
    ) -> int:
        global _sync_write_failed
        client = self._require_client()
        if not rows:
            return 0
        written = 0
        start = 0
        size = self._config.insert_batch_size
        try:
            while start < len(rows):
                batch = [tuple(row) for row in rows[start : start + size]]
                client.insert(table=table, data=batch, column_names=list(columns))
                written += len(batch)
                start += size
        except Exception as exc:
            logger.error(
                "batch insert failed after %s rows: table=%s error=%s",
                written,
                table,
                exc,
            )
            if not _sync_write_failed:
                _sync_write_failed = True
                _notify(f"clickhouse sync batch write failed: {table}")
            raise
        if _sync_write_failed:
            _sync_write_failed = False
            logger.info("clickhouse sync batch write recovered: table=%s", table)
            _notify(f"clickhouse sync batch write recovered: {table}")
        return written


class AsyncClickHouseConnect:
    """异步客户端封装 (AsyncClient 绑定事件循环, 长驻复用限同一循环)。

    建连与关闭经 `asyncio.Lock` 串行化, 防并发空引用竞态。
    """

    def __init__(self, config: ClickHouseConfig) -> None:
        self._config = config
        self._aclient: Any | None = None
        self._lock = asyncio.Lock()

    async def connect(self) -> None:
        async with self._lock:
            if self._aclient is not None:
                return
            kwargs: dict[str, Any] = dict(_batch_kwargs(self._config))
            if self._config.dsn:
                aclient = await clickhouse_connect.get_async_client(
                    dsn=self._config.dsn, database=self._config.database, **kwargs
                )
            else:
                interface, host, port = _parse_endpoint(self._config.url)
                aclient = await clickhouse_connect.get_async_client(
                    host=host,
                    port=port,
                    interface=interface,
                    username=self._config.user,
                    password=self._config.password,
                    database=self._config.database,
                    **kwargs,
                )
            self._aclient = aclient

    async def close(self) -> None:
        async with self._lock:
            if self._aclient is None:
                return
            await self._aclient.close()
            self._aclient = None

    async def __aenter__(self) -> Self:
        await self.connect()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        await self.close()

    def _require_client(self) -> Any:
        if self._aclient is None:
            raise RuntimeError("客户端未连接: 先使用 async with 语句或 await connect()")
        return self._aclient

    async def query(self, sql: str, parameters: Mapping[str, Any] | None = None) -> Any:
        result = await self._require_client().query(
            sql, parameters=dict(parameters) if parameters else None
        )
        rows = [tuple(_attach_utc(v) for v in row) for row in result.result_rows]
        column_types = tuple(col_type.name for col_type in result.column_types)
        return ClickHouseQueryResult(
            column_names=tuple(result.column_names),
            rows=rows,
            column_types=column_types,
        )

    async def command(
        self, sql: str, parameters: Mapping[str, Any] | None = None
    ) -> str:
        result = await self._require_client().command(
            sql, parameters=dict(parameters) if parameters else None
        )
        return str(result)

    async def insert(
        self, table: str, columns: Sequence[str], rows: Sequence[Sequence[Any]]
    ) -> int:
        global _async_write_failed
        aclient = self._require_client()
        if not rows:
            return 0
        written = 0
        size = self._config.insert_batch_size
        start = 0
        try:
            while start < len(rows):
                batch = [tuple(row) for row in rows[start : start + size]]
                await aclient.insert(
                    table=table, data=batch, column_names=list(columns)
                )
                written += len(batch)
                start += size
        except Exception as exc:
            logger.error(
                "batch insert failed after %s rows: table=%s error=%s",
                written,
                table,
                exc,
            )
            if not _async_write_failed:
                _async_write_failed = True
                _notify(f"clickhouse async batch write failed: {table}")
            raise
        if _async_write_failed:
            _async_write_failed = False
            logger.info("clickhouse async batch write recovered: table=%s", table)
            _notify(f"clickhouse async batch write recovered: {table}")
        return written
