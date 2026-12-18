# Redis Stream

`django_vises.db.redis_stream` 提供基于 Redis Stream 的通用异步封装。命令映射、字段默认值、校验规则与异常语义见 [django_vises/db/redis_stream.py](../django_vises/db/redis_stream.py) 中的中文 docstring。

## 运行前提

使用方项目需自行声明 `redis[hiredis]~=8.2` 并连接 Redis >= 8.2。

## 快速开始

```python
import asyncio

from django_vises.db.redis_stream import RedisStreamConsumer, RedisStreamProducer

STREAM_NAME = "example:events"
REDIS_URI = "redis://localhost:6379/0"


async def main() -> None:
    async with RedisStreamProducer(STREAM_NAME, redis_uri=REDIS_URI) as producer:
        entry_id = await producer.add({b"kind": b"demo", b"value": b"1"})
        print(entry_id)

    async with RedisStreamConsumer(
        STREAM_NAME,
        group_name="example-group",
        consumer_name="example-consumer",
        redis_uri=REDIS_URI,
    ) as consumer:
        await consumer.ensure_group()
        for entry in await consumer.read_new():
            await consumer.ackdel([entry.entry_id])
        summary = await consumer.pending_summary()
        print(summary.pending_count)


asyncio.run(main())
```

## 角色与接口

- [`RedisStream`](../django_vises/db/redis_stream.py)：流级基础角色，提供 `xlen`、`read_range`、`read_after`、`delete`、`trim`、`aclose` 与 `async with`。
- [`RedisStreamProducer`](../django_vises/db/redis_stream.py)：生产角色，提供 `add`、`add_batch` 与 `wait_capacity`。
- [`RedisStreamConsumer`](../django_vises/db/redis_stream.py)：消费角色，提供消费组管理、`read_new`、`iter_pending`、`claim_orphans`、`ack`、`ackdel`、`pending_summary`、`pending_entries` 与 `group_info`。
- 数据载体：[`StreamEntry`](../django_vises/db/redis_stream.py)、[`PendingEntry`](../django_vises/db/redis_stream.py)、[`PendingSummary`](../django_vises/db/redis_stream.py) 与 [`GroupInfo`](../django_vises/db/redis_stream.py)。

## 源码索引

- [django_vises/db/redis_stream.py](../django_vises/db/redis_stream.py)
