# ClickHouse 客户端

`django_vises.db.clickhouse` 提供同步与异步 ClickHouse 客户端封装。源码与详细语义见 [django_vises/db/clickhouse.py](../django_vises/db/clickhouse.py) 中的中文注释。

## 配置

使用 [`ClickHouseConfig`](../django_vises/db/clickhouse.py) 描述连接信息，字段默认值与校验规则见源码注释。

```python
from django_vises.db.clickhouse import ClickHouseConfig

config = ClickHouseConfig(
    url="http://localhost:8123",
    user="default",
    database="emo",
)
```

## 同步客户端

使用 [`ClickHouseClient`](../django_vises/db/clickhouse.py) 的 `with` 语法建立连接并执行查询、命令或批量写入。

```python
from django_vises.db.clickhouse import ClickHouseClient, ClickHouseConfig

config = ClickHouseConfig(url="http://localhost:8123", database="emo")

with ClickHouseClient(config) as conn:
    result = conn.query(
        "SELECT name FROM system.tables WHERE database = {db:String}",
        {"db": "emo"},
    )
    rows = result.as_dicts()
    conn.command("CREATE DATABASE IF NOT EXISTS emo")
    written = conn.insert("t", ["a", "b"], [(1, 2)])
```

## 异步客户端

使用 [`AsyncClickHouseClient`](../django_vises/db/clickhouse.py) 的 `async with` 语法；异步客户端绑定创建时的事件循环，长时间复用需在同一事件循环中。

```python
import asyncio

from django_vises.db.clickhouse import AsyncClickHouseClient, ClickHouseConfig


async def main() -> None:
    config = ClickHouseConfig(url="http://localhost:8123", database="emo")
    async with AsyncClickHouseClient(config) as conn:
        result = await conn.query("SELECT 1")
        await conn.insert("t", ["a", "b"], [(123, 456)])


asyncio.run(main())
```

[`ClickHouseQueryResult`](../django_vises/db/clickhouse.py)、批写入与 [`batch_failure_hook`](../django_vises/db/clickhouse.py) 等细节见源码注释。
