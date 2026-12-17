# Redis 集合

`django_vises.db.redis_set` 提供基于 Redis 的集合封装，命令映射、编码与异常语义见 [django_vises/db/redis_set.py](../django_vises/db/redis_set.py) 中的中文注释。

## 快速开始

```python
from django_vises.db.redis_set import RedisSetInt

queue = RedisSetInt("pending:ids", redis_uri="redis://localhost:6379/0")
queue.add(1)
assert 1 in queue
assert len(queue) == 1
assert queue.members() == {1}
value = queue.pop()
queue.discard(value)
queue.clear()
```

## 集合类型

- [`RedisSetStr`](../django_vises/db/redis_set.py)：元素类型为 `str`
- [`RedisSetInt`](../django_vises/db/redis_set.py)：元素类型为 `int`，不接受 `bool`
- [`RedisSetUUID`](../django_vises/db/redis_set.py)：元素类型为 `uuid.UUID`

封装不继承 `MutableSet`，不支持迭代与集合运算；请使用显式方法操作集合。
