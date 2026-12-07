"""django_vises.db.clickhouse 的行为测试 (mock 驱动工厂, 不真实建连)。"""

import ast
import inspect
from datetime import UTC, datetime
from typing import Any
from unittest import mock

import clickhouse_connect
import pytest

from django_vises.db import clickhouse as db_clickhouse
from django_vises.db.clickhouse import (
    AsyncClickHouseConnect,
    ClickHouseConfig,
    ClickHouseConnect,
    ClickHouseQueryResult,
)

URL = "http://localhost:8123"
DSN = "clickhouse://user:pass@example.com:8123/wy_bmp"
TABLE = "t"
COLUMNS = ["a", "b"]
ROW = (1, 2)
CONFIG = ClickHouseConfig(url=URL, insert_batch_size=2)


def make_query_result() -> Any:
    col_type = mock.Mock()
    col_type.name = "DateTime64(3, 'UTC')"
    result = mock.Mock()
    result.result_rows = [(datetime(2026, 12, 7, 12, 0, 0), 5)]
    result.column_names = ["ts", "v"]
    result.column_types = [col_type, col_type]
    return result


class TestConfig:
    def test_insert_batch_size_must_be_positive(self) -> None:
        with pytest.raises(ValueError, match="正数"):
            ClickHouseConfig(url=URL, insert_batch_size=0)


class TestParseEndpoint:
    def test_http_with_explicit_port(self) -> None:
        assert db_clickhouse._parse_endpoint("http://ch.example.com:9000") == (
            "http",
            "ch.example.com",
            9000,
        )

    def test_https_default_port(self) -> None:
        assert db_clickhouse._parse_endpoint("https://ch.example.com") == (
            "https",
            "ch.example.com",
            8443,
        )

    def test_http_default_port(self) -> None:
        assert db_clickhouse._parse_endpoint("") == ("http", "localhost", 8123)


class TestAttachUtc:
    def test_naive_datetime_gets_utc(self) -> None:
        naive = datetime(2026, 12, 7, 12, 0, 0)
        attached = db_clickhouse._attach_utc(naive)
        assert attached.tzinfo is UTC

    def test_aware_datetime_passthrough(self) -> None:
        aware = datetime(2026, 12, 7, 12, 0, 0, tzinfo=UTC)
        assert db_clickhouse._attach_utc(aware) is aware

    def test_non_datetime_passthrough(self) -> None:
        assert db_clickhouse._attach_utc(7) == 7
        assert db_clickhouse._attach_utc("x") == "x"


class TestSyncConnect:
    def test_open_passes_fields_and_idempotent(self) -> None:
        conn = ClickHouseConnect(CONFIG)
        with mock.patch.object(
            clickhouse_connect, "get_client", return_value=mock.Mock()
        ) as factory:
            conn.open()
            conn.open()
        assert factory.call_count == 1
        kwargs = factory.call_args.kwargs
        assert (kwargs["host"], kwargs["port"], kwargs["interface"]) == (
            "localhost",
            8123,
            "http",
        )
        assert kwargs["username"] == CONFIG.user
        assert kwargs["connect_timeout"] == 10
        assert kwargs["send_receive_timeout"] == 10

    def test_open_with_dsn_passes_dsn_directly(self) -> None:
        conn = ClickHouseConnect(ClickHouseConfig(url=URL, dsn=DSN))
        with mock.patch.object(
            clickhouse_connect, "get_client", return_value=mock.Mock()
        ) as factory:
            conn.open()
        assert factory.call_args.kwargs["dsn"] == DSN

    def test_query_maps_result_and_column_types(self) -> None:
        conn = ClickHouseConnect(CONFIG)
        client = mock.Mock()
        client.query.return_value = make_query_result()
        with mock.patch.object(clickhouse_connect, "get_client", return_value=client):
            conn.open()
        result = conn.query("SELECT ts, v FROM t")
        assert isinstance(result, ClickHouseQueryResult)
        assert result.column_names == ("ts", "v")
        assert result.column_types == ("DateTime64(3, 'UTC')", "DateTime64(3, 'UTC')")
        assert result.rows == [(datetime(2026, 12, 7, 12, 0, 0, tzinfo=UTC), 5)]

    def test_insert_slices_into_batches(self) -> None:
        conn = ClickHouseConnect(CONFIG)
        client = mock.Mock()
        client.insert.return_value = None
        with mock.patch.object(clickhouse_connect, "get_client", return_value=client):
            conn.open()
            written = conn.insert(TABLE, COLUMNS, [ROW, ROW, ROW])
        assert written == 3
        sizes = [len(call.kwargs["data"]) for call in client.insert.call_args_list]
        assert sizes == [2, 1]
        assert all(
            call.kwargs["table"] == TABLE for call in client.insert.call_args_list
        )

    def test_operations_require_connection(self) -> None:
        conn = ClickHouseConnect(CONFIG)
        with pytest.raises(RuntimeError, match="open"):
            conn.insert(TABLE, COLUMNS, [ROW])
        with pytest.raises(RuntimeError, match="open"):
            conn.query("SELECT 1")
        with pytest.raises(RuntimeError, match="open"):
            conn.command("CREATE TABLE t (x UInt8) ENGINE MergeTree ORDER BY tuple()")

    def test_with_body_exception_propagates_and_still_closes(self) -> None:
        conn = ClickHouseConnect(CONFIG)
        client = mock.Mock()
        with mock.patch.object(clickhouse_connect, "get_client", return_value=client):
            with pytest.raises(RuntimeError, match="boom"):
                with conn:
                    raise RuntimeError("boom")
        assert conn._client is None  # noqa: SLF001
        client.close.assert_called_once()

    def test_close_idempotent(self) -> None:
        conn = ClickHouseConnect(CONFIG)
        client = mock.Mock()
        with mock.patch.object(clickhouse_connect, "get_client", return_value=client):
            conn.open()
        conn.close()
        conn.close()
        assert client.close.call_count == 1


class TestFailureHook:
    def test_state_pooled_across_instances_with_recovery(self) -> None:
        hooks: list[str] = []
        db_clickhouse._sync_write_failed = False  # noqa: SLF001
        with mock.patch.object(db_clickhouse, "batch_failure_hook", hooks.append):
            first = ClickHouseConnect(CONFIG)
            client_a = mock.Mock()
            client_a.insert.side_effect = ConnectionError("down")
            client_b = mock.Mock()
            client_b.insert.side_effect = ConnectionError("down")
            with mock.patch.object(
                clickhouse_connect, "get_client", return_value=client_a
            ):
                first.open()
                with pytest.raises(ConnectionError):
                    first.insert(TABLE, COLUMNS, [ROW])
            with mock.patch.object(
                clickhouse_connect, "get_client", return_value=client_b
            ):
                second = ClickHouseConnect(CONFIG)
                second.open()
                with pytest.raises(ConnectionError):
                    second.insert(TABLE, COLUMNS, [ROW])
                assert hooks == [
                    "clickhouse sync batch write failed: t"
                ]  # 第二实例失败仍静默 (分池状态跨实例去重)
                third = ClickHouseConnect(CONFIG)
                client_c = mock.Mock()
                with mock.patch.object(
                    clickhouse_connect, "get_client", return_value=client_c
                ):
                    third.open()
                    assert third.insert(TABLE, COLUMNS, [ROW, ROW, ROW]) == 3
        assert hooks == [
            "clickhouse sync batch write failed: t",
            "clickhouse sync batch write recovered: t",
        ]

    def test_hook_exception_does_not_pollute_write(self) -> None:
        def bad_hook(_message: str) -> None:
            raise RuntimeError("hook broke")

        conn = ClickHouseConnect(CONFIG)
        client = mock.Mock()
        with mock.patch.object(db_clickhouse, "batch_failure_hook", bad_hook):
            with mock.patch.object(
                clickhouse_connect, "get_client", return_value=client
            ):
                conn.open()
                assert conn.insert(TABLE, COLUMNS, [ROW]) == 1


class TestAsyncConnect:
    async def test_connect_passes_fields_and_serialized(self) -> None:
        conn = AsyncClickHouseConnect(CONFIG)
        with mock.patch.object(
            clickhouse_connect,
            "get_async_client",
            new_callable=mock.AsyncMock,
            return_value=mock.Mock(),
        ) as factory:
            await conn.connect()
            await conn.connect()
        assert factory.call_count == 1
        kwargs = factory.call_args.kwargs
        assert kwargs["host"] == "localhost"
        assert kwargs["connect_timeout"] == 10

    async def test_connect_with_dsn(self) -> None:
        conn = AsyncClickHouseConnect(ClickHouseConfig(url=URL, dsn=DSN))
        with mock.patch.object(
            clickhouse_connect,
            "get_async_client",
            new_callable=mock.AsyncMock,
            return_value=mock.Mock(),
        ) as factory:
            await conn.connect()
        assert factory.call_args.kwargs["dsn"] == DSN

    async def test_query_and_insert(self) -> None:
        conn = AsyncClickHouseConnect(CONFIG)
        aclient = mock.Mock()
        aclient.query = mock.AsyncMock(return_value=make_query_result())
        aclient.insert = mock.AsyncMock()
        with mock.patch.object(
            clickhouse_connect,
            "get_async_client",
            new_callable=mock.AsyncMock,
            return_value=aclient,
        ):
            await conn.connect()
            result = await conn.query("SELECT ts, v FROM t")
            assert result.column_types == (
                "DateTime64(3, 'UTC')",
                "DateTime64(3, 'UTC')",
            )
            assert await conn.insert(TABLE, COLUMNS, [ROW, ROW, ROW]) == 3
        sizes = [len(call.kwargs["data"]) for call in aclient.insert.call_args_list]
        assert sizes == [2, 1]

    async def test_operations_require_connection(self) -> None:
        conn = AsyncClickHouseConnect(CONFIG)
        with pytest.raises(RuntimeError, match="connect"):
            await conn.insert(TABLE, COLUMNS, [ROW])
        with pytest.raises(RuntimeError, match="connect"):
            await conn.query("SELECT 1")

    async def test_async_state_pool_independent_from_sync(self) -> None:
        hooks: list[str] = []
        conn = AsyncClickHouseConnect(CONFIG)
        aclient = mock.Mock()
        aclient.insert = mock.AsyncMock(side_effect=ConnectionError("down"))
        with mock.patch.object(db_clickhouse, "batch_failure_hook", hooks.append):
            with mock.patch.object(
                clickhouse_connect,
                "get_async_client",
                new_callable=mock.AsyncMock,
                return_value=aclient,
            ):
                await conn.connect()
                with pytest.raises(ConnectionError):
                    await conn.insert(TABLE, COLUMNS, [ROW])
        assert hooks == ["clickhouse async batch write failed: t"]


class TestImportableWithoutAsyncExtra:
    def test_module_top_level_has_no_asyncclient_import(self) -> None:
        """仅装同步驱动 (无 [async] extra) 时模块必须可 import:
        顶层 import 不得引用 AsyncClient/aiohttp。"""
        source = inspect.getsource(db_clickhouse)
        tree = ast.parse(source)
        imported_names: list[str] = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported_names += [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                imported_names.append(node.module or "")
        joined = " ".join(imported_names)
        assert "AsyncClient" not in joined
        assert "aiohttp" not in joined
