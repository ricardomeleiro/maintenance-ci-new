from typing import Optional
from pydantic import field_validator
from pydantic_settings import BaseSettings


def _coerce_int(default: int):
    """Returns a validator that converts empty-string env vars to the field default."""
    def _validate(v):
        if v == "" or v is None:
            return default
        return v
    return _validate


class Settings(BaseSettings):
    POSTGRES_DB: str = "manutencao"
    POSTGRES_USER: str = "manutencao_user"
    POSTGRES_PASSWORD: str = ""
    DATABASE_URL: str = ""

    SECRET_KEY: str = "change_me"
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 480

    SMTP_HOST: str = ""
    SMTP_PORT: int = 587
    SMTP_USER: str = ""
    SMTP_PASSWORD: str = ""
    EMAIL_FROM: str = ""
    EMAIL_FROM_NAME: str = "Predial360"

    TEAMS_WEBHOOK_URL: Optional[str] = None

    APP_NAME: str = "Sistema de Manutenção Predial"
    BASE_URL: str = "http://localhost"
    # Prefixo usado quando o app roda sob subpath (ex: /predial360).
    # Deve começar com "/" e NÃO ter barra no final. Vazio = raiz do host.
    ROOT_PATH: str = ""

    ADMIN_EMAIL: str = "admin@example.com"
    ADMIN_PASSWORD: str = "Admin@123456"
    ADMIN_NAME: str = "Administrador"

    # ── OIDC (Authentik) ───────────────────────────────────────────────────────
    OIDC_ISSUER: str = ""
    OIDC_CLIENT_ID: str = ""
    OIDC_CLIENT_SECRET: str = ""
    OIDC_REDIRECT_URL: str = ""  # ex: https://hub.c-innovation.com.br/predial360/oidc/callback

    # ── Hub Chouest SSO (Token de Aplicação) & Auditoria Authentik ─────────────
    HUB_CHOUEST_VALIDATE_URL: str = "https://uspavhggirccsknkrufx.supabase.co/functions/v1/validate-application-token"
    HUB_CHOUEST_APP_ID: str = "b276ef20-e1e1-487f-809d-86bbe4a00831"
    AUTHENTIK_EVENTS_API: str = "https://hub.c-innovation.com.br/api/v3/events/events/"
    AUTHENTIK_API_TOKEN: str = ""

    @field_validator("SMTP_PORT", mode="before")
    @classmethod
    def coerce_smtp_port(cls, v):
        return _coerce_int(587)(v)

    @field_validator("ACCESS_TOKEN_EXPIRE_MINUTES", mode="before")
    @classmethod
    def coerce_token_expiry(cls, v):
        return _coerce_int(480)(v)

    @field_validator("TEAMS_WEBHOOK_URL", mode="before")
    @classmethod
    def empty_webhook_to_none(cls, v):
        return None if v == "" else v

    @field_validator("ROOT_PATH", mode="before")
    @classmethod
    def normalize_root_path(cls, v):
        if not v:
            return ""
        val = str(v).strip().rstrip("/")
        if val and not val.startswith("/"):
            val = "/" + val
        return val

    class Config:
        env_file = ".env"


settings = Settings()


def get_effective_root_path(request=None) -> str:
    """Retorna ROOT_PATH configurado ou X-Forwarded-Prefix enviado pelo proxy."""
    if settings.ROOT_PATH:
        return settings.ROOT_PATH
    if request is not None:
        hdr = (request.headers.get("x-forwarded-prefix") or "").strip().rstrip("/")
        if hdr:
            return hdr if hdr.startswith("/") else f"/{hdr}"
    return ""


def get_public_base_url(request=None) -> str:
    """Monta a URL pública completa da aplicação (incluindo subpath se houver)."""
    prefix = get_effective_root_path(request)
    if settings.BASE_URL and settings.BASE_URL not in ("http://localhost", "http://192.168.0.100"):
        base = settings.BASE_URL.rstrip("/")
    elif request is not None:
        proto = request.headers.get("x-forwarded-proto") or request.url.scheme
        host = request.headers.get("host") or request.url.netloc
        base = f"{proto}://{host}".rstrip("/")
    else:
        base = settings.BASE_URL.rstrip("/")
    if prefix and not base.endswith(prefix):
        base = f"{base}{prefix}"
    return base
