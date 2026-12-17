# django-vises

![GitHub License](https://img.shields.io/github/license/rexzhang/django-vises)
[![PyPI - Version](https://img.shields.io/pypi/v/django-vises)](https://pypi.org/project/django-vises/)
![Python Version from PEP 621 TOML](https://img.shields.io/python/required-version-toml?tomlFilePath=https://raw.githubusercontent.com/rexzhang/django-vises/main/pyproject.toml)
[![PyPI - Django Version](https://img.shields.io/pypi/djversions/django-vises)](https://pypi.org/project/django-vises/)
[![PyPI - Downloads](https://img.shields.io/pypi/dm/django-vises)](https://pypi.org/project/django-vises/)

## Requirements

- Python 3.13+
- Django 5.2+

## Usage

### ClickHouse (django_vises.db.clickhouse)

安装驱动（同步或按需带 async extra）：

```sh
pip install clickhouse-connect~=1.14.0
# 需要 AsyncClickHouseClient 时:
pip install 'clickhouse-connect[async]~=1.14.0'
```

同步用例：

```python
from django_vises.db.clickhouse import ClickHouseConfig, ClickHouseClient

config = ClickHouseConfig(
    url="http://localhost:8123",
    user="default",
    password="",
    database="emo",
    connect_timeout_s=10,
    send_receive_timeout_s=300,
    driver_options={"tz_mode": "aware"},
)
with ClickHouseClient(config) as conn:
    result = conn.query("SELECT name FROM system.tables WHERE database = {db:String}", {"db": "emo"})
    rows = result.as_dicts()
    conn.command("CREATE DATABASE IF NOT EXISTS emo")
    conn.insert("t", ["a", "b"], [(1, 2)])
```

`connect_timeout_s` 默认 10 秒，`send_receive_timeout_s` 默认 300 秒。`url` 与 `dsn` 至少一个非空；超时与 `insert_batch_size` 必须为正整数。`driver_options` 作为驱动工厂 kwargs 缺省值，DSN 查询参数会覆盖同名 kwargs 项。1.12.0 含类名与 async `open()` 破坏性变更，1.13.0 含 Redis set 封装破坏性重设计，下游必须绑定 `django_vises~=1.13.0`。

异步用例（AsyncClient 绑定事件循环，长驻复用限同一循环）：

```python
from django_vises.db.clickhouse import AsyncClickHouseClient, ClickHouseConfig

config = ClickHouseConfig(
    url="", dsn="clickhouse://user:pass@host:8123/db"
)
async with AsyncClickHouseClient(config) as conn:
    result = await conn.query("SELECT 1")
    await conn.insert("t", ["a", "b"], [(1, 2)])
```

### Redis 集合 (django_vises.db.redis_set)

安装 redis 客户端（extra 依赖为 `redis[hiredis]>=5.0.0`）：

```sh
pip install 'redis[hiredis]>=5.0.0'
```

提供 `RedisSetStr`、`RedisSetInt`、`RedisSetUUID` 三个集合封装，分别只接受 `str`、`int`（排除 `bool`）、`UUID`：

```python
from django_vises.db.redis_set import RedisSetInt

queue = RedisSetInt("pending:ids", redis_uri="redis://localhost:6379/0")
queue.add(1)       # True；已存在返回 False
1 in queue         # True
len(queue)         # 1
queue.members()    # {1}，显式 SMEMBERS 快照
queue.pop()        # 1，基于 SPOP 随机弹出并移除；空集合抛 KeyError
queue.discard(1)   # True；不存在返回 False
queue.clear()      # True；键不存在返回 False
```

`key` 为 Redis 键名且不能为空，构造不会写入或删除键。`pop()` 使用 `SPOP`，空集合抛 `KeyError`；`members()` 是唯一全量读取接口，`repr()` 不访问 Redis。封装不继承 `MutableSet`，不支持迭代与集合运算。`redis_uri` 默认 `DEFAULT_REDIS_URI`（`redis://localhost:6379/0`）。

## Changelog

See [CHANGELOG.md](CHANGELOG.md).
