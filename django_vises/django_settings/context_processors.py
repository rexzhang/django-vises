from django.conf import settings
from django.http import HttpRequest

from django_vises.django_settings.env_var import EnvVarAbc


def env_vars(request: HttpRequest) -> dict[str, EnvVarAbc]:
    """向模板上下文注入项目设置对象 EV。

    使用前需在 Django settings 中提供 EV；在 TEMPLATES 的
    context_processors 中注册本函数后，模板可通过 EV 访问配置。
    """
    return {"EV": settings.EV}
