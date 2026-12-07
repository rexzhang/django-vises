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
# 需要 AsyncClickHouseConnect 时:
pip install 'clickhouse-connect[async]~=1.14.0'
```

同步用例：

```python
from django_vises.db.clickhouse import ClickHouseConfig, ClickHouseConnect

config = ClickHouseConfig(
    url="http://localhost:8123",
    user="default",
    password="",
    database="emo",
)
with ClickHouseConnect(config) as conn:
    result = conn.query("SELECT name FROM system.tables WHERE database = {db:String}", {"db": "emo"})
    conn.command("CREATE DATABASE IF NOT EXISTS emo")
    conn.insert("t", ["a", "b"], [(1, 2)])
```

异步用例（AsyncClient 绑定事件循环，长驻复用限同一循环）：

```python
from django_vises.db.clickhouse import AsyncClickHouseConnect, ClickHouseConfig

config = ClickHouseConfig(dsn="clickhouse://user:pass@host:8123/db")
async with AsyncClickHouseConnect(config) as conn:
    result = await conn.query("SELECT 1")
    await conn.insert("t", ["a", "b"], [(1, 2)])
```

## Changelog

See [CHANGELOG.md](CHANGELOG.md).
