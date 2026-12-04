"""Instância compartilhada de Jinja2Templates com globals do app.

Todos os routers importam `templates` daqui para que `root_path`
fique disponível automaticamente em qualquer template renderizada
(via variável de ambiente ROOT_PATH ou header X-Forwarded-Prefix).
"""
from fastapi.templating import Jinja2Templates
from config import settings, get_effective_root_path


class _AppTemplates(Jinja2Templates):
    def TemplateResponse(self, *args, **kwargs):
        ctx = kwargs.get("context")
        if ctx is None and len(args) >= 2 and isinstance(args[1], dict):
            ctx = args[1]
        if isinstance(ctx, dict) and "root_path" not in ctx:
            ctx["root_path"] = get_effective_root_path(ctx.get("request"))
        return super().TemplateResponse(*args, **kwargs)


templates = _AppTemplates(directory="templates")
templates.env.globals["root_path"] = settings.ROOT_PATH
