"""django_vises.db.clickhouse 的行为测试 (mock 驱动工厂, 不真实建连)。"""

import os
import subprocess
import sys
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NamedTuple
from unittest import mock

import clickhouse_connect
import pytest

from django_vises.db import clickhouse as db_clickhouse
from django_vises.db.clickhouse import (
    AsyncClickHouseClient,
    ClickHouseClient,
    ClickHouseConfig,
    ClickHouseQueryResult,
)

HTTP_PORT = 8123
HTTPS_PORT = 8443
NATIVE_PORT = 9000
URL = f"http://localhost:{HTTP_PORT}"
DSN = "clickhouse://user:pass@example.com:8123/wy_bmp"
TABLE = "t"
COLUMNS = ["a", "b"]
ROW = (1, 2)
CONFIG = ClickHouseConfig(url=URL, insert_batch_size=2)
NAIVE_TS = datetime(2026, 12, 7, 12, 0, 0)
AWARE_TS = NAIVE_TS.replace(tzinfo=UTC)
COLUMN_TYPE = "DateTime64(3, 'UTC')"
DEFAULT_CONNECT_TIMEOUT_S = 10
DEFAULT_SEND_RECEIVE_TIMEOUT_S = 300
NON_DEFAULT_CONNECT_TIMEOUT_S = 7
NON_DEFAULT_SEND_RECEIVE_TIMEOUT_S = 42
QUERY_VALUE = 5


@pytest.fixture(autouse=True)
def _reset_write_state() -> Iterator[None]:
    db_clickhouse._sync_write_state.failed = False
    db_clickhouse._async_write_state.failed = False
    db_clickhouse.batch_failure_hook = None
    yield
    db_clickhouse._sync_write_state.failed = False
    db_clickhouse._async_write_state.failed = False
    db_clickhouse.batch_failure_hook = None


def make_query_result(
    rows: list[tuple[Any, ...]] | None = None,
    column_names: list[str] | None = None,
) -> Any:
    col_type = mock.Mock()
    col_type.name = COLUMN_TYPE
    result = mock.Mock()
    result.result_rows = rows if rows is not None else [(NAIVE_TS, QUERY_VALUE)]
    result.column_names = column_names or ["ts", "v"]
    result.column_types = [col_type, col_type]
    return result


class TestConfig:
    def test_insert_batch_size_must_be_positive_integer(self) -> None:
        for value in (0, -1, 1.5, True):
            with pytest.raises(ValueError, match="正整数"):
                ClickHouseConfig(url=URL, insert_batch_size=value)

    def test_default_timeouts_match_driver(self) -> None:
        config = ClickHouseConfig(url=URL)
        assert config.connect_timeout_s == DEFAULT_CONNECT_TIMEOUT_S
        assert config.send_receive_timeout_s == DEFAULT_SEND_RECEIVE_TIMEOUT_S

    def test_timeouts_must_be_positive_integers(self) -> None:
        for value in (0, -1, 1.5, True, "10"):
            with pytest.raises(ValueError, match="正整数"):
                ClickHouseConfig(url=URL, connect_timeout_s=value)
            with pytest.raises(ValueError, match="正整数"):
                ClickHouseConfig(url=URL, send_receive_timeout_s=value)

    def test_url_or_dsn_must_be_present(self) -> None:
        for url in ("", " "):
            with pytest.raises(ValueError, match="至少需要一个非空"):
                ClickHouseConfig(url=url)

    def test_driver_options_must_be_mapping(self) -> None:
        with pytest.raises(ValueError, match="Mapping"):
            ClickHouseConfig(url=URL, driver_options=None)

    def test_driver_options_keys_must_be_strings(self) -> None:
        with pytest.raises(ValueError, match="字符串"):
            ClickHouseConfig(url=URL, driver_options={1: "x"})

    def test_driver_options_reject_reserved_keys(self) -> None:
        reserved_keys = (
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
        )
        assert set(reserved_keys) == set(db_clickhouse._RESERVED_DRIVER_OPTION_KEYS)
        for key in reserved_keys:
            with pytest.raises(ValueError, match="保留键"):
                ClickHouseConfig(url=URL, driver_options={key: "x"})

    def test_driver_options_are_copied(self) -> None:
        options = {"tz_mode": "aware"}
        config = ClickHouseConfig(url=URL, driver_options=options)
        options["compress"] = "lz4"
        assert config.driver_options == {"tz_mode": "aware"}


class TestParseEndpoint:
    def test_http_with_explicit_port(self) -> None:
        assert db_clickhouse._parse_endpoint(
            f"http://ch.example.com:{NATIVE_PORT}"
        ) == db_clickhouse._Endpoint("http", "ch.example.com", NATIVE_PORT)

    def test_https_default_port(self) -> None:
        assert db_clickhouse._parse_endpoint("https://ch.example.com") == (
            db_clickhouse._Endpoint("https", "ch.example.com", HTTPS_PORT)
        )

    def test_http_default_port(self) -> None:
        assert db_clickhouse._parse_endpoint("") == db_clickhouse._Endpoint(
            "http", "localhost", HTTP_PORT
        )


class TestNormalizeUtc:
    def test_naive_datetime_gets_utc(self) -> None:
        attached = db_clickhouse._normalize_utc(NAIVE_TS)
        assert attached.tzinfo is UTC

    def test_aware_datetime_passthrough(self) -> None:
        assert db_clickhouse._normalize_utc(AWARE_TS) is AWARE_TS

    def test_non_datetime_passthrough(self) -> None:
        assert db_clickhouse._normalize_utc(7) == 7
        assert db_clickhouse._normalize_utc("x") == "x"

    def test_nested_containers_recursively_normalized(self) -> None:
        normalized = db_clickhouse._normalize_utc(
            {"ts": NAIVE_TS, "items": [NAIVE_TS, (NAIVE_TS,)]}
        )
        assert normalized["ts"].tzinfo is UTC
        assert normalized["items"][0].tzinfo is UTC
        assert normalized["items"][1][0].tzinfo is UTC
        assert list(normalized) == ["ts", "items"]

    def test_namedtuple_passthrough(self) -> None:
        class Point(NamedTuple):
            ts: datetime
            v: int

        point = Point(NAIVE_TS, 1)
        assert db_clickhouse._normalize_utc(point) is point


class TestQueryResult:
    def test_as_dicts_aligns_columns(self) -> None:
        result = ClickHouseQueryResult(column_names=("a", "b"), rows=[(1, 2), (3, 4)])
        assert result.as_dicts() == [{"a": 1, "b": 2}, {"a": 3, "b": 4}]


class TestSyncClient:
    def test_open_passes_fields_and_idempotent(self) -> None:
        conn = ClickHouseClient(CONFIG)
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
        assert kwargs["password"] == CONFIG.password
        assert kwargs["database"] == CONFIG.database
        assert kwargs["connect_timeout"] == CONFIG.connect_timeout_s
        assert kwargs["send_receive_timeout"] == CONFIG.send_receive_timeout_s

    def test_open_ignores_whitespace_dsn_when_url_is_valid(self) -> None:
        conn = ClickHouseClient(ClickHouseConfig(url=URL, dsn=" "))
        with mock.patch.object(
            clickhouse_connect, "get_client", return_value=mock.Mock()
        ) as factory:
            conn.open()
        kwargs = factory.call_args.kwargs
        assert kwargs["host"] == "localhost"
        assert "dsn" not in kwargs

    def test_open_with_whitespace_url_uses_dsn(self) -> None:
        conn = ClickHouseClient(ClickHouseConfig(url=" ", dsn=DSN))
        with mock.patch.object(
            clickhouse_connect, "get_client", return_value=mock.Mock()
        ) as factory:
            conn.open()
        assert factory.call_args.kwargs["dsn"] == DSN

    def test_open_passes_non_default_timeouts(self) -> None:
        config = ClickHouseConfig(
            url=URL,
            connect_timeout_s=NON_DEFAULT_CONNECT_TIMEOUT_S,
            send_receive_timeout_s=NON_DEFAULT_SEND_RECEIVE_TIMEOUT_S,
        )
        conn = ClickHouseClient(config)
        with mock.patch.object(
            clickhouse_connect, "get_client", return_value=mock.Mock()
        ) as factory:
            conn.open()
        kwargs = factory.call_args.kwargs
        assert kwargs["connect_timeout"] == NON_DEFAULT_CONNECT_TIMEOUT_S
        assert kwargs["send_receive_timeout"] == NON_DEFAULT_SEND_RECEIVE_TIMEOUT_S

    def test_open_passes_driver_options(self) -> None:
        conn = ClickHouseClient(
            ClickHouseConfig(url=URL, driver_options={"tz_mode": "aware"})
        )
        with mock.patch.object(
            clickhouse_connect, "get_client", return_value=mock.Mock()
        ) as factory:
            conn.open()
        assert factory.call_args.kwargs["tz_mode"] == "aware"

    def test_open_with_dsn_and_driver_options(self) -> None:
        conn = ClickHouseClient(
            ClickHouseConfig(url="", dsn=DSN, driver_options={"tz_mode": "aware"})
        )
        with mock.patch.object(
            clickhouse_connect, "get_client", return_value=mock.Mock()
        ) as factory:
            conn.open()
        kwargs = factory.call_args.kwargs
        assert kwargs["dsn"] == DSN
        assert kwargs["database"] == ""
        assert kwargs["tz_mode"] == "aware"

    def test_open_with_dsn_passes_dsn_directly(self) -> None:
        conn = ClickHouseClient(ClickHouseConfig(url=URL, dsn=DSN))
        with mock.patch.object(
            clickhouse_connect, "get_client", return_value=mock.Mock()
        ) as factory:
            conn.open()
        kwargs = factory.call_args.kwargs
        assert kwargs["dsn"] == DSN
        assert kwargs["database"] == ""

    def test_query_maps_result_and_column_types(self) -> None:
        conn = ClickHouseClient(CONFIG)
        client = mock.Mock()
        client.query.return_value = make_query_result()
        with mock.patch.object(clickhouse_connect, "get_client", return_value=client):
            conn.open()
        result = conn.query("SELECT ts, v FROM t")
        assert isinstance(result, ClickHouseQueryResult)
        assert result.column_names == ("ts", "v")
        assert result.column_types == (COLUMN_TYPE, COLUMN_TYPE)
        assert result.rows == [(AWARE_TS, QUERY_VALUE)]

    def test_query_normalizes_nested_values(self) -> None:
        conn = ClickHouseClient(CONFIG)
        client = mock.Mock()
        client.query.return_value = make_query_result(
            rows=[([NAIVE_TS, {"ts": NAIVE_TS}],)]
        )
        with mock.patch.object(clickhouse_connect, "get_client", return_value=client):
            conn.open()
        row = conn.query("SELECT payload FROM t").rows[0]
        assert row[0][0].tzinfo is UTC
        assert row[0][1]["ts"].tzinfo is UTC

    def test_command_passes_parameters(self) -> None:
        conn = ClickHouseClient(CONFIG)
        client = mock.Mock()
        client.command.return_value = "ok"
        with mock.patch.object(clickhouse_connect, "get_client", return_value=client):
            conn.open()
        assert conn.command("CREATE DATABASE {db:String}", {"db": "emo"}) == "ok"
        client.command.assert_called_once_with(
            "CREATE DATABASE {db:String}", parameters={"db": "emo"}
        )

    def test_insert_slices_into_batches(self) -> None:
        conn = ClickHouseClient(CONFIG)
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
        conn = ClickHouseClient(CONFIG)
        with pytest.raises(RuntimeError, match="open"):
            conn.insert(TABLE, COLUMNS, [ROW])
        with pytest.raises(RuntimeError, match="open"):
            conn.query("SELECT 1")
        with pytest.raises(RuntimeError, match="open"):
            conn.command("CREATE TABLE t (x UInt8) ENGINE MergeTree ORDER BY tuple()")

    def test_with_body_exception_propagates_and_still_closes(self) -> None:
        conn = ClickHouseClient(CONFIG)
        client = mock.Mock()
        with mock.patch.object(clickhouse_connect, "get_client", return_value=client):
            with pytest.raises(RuntimeError, match="boom"):
                with conn:
                    raise RuntimeError("boom")
        assert conn._client is None
        client.close.assert_called_once()

    def test_close_idempotent(self) -> None:
        conn = ClickHouseClient(CONFIG)
        client = mock.Mock()
        with mock.patch.object(clickhouse_connect, "get_client", return_value=client):
            conn.open()
        conn.close()
        conn.close()
        assert client.close.call_count == 1


class TestFailureHook:
    def test_state_shared_across_instances_with_recovery(self) -> None:
        hooks: list[str] = []
        with mock.patch.object(db_clickhouse, "batch_failure_hook", hooks.append):
            first = ClickHouseClient(CONFIG)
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
                second = ClickHouseClient(CONFIG)
                second.open()
                with pytest.raises(ConnectionError):
                    second.insert(TABLE, COLUMNS, [ROW])
                assert hooks == [
                    "clickhouse sync batch write failed: t"
                ]  # 第二实例失败仍静默 (分池状态跨实例去重)
                third = ClickHouseClient(CONFIG)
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

        conn = ClickHouseClient(CONFIG)
        client = mock.Mock()
        with mock.patch.object(db_clickhouse, "batch_failure_hook", bad_hook):
            with mock.patch.object(
                clickhouse_connect, "get_client", return_value=client
            ):
                conn.open()
                assert conn.insert(TABLE, COLUMNS, [ROW]) == 1


class TestAsyncClient:
    async def test_open_passes_fields_and_serialized(self) -> None:
        conn = AsyncClickHouseClient(CONFIG)
        with mock.patch.object(
            clickhouse_connect,
            "get_async_client",
            new_callable=mock.AsyncMock,
            return_value=mock.Mock(),
        ) as factory:
            await conn.open()
            await conn.open()
        assert factory.call_count == 1
        kwargs = factory.call_args.kwargs
        assert kwargs["host"] == "localhost"
        assert kwargs["port"] == HTTP_PORT
        assert kwargs["interface"] == "http"
        assert kwargs["username"] == CONFIG.user
        assert kwargs["password"] == CONFIG.password
        assert kwargs["database"] == CONFIG.database
        assert kwargs["connect_timeout"] == CONFIG.connect_timeout_s
        assert kwargs["send_receive_timeout"] == CONFIG.send_receive_timeout_s

    async def test_open_passes_non_default_timeouts(self) -> None:
        config = ClickHouseConfig(
            url=URL,
            connect_timeout_s=NON_DEFAULT_CONNECT_TIMEOUT_S,
            send_receive_timeout_s=NON_DEFAULT_SEND_RECEIVE_TIMEOUT_S,
        )
        conn = AsyncClickHouseClient(config)
        with mock.patch.object(
            clickhouse_connect,
            "get_async_client",
            new_callable=mock.AsyncMock,
            return_value=mock.Mock(),
        ) as factory:
            await conn.open()
        kwargs = factory.call_args.kwargs
        assert kwargs["connect_timeout"] == NON_DEFAULT_CONNECT_TIMEOUT_S
        assert kwargs["send_receive_timeout"] == NON_DEFAULT_SEND_RECEIVE_TIMEOUT_S

    async def test_open_with_dsn(self) -> None:
        conn = AsyncClickHouseClient(ClickHouseConfig(url="", dsn=DSN))
        with mock.patch.object(
            clickhouse_connect,
            "get_async_client",
            new_callable=mock.AsyncMock,
            return_value=mock.Mock(),
        ) as factory:
            await conn.open()
        kwargs = factory.call_args.kwargs
        assert kwargs["dsn"] == DSN
        assert kwargs["database"] == ""

    async def test_open_with_dsn_and_driver_options(self) -> None:
        conn = AsyncClickHouseClient(
            ClickHouseConfig(url="", dsn=DSN, driver_options={"tz_mode": "aware"})
        )
        with mock.patch.object(
            clickhouse_connect,
            "get_async_client",
            new_callable=mock.AsyncMock,
            return_value=mock.Mock(),
        ) as factory:
            await conn.open()
        kwargs = factory.call_args.kwargs
        assert kwargs["dsn"] == DSN
        assert kwargs["database"] == ""
        assert kwargs["tz_mode"] == "aware"

    async def test_open_passes_driver_options(self) -> None:
        conn = AsyncClickHouseClient(
            ClickHouseConfig(url=URL, driver_options={"tz_mode": "aware"})
        )
        with mock.patch.object(
            clickhouse_connect,
            "get_async_client",
            new_callable=mock.AsyncMock,
            return_value=mock.Mock(),
        ) as factory:
            await conn.open()
        assert factory.call_args.kwargs["tz_mode"] == "aware"

    async def test_query_and_insert(self) -> None:
        conn = AsyncClickHouseClient(CONFIG)
        aclient = mock.Mock()
        aclient.query = mock.AsyncMock(return_value=make_query_result())
        aclient.insert = mock.AsyncMock()
        with mock.patch.object(
            clickhouse_connect,
            "get_async_client",
            new_callable=mock.AsyncMock,
            return_value=aclient,
        ):
            await conn.open()
            result = await conn.query("SELECT ts, v FROM t")
            assert result.column_types == (COLUMN_TYPE, COLUMN_TYPE)
            assert result.rows == [(AWARE_TS, QUERY_VALUE)]
            assert await conn.insert(TABLE, COLUMNS, [ROW, ROW, ROW]) == 3
        sizes = [len(call.kwargs["data"]) for call in aclient.insert.call_args_list]
        assert sizes == [2, 1]

    async def test_query_normalizes_nested_values(self) -> None:
        conn = AsyncClickHouseClient(CONFIG)
        aclient = mock.Mock()
        aclient.query = mock.AsyncMock(
            return_value=make_query_result(rows=[([NAIVE_TS, {"ts": NAIVE_TS}],)])
        )
        with mock.patch.object(
            clickhouse_connect,
            "get_async_client",
            new_callable=mock.AsyncMock,
            return_value=aclient,
        ):
            await conn.open()
            row = (await conn.query("SELECT payload FROM t")).rows[0]
        assert row[0][0].tzinfo is UTC
        assert row[0][1]["ts"].tzinfo is UTC

    async def test_command_passes_parameters(self) -> None:
        conn = AsyncClickHouseClient(CONFIG)
        aclient = mock.Mock()
        aclient.command = mock.AsyncMock(return_value="ok")
        with mock.patch.object(
            clickhouse_connect,
            "get_async_client",
            new_callable=mock.AsyncMock,
            return_value=aclient,
        ):
            await conn.open()
            assert (
                await conn.command("CREATE DATABASE {db:String}", {"db": "emo"}) == "ok"
            )
        aclient.command.assert_awaited_once_with(
            "CREATE DATABASE {db:String}", parameters={"db": "emo"}
        )

    async def test_close_idempotent(self) -> None:
        conn = AsyncClickHouseClient(CONFIG)
        aclient = mock.Mock()
        aclient.close = mock.AsyncMock()
        with mock.patch.object(
            clickhouse_connect,
            "get_async_client",
            new_callable=mock.AsyncMock,
            return_value=aclient,
        ):
            await conn.open()
        await conn.close()
        await conn.close()
        assert aclient.close.await_count == 1

    async def test_async_with_body_exception_propagates_and_still_closes(self) -> None:
        conn = AsyncClickHouseClient(CONFIG)
        aclient = mock.Mock()
        aclient.close = mock.AsyncMock()
        with mock.patch.object(
            clickhouse_connect,
            "get_async_client",
            new_callable=mock.AsyncMock,
            return_value=aclient,
        ):
            with pytest.raises(RuntimeError, match="boom"):
                async with conn:
                    raise RuntimeError("boom")
        assert conn._aclient is None
        aclient.close.assert_awaited_once()

    async def test_operations_require_connection(self) -> None:
        conn = AsyncClickHouseClient(CONFIG)
        with pytest.raises(RuntimeError, match="open"):
            await conn.insert(TABLE, COLUMNS, [ROW])
        with pytest.raises(RuntimeError, match="open"):
            await conn.query("SELECT 1")
        with pytest.raises(RuntimeError, match="open"):
            await conn.command("CREATE DATABASE {db:String}", {"db": "emo"})

    async def test_async_state_independent_from_sync(self) -> None:
        hooks: list[str] = []
        conn = AsyncClickHouseClient(CONFIG)
        aclient = mock.Mock()
        aclient.insert = mock.AsyncMock(side_effect=ConnectionError("down"))
        with mock.patch.object(db_clickhouse, "batch_failure_hook", hooks.append):
            with mock.patch.object(
                clickhouse_connect,
                "get_async_client",
                new_callable=mock.AsyncMock,
                return_value=aclient,
            ):
                await conn.open()
                with pytest.raises(ConnectionError):
                    await conn.insert(TABLE, COLUMNS, [ROW])
        assert hooks == ["clickhouse async batch write failed: t"]


class TestImportableWithoutAsyncExtra:
    def test_module_importable_without_async_extra(self) -> None:
        repo_root = Path(__file__).resolve().parents[1]
        code = (
            "import sys; "
            "sys.modules['aiohttp'] = None; "
            "sys.modules['clickhouse_connect.driver.asyncclient'] = None; "
            "import django_vises.db.clickhouse"
        )
        env = {**os.environ, "PYTHONPATH": str(repo_root)}
        subprocess.run([sys.executable, "-c", code], check=True, env=env)
