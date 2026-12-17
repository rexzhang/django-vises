# Django settings 工具

`django_vises.django_settings` 提供环境变量基类、数据库 URI 解析与模板上下文处理器。细节说明见各节链接指向的源码中文注释。

## 环境变量

继承 [`EnvVarAbc`](../django_vises/django_settings/env_var.py) 并在项目 `ev.py` 中实例化 `EV`；通过 `EnvWizard.Meta.env_file` 指定环境变量文件（示例为 `Path(".env")`，字段、默认值等细节见 [env_var.py](../django_vises/django_settings/env_var.py) 注释）。

```python
from pathlib import Path

from dataclass_wizard import EnvWizard

from django_vises.django_settings.env_var import EnvVarAbc


class EnvVar(EnvVarAbc):
    class _(EnvWizard.Meta):
        env_file = Path(".env")


EV = EnvVar()
```

## 数据库 URI 解析

[`parser_database_uri`](../django_vises/django_settings/helpers.py) 将数据库 URI 转换为 Django `DATABASES` 配置；支持的 scheme、路径处理、query 参数与异常规则见 [helpers.py](../django_vises/django_settings/helpers.py) 注释。

```python
from pathlib import Path

from django_vises.django_settings.helpers import parser_database_uri

from .ev import EV

BASE_DIR = Path(__file__).resolve().parent.parent
DATABASES = {
    "default": parser_database_uri(EV.DATABASE_URI, base_dir=BASE_DIR),
}
```

## 模板上下文

将 [`env_vars`](../django_vises/django_settings/context_processors.py) 注册到 `TEMPLATES` 的 `context_processors`，模板即可通过 `EV` 访问项目设置；该处理器读取 Django settings 中的 `EV`，详见 [context_processors.py](../django_vises/django_settings/context_processors.py) 注释。

```python
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django_vises.django_settings.context_processors.env_vars",
            ],
        },
    },
]
```

## 参考

- 完整示例：[examples/example_project](../examples/example_project)
- 文档导航：[docs/index.md](index.md)
- 版本变更：[CHANGELOG.md](../CHANGELOG.md)
