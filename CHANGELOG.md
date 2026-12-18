# 更新日志

## Next

## 1.14.0 - 20261218

- feat: 新增异步 Redis Stream 封装 django_vises.db.redis_stream
  - 支持读写、范围查询、尾读、删除、裁剪与 async with 生命周期
  - 支持消费组管理、PEL 迭代与观测、孤儿认领及确认
  - 提供 wait_capacity 背压原语与原始 bytes 字段读写
  - XACKDEL 需要 Redis >= 8.2 与 redis-py 8.2
- docs: 重写中文文档体系并补充文档校验
  - 新增 docs/、AGENTS.md 与中文源码注释，重写 README、CHANGELOG 与示例 README
  - 新增 tests/test_docs.py 校验 UTF-8、相对链接、Python 代码块与 Markdown 格式

## 1.13.0 - 20261217

- 破坏性变更:
  - feat!: 重写 Redis set 封装
    - 移除 MutableSet 继承、迭代及构造时的 clear/iterable 副作用
    - 提供显式 add/discard/pop/clear/members 并返回 bool 值
    - pop() 改用 SPOP 替代 SMEMBERS
    - RedisSetInt 拒绝 bool，RedisSetUUID 改用标准带连字符字符串编码
    - __repr__ 仅包含类名与 key，不读取 Redis
- docs: 在 README 增加 Redis set 使用章节

## 1.12.0 - 20261209

- 破坏性变更:
  - feat!: 移除 timeout_ms 并拆分超时字段
    - 使用 connect_timeout_s / send_receive_timeout_s
    - 默认 send/receive 超时从 10s 调整为 300s
  - feat!: 将封装类重命名为 Client 名称
    - ClickHouseConnect -> ClickHouseClient
    - AsyncClickHouseConnect -> AsyncClickHouseClient
  - feat!: 将异步 connect() 重命名为 open()
- feat: 支持 driver_options 与 ClickHouseQueryResult.as_dicts()
- fix: 将嵌套容器中的 datetime 归一化为 UTC
- fix: 为 query() 标注 ClickHouseQueryResult 返回类型
- fix: 校验 timeout 字段与 insert_batch_size
  - 两者必须为正整数
- fix: 要求 url 或 dsn 非空
- fix: 在选择模式前去除 url/dsn 首尾空白
  - ClickHouseConfig 保存去除空白后的 url/dsn 值

## 1.11.0 - 20261207

- feat: 新增 ClickHouse 客户端封装 django_vises.db.clickhouse
  - 同步 ClickHouseConnect 与异步 AsyncClickHouseConnect
  - 异步封装 clickhouse-connect[async] 的 AsyncClient
  - 绑定到创建时的事件循环
  - query/command/insert 原语：服务端参数绑定
  - 为 naive datetime 补充 UTC
  - 按 insert_batch_size 分批插入并返回写入行数
  - ClickHouseQueryResult 携带 column_types
  - ClickHouseConfig 支持 dsn 透传与按字段配置
  - insert_batch_size 在构造时校验
  - 幂等 open()/close() 生命周期并提供 with 语法糖
  - 异步 connect/close 通过 asyncio.Lock 串行化
  - batch_failure_hook 通知首次失败与恢复
  - 同步/异步独立状态，钩子异常隔离；驱动异常原样传播
  - clickhouse-connect~=1.14.0 由使用方声明
  - 异步使用 [async] extra；封装运行时无需导入 AsyncClient
- docs: 在 README 增加 ClickHouse 使用章节

## 1.10.1 - 20261202

- fix: 支持 sentry 集成中的 sentry-sdk 3.x
  - sentry-sdk 3.x 中不再有 configure_scope
  - 标签改为写入事件本身
  - mac 地址用户 ID 改用 sentry_sdk.set_user()

## 1.10.0 - 20261024

- feat: parser_database_uri 将连接维护参数提升为 DATABASES 顶层键
  - 连接维护参数：conn_max_age / conn_health_checks
  - disable_server_side_cursors / autocommit
  - 以上参数从 query string 提升至 DATABASES 顶层键

## 1.9.0 - 20261020

- feat: 增加类型标注与 strict mypy 检查
- feat: 发布 py.typed 标记（PEP 561）供下游类型检查

## 1.8.0 - 20260707

- chore: 将 dataclass-wizard 更新到 v1.0.x

## 1.7.0 - 20260124

- feat: 新增枚举 vises: enum

## 1.6.0 - 20260113

- feat: 数据库 URI 解析支持带 options 的 sqlite

## 1.5.1 - 20261216

- chore: 维护性更新

## 1.5.0 - 20251203

- refactor: 从抽象模型中移除 funcs manager

## 1.4.0 - 20251201

- refactor: 将默认 cache backend 改为 DummyCache
- feat: 增加数据库 URI options 解析

## 1.3.2 - 20251125

- feat: 增强数据库 URI 解析并补充测试
- refactor: 将模型 manager 中的 objects 重命名为 funcs
- refactor: 为 group 与 key 字段使用复合主键

## 1.2.1 - 20251123

- refactor: 将 redis dataset 迁移到 MutableSet 实现
- feat: 重整环境变量并增加 cache 设置
- fix: vises influxdb2

## 1.0.3 - 20251115

- 首次公开发布
