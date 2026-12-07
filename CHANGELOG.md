# Changelog

## Next

## 1.11.0 - 20261207

- feat: 新增 ClickHouse 客户端封装 django_vises.db.clickhouse
  - 同步 ClickHouseConnect 与异步 AsyncClickHouseConnect 双形态（async 面向 clickhouse-connect[async] 的 AsyncClient，绑定事件循环限同一循环内长驻复用）
  - query/command/insert 三原语：服务端参数绑定、结果 naive datetime 统一补 UTC、insert 按 insert_batch_size 切批并返回成功提交行数
  - ClickHouseQueryResult 携带 column_types；ClickHouseConfig 支持 dsn 直通与分字段两种形态，insert_batch_size 构造期校验
  - 显式生命周期 open()/close()（幂等）与 with 语法糖并存；异步建连/关闭经 asyncio.Lock 串行化
  - batch_failure_hook 批失败/恢复状态沿通知（sync/async 分池，钩子异常隔离）；驱动异常原样上抛
  - 驱动 clickhouse-connect~=1.14.0 由使用方自声明（[async] extra 供异步形态；封装对 AsyncClient 延迟导入，仅装同步驱动不影响 import）
- docs: README 新增 ClickHouse 使用小节


## 1.10.1 - 20261202

- fix: support sentry-sdk 3.x in the sentry integration
  - configure_scope no longer exists in sentry-sdk 3.x; the tag now lands on the event itself and the mac-address user id uses sentry_sdk.set_user()

## 1.10.0 - 20261024

- feat: parser_database_uri promote connection maintenance params (conn_max_age / conn_health_checks / disable_server_side_cursors / autocommit) from query string to top-level DATABASES keys

## 1.9.0 - 20261020

- feat: add type hints and strict mypy checking
- feat: ship py.typed marker (PEP 561) for downstream type checking

## 1.8.0 - 20260707

- depend: update dataclass-wizard to v1.0.x

## 1.7.0 - 20260124

- feat: new vises: enum

## 1.6.0 - 20260113

- feat: database URI parser support sqlite with options

## 1.5.1 - 20261216

- chore: maintenance update

## 1.5.0 - 20251203

- refactor: remove funcs manager from abstract models

## 1.4.0 - 20251201

- refactor: change default cache backend to DummyCache
- feat: add database URI options parser

## 1.3.2 - 20251125

- feat: enhance database URI parsing and add tests
- refactor: rename objects to funcs in model managers
- refactor: use composite primary key for group and key fields

## 1.2.1 - 20251123

- refactor: migrate redis dataset to MutableSet implementation
- feat: reorganize env vars and add cache settings
- fix: vises influxdb2

## 1.0.3 - 20251115

- first public release
