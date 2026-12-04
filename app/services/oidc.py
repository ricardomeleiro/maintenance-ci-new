"""OIDC client integration com Authentik.

Fluxo:
  1. Usuário acessa /oidc/login → redireciona para authorize URL do Authentik
  2. Authentik autentica → redireciona para /oidc/callback com code
  3. Backend troca code por tokens, obtém userinfo (email, groups)
  4. Faz lookup de user por email + sync role via grupos Authentik
  5. Emite JWT + cookie e redireciona ao dashboard
"""
from authlib.integrations.starlette_client import OAuth
from config import settings

oauth = OAuth()

if settings.OIDC_CLIENT_ID and settings.OIDC_ISSUER:
    oauth.register(
        name="authentik",
        client_id=settings.OIDC_CLIENT_ID,
        client_secret=settings.OIDC_CLIENT_SECRET,
        server_metadata_url=f"{settings.OIDC_ISSUER.rstrip('/')}/.well-known/openid-configuration",
        client_kwargs={"scope": "openid email profile"},
    )
