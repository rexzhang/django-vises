from dataclasses import field
from uuid import uuid4

from dataclass_wizard import EnvWizard

from django_vises.deploy.deploy_stage import DeployStage


class EnvVarAbc(EnvWizard):
    """在 dj_project/ev.py 中被集成并实例化为 EV
    在 django 项目中以 from dj_project.ev import EV 的方式使用

    子类可通过 EnvWizard.Meta.env_file 指定要加载的 .env 文件，
    例如 env_file = Path(".env")，用法示例见文件末尾注释。
    字段按部署环境、安全、数据库、Cache 等分组，默认值与说明见各字段注释。
    """

    # 部署环境
    DEPLOY_STAGE: str = DeployStage.PRD
    TZ: str = "UTC"

    # Django --- 默认值优先考虑使用 Django 默认值
    # --- 安全相关
    ALLOWED_HOSTS: list[str] = field(default_factory=list)  # dev 环境可以使用 [“*”]
    DEBUG: bool = False
    SECRET_KEY: str = f"django-secure-key-{uuid4().hex}"

    CSRF_TRUSTED_ORIGINS: list[str] = field(
        default_factory=list
    )  # 一般情况可以用 SECURE_PROXY_SSL_HEADER 解决

    # --- 数据库
    # examples:
    #   postgresql://username:password@loaclhost:5432/dbname?pool=true
    #   postgresql://username:password@loaclhost:5432/dbname?pool.min_size=1&pool.max_size=10
    #   postgresql://username:password@loaclhost:5432/dbname?conn_max_age=60&conn_health_checks=true
    #   sqlite://db.sqlite3?init_command=PRAGMA journal_mode=WAL;PRAGMA synchronous=NORMAL;
    DATABASE_URI: str = (
        "sqlite://db.sqlite3?init_command=PRAGMA journal_mode=WAL;PRAGMA synchronous=NORMAL;"
    )

    # --- Cache
    # - https://docs.djangoproject.com/zh-hans/5.2/topics/cache
    CACHES_DEFAULT_BACKEND: str = "django.core.cache.backends.dummy.DummyCache"
    CACHES_DEFAULT_LOCATION: str = ""

    CACHES_SESSION_BACKEND: str = "django.core.cache.backends.dummy.DummyCache"
    CACHES_SESSION_LOCATION: str = ""

    CACHES_CELERY_BACKEND: str = "django.core.cache.backends.dummy.DummyCache"
    CACHES_CELERY_LOCATION: str = ""

    # 异常捕获
    SENTRY_DSN: str = ""

    # logfire
    LOGFIRE_TOKEN: str = ""


# Example:
"""
# in `project.settings.py`

class EnvVar(EnvVarAbc):
    class _(EnvWizard.Meta):
        env_file = True
        # env_file = Path("example.env")

    pass


EV = EnvVar()
"""
