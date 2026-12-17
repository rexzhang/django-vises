# Changelog

## Next

## 1.13.0 - 20261217

- Breaking changes:
  - feat!: rework Redis set wrapper
    - drop MutableSet inheritance, iteration, and constructor clear/iterable side effects
    - add explicit add/discard/pop/clear/members with bool return values
    - use SPOP in pop() instead of SMEMBERS
    - reject bool in RedisSetInt and encode RedisSetUUID as the standard hyphenated string
    - make __repr__ include only the class name and key without reading Redis
- docs: add a Redis set usage section to README

## 1.12.0 - 20261209

- Breaking changes:
  - feat!: remove timeout_ms and split timeout fields
    - use connect_timeout_s / send_receive_timeout_s
    - the default send/receive timeout changes from 10s to 300s
  - feat!: rename wrapper classes to Client names
    - ClickHouseConnect -> ClickHouseClient; AsyncClickHouseConnect -> AsyncClickHouseClient
  - feat!: rename async connect() to open()
- feat: support driver_options and ClickHouseQueryResult.as_dicts()
- fix: normalize nested container datetimes to UTC
- fix: annotate query() with ClickHouseQueryResult
- fix: validate timeout fields and insert_batch_size
  - both must be positive integers
- fix: require a non-empty url or dsn
- fix: strip url/dsn whitespace before mode selection
  - ClickHouseConfig stores the stripped url/dsn values

## 1.11.0 - 20261207

- feat: add the ClickHouse client wrapper django_vises.db.clickhouse
  - sync ClickHouseConnect and async AsyncClickHouseConnect (async wraps clickhouse-connect[async] AsyncClient and is bound to the creating event loop)
  - query/command/insert primitives: server-side parameter binding, UTC attachment for naive datetimes, insert batching by insert_batch_size with written row count
  - ClickHouseQueryResult carries column_types; ClickHouseConfig supports dsn passthrough and field-based configuration; insert_batch_size is validated at construction
  - idempotent open()/close() lifecycle with with sugar; async connect/close serialized by asyncio.Lock
  - batch_failure_hook notifies first failure and recovery (separate sync/async pools, hook exceptions isolated); driver exceptions propagate
  - clickhouse-connect~=1.14.0 is declared by the consumer ([async] extra for async; the wrapper does not import AsyncClient at runtime)
- docs: add a ClickHouse usage section to README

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
