import secrets
from datetime import datetime, timedelta
from typing import Optional
from fastapi import APIRouter, BackgroundTasks, Request, Depends, Form
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy import func
from sqlalchemy.orm import Session
from config import settings, get_public_base_url
from database import get_db
from template_env import templates
from dependencies import get_current_user_optional, add_audit
from models.user import User, Role
from services.auth import authenticate_user, create_access_token, hash_password


# Mapa: grupo Authentik → role interna Predial360.
# Precedência de cima pra baixo (para no primeiro match).
_AUTHENTIK_GROUP_TO_ROLE = [
    ("perfil-ti-admin",     Role.ADMIN),
    ("perfil-diretor",      Role.ADMIN),
    ("perfil-gerente",      Role.APPROVER),
    ("perfil-analista",     Role.APPROVER),
    ("perfil-aprovador-n1", Role.APPROVER),
    ("perfil-aprovador-n2", Role.APPROVER),
    ("perfil-aprovador-n3", Role.APPROVER),
    ("perfil-usuario",      Role.USER),
]


def _role_from_groups(groups_header: str) -> Optional[Role]:
    """Retorna a role de maior privilégio que o usuário tem via grupos Authentik.
    Retorna None se não pertence a nenhum grupo relevante."""
    groups = {g.strip() for g in (groups_header or "").split(",") if g.strip()}
    for group_name, role in _AUTHENTIK_GROUP_TO_ROLE:
        if group_name in groups:
            return role
    return None


def _oidc_enabled() -> bool:
    return bool(settings.OIDC_CLIENT_ID and settings.OIDC_ISSUER)


router = APIRouter()


@router.get("/login", response_class=HTMLResponse)
async def login_page(request: Request, db: Session = Depends(get_db)):
    if get_current_user_optional(request, db):
        return RedirectResponse("/dashboard", status_code=302)
    if _oidc_enabled() and request.query_params.get("local") != "1":
        return RedirectResponse("/oidc/login", status_code=302)
    return templates.TemplateResponse("login.html", {"request": request, "error": None})


# ── OIDC via Authentik ───────────────────────────────────────────────────────
@router.get("/oidc/login")
async def oidc_login(request: Request):
    if not _oidc_enabled():
        return RedirectResponse("/login?local=1", status_code=302)
    from services.oidc import oauth
    redirect_uri = settings.OIDC_REDIRECT_URL or f"{get_public_base_url(request)}/oidc/callback"
    return await oauth.authentik.authorize_redirect(request, redirect_uri)


@router.get("/oidc/callback", name="oidc_callback")
async def oidc_callback(request: Request, db: Session = Depends(get_db)):
    from services.oidc import oauth
    try:
        token = await oauth.authentik.authorize_access_token(request)
    except Exception as e:
        return templates.TemplateResponse(
            "login.html",
            {"request": request, "error": f"Falha OIDC: {e}"},
            status_code=401,
        )

    claims = token.get("userinfo") or {}
    email = (claims.get("email") or "").strip().lower()
    groups_list = claims.get("groups") or []
    if isinstance(groups_list, list):
        groups_header = ",".join(groups_list)
    else:
        groups_header = str(groups_list)

    if not email:
        return templates.TemplateResponse(
            "login.html",
            {"request": request, "error": "OIDC não retornou e-mail."},
            status_code=401,
        )

    user = db.query(User).filter(
        func.lower(User.email) == email, User.is_active == True
    ).first()

    if not user:
        return templates.TemplateResponse(
            "login.html",
            {
                "request": request,
                "error": f"E-mail {email} não está cadastrado no Predial360. Peça a um administrador para criar seu acesso.",
            },
            status_code=403,
        )

    incoming_role = _role_from_groups(groups_header)
    if incoming_role and incoming_role != user.role:
        old = user.role
        user.role = incoming_role
        db.commit()
        add_audit(
            db, user.id, "role_sync_sso",
            details={"from": old.value, "to": incoming_role.value},
            ip=request.client.host if request.client else None,
        )

    jwt_token = create_access_token({"sub": str(user.id), "role": user.role.value})
    response = RedirectResponse("/dashboard", status_code=302)
    response.set_cookie(
        "access_token", jwt_token, httponly=True, samesite="lax", max_age=86400 * 7
    )
    add_audit(db, user.id, "login_sso", ip=request.client.host if request.client else None)
    return response


# ── SSO via Authentik (header X-Authentik-Email) ─────────────────────────────
@router.get("/sso/callback")
def sso_callback(request: Request, db: Session = Depends(get_db)):
    email = (request.headers.get("x-authentik-email") or "").strip().lower()
    if not email:
        if _oidc_enabled():
            return RedirectResponse("/oidc/login", status_code=302)
        return templates.TemplateResponse(
            "login.html",
            {"request": request, "error": "SSO não retornou e-mail. Contate o administrador."},
            status_code=401,
        )

    user = db.query(User).filter(
        func.lower(User.email) == email, User.is_active == True
    ).first()

    if not user:
        return templates.TemplateResponse(
            "login.html",
            {
                "request": request,
                "error": (
                    f"E-mail {email} não está cadastrado no Predial360. "
                    "Peça a um administrador para criar seu acesso, "
                    "ou use email+senha em /login?local=1 se você tem conta local."
                ),
            },
            status_code=403,
        )

    incoming_role = _role_from_groups(request.headers.get("x-authentik-groups", ""))
    if incoming_role and incoming_role != user.role:
        old = user.role
        user.role = incoming_role
        db.commit()
        add_audit(
            db, user.id, "role_sync_sso",
            details={"from": old.value, "to": incoming_role.value},
            ip=request.client.host if request.client else None,
        )

    token = create_access_token({"sub": str(user.id), "role": user.role.value})
    response = RedirectResponse("/dashboard", status_code=302)
    response.set_cookie(
        "access_token", token, httponly=True, samesite="lax", max_age=86400 * 7
    )
    add_audit(db, user.id, "login_sso", ip=request.client.host if request.client else None)
    return response


@router.post("/login")
async def login(
    request: Request,
    email: Optional[str] = Form(None),
    password: Optional[str] = Form(None),
    db: Session = Depends(get_db),
):
    if not email or not password:
        if _oidc_enabled():
            return RedirectResponse("/oidc/login", status_code=302)
        return templates.TemplateResponse(
            "login.html",
            {"request": request, "error": "Informe e-mail e senha."},
            status_code=400,
        )

    user = authenticate_user(db, email, password)
    if not user:
        return templates.TemplateResponse(
            "login.html",
            {"request": request, "error": "E-mail ou senha incorretos."},
            status_code=401,
        )

    if user.must_change_password:
        from models.password_reset import PasswordResetToken
        db.query(PasswordResetToken).filter(PasswordResetToken.user_id == user.id).delete()
        reset_token = secrets.token_urlsafe(32)
        db.add(PasswordResetToken(
            user_id=user.id,
            token=reset_token,
            expires_at=datetime.utcnow() + timedelta(hours=24),
        ))
        db.commit()
        add_audit(db, user.id, "first_login_redirect", ip=request.client.host if request.client else None)
        return RedirectResponse(f"/first-login/{reset_token}", status_code=302)

    token = create_access_token({"sub": str(user.id), "role": user.role.value})
    response = RedirectResponse("/dashboard", status_code=302)
    response.set_cookie(
        "access_token", token, httponly=True, samesite="lax", max_age=86400 * 7
    )
    add_audit(db, user.id, "login", ip=request.client.host if request.client else None)
    return response


@router.get("/logout")
def logout():
    target = "/login?local=1" if _oidc_enabled() else "/login"
    response = RedirectResponse(target, status_code=302)
    response.delete_cookie("access_token")
    return response


# ── Primeiro acesso — troca de senha obrigatória ─────────────────────────────
@router.get("/first-login/{token}", response_class=HTMLResponse)
def first_login_page(token: str, request: Request, db: Session = Depends(get_db)):
    from models.password_reset import PasswordResetToken
    record = db.query(PasswordResetToken).filter(PasswordResetToken.token == token).first()
    valid = record is not None and record.expires_at > datetime.utcnow()
    return templates.TemplateResponse(
        "first_login.html",
        {"request": request, "token": token, "valid": valid, "error": None},
    )


@router.post("/first-login/{token}", response_class=HTMLResponse)
def first_login_submit(
    token: str,
    request: Request,
    password: str = Form(...),
    password2: str = Form(...),
    db: Session = Depends(get_db),
):
    from models.password_reset import PasswordResetToken

    record = db.query(PasswordResetToken).filter(PasswordResetToken.token == token).first()
    if not record or record.expires_at <= datetime.utcnow():
        return templates.TemplateResponse(
            "first_login.html",
            {"request": request, "token": token, "valid": False, "error": None},
        )

    if password != password2:
        return templates.TemplateResponse(
            "first_login.html",
            {"request": request, "token": token, "valid": True, "error": "As senhas não coincidem."},
        )

    if len(password) < 6:
        return templates.TemplateResponse(
            "first_login.html",
            {"request": request, "token": token, "valid": True, "error": "A senha deve ter pelo menos 6 caracteres."},
        )

    user = db.query(User).filter(User.id == record.user_id).first()
    if not user:
        return templates.TemplateResponse(
            "first_login.html",
            {"request": request, "token": token, "valid": False, "error": None},
        )

    user.hashed_password = hash_password(password)
    user.must_change_password = False
    db.delete(record)
    db.commit()

    access_token = create_access_token({"sub": str(user.id), "role": user.role.value})
    add_audit(db, user.id, "first_login_password_set", ip=request.client.host if request.client else None)

    response = RedirectResponse("/dashboard", status_code=302)
    response.set_cookie("access_token", access_token, httponly=True, samesite="lax", max_age=86400 * 7)
    return response


# ── Esqueci minha senha ───────────────────────────────────────────────────────
@router.get("/forgot-password", response_class=HTMLResponse)
def forgot_password_page(request: Request):
    return templates.TemplateResponse(
        "forgot_password.html", {"request": request, "sent": False, "error": None}
    )


@router.post("/forgot-password", response_class=HTMLResponse)
async def forgot_password_submit(
    request: Request,
    background_tasks: BackgroundTasks,
    email: str = Form(...),
    db: Session = Depends(get_db),
):
    from models.password_reset import PasswordResetToken

    user = db.query(User).filter(
        func.lower(User.email) == email.lower().strip(), User.is_active == True
    ).first()
    if user:
        db.query(PasswordResetToken).filter(PasswordResetToken.user_id == user.id).delete()

        token = secrets.token_urlsafe(32)
        expires = datetime.utcnow() + timedelta(hours=1)
        db.add(PasswordResetToken(user_id=user.id, token=token, expires_at=expires))
        db.commit()

        reset_link = f"{get_public_base_url(request)}/reset-password/{token}"
        from services.notifications import notify_password_reset
        background_tasks.add_task(notify_password_reset, user.email, user.name, reset_link)

    return templates.TemplateResponse(
        "forgot_password.html", {"request": request, "sent": True, "error": None}
    )


@router.get("/reset-password/{token}", response_class=HTMLResponse)
def reset_password_page(token: str, request: Request, db: Session = Depends(get_db)):
    from models.password_reset import PasswordResetToken
    record = db.query(PasswordResetToken).filter(PasswordResetToken.token == token).first()
    valid = record is not None and record.expires_at > datetime.utcnow()
    return templates.TemplateResponse(
        "reset_password.html",
        {"request": request, "token": token, "valid": valid, "error": None, "success": False},
    )


@router.post("/reset-password/{token}", response_class=HTMLResponse)
def reset_password_submit(
    token: str,
    request: Request,
    password: str = Form(...),
    password2: str = Form(...),
    db: Session = Depends(get_db),
):
    from models.password_reset import PasswordResetToken

    record = db.query(PasswordResetToken).filter(PasswordResetToken.token == token).first()
    if not record or record.expires_at <= datetime.utcnow():
        return templates.TemplateResponse(
            "reset_password.html",
            {"request": request, "token": token, "valid": False, "error": None, "success": False},
        )

    if password != password2:
        return templates.TemplateResponse(
            "reset_password.html",
            {"request": request, "token": token, "valid": True, "error": "As senhas não coincidem.", "success": False},
        )

    if len(password) < 6:
        return templates.TemplateResponse(
            "reset_password.html",
            {"request": request, "token": token, "valid": True, "error": "A senha deve ter pelo menos 6 caracteres.", "success": False},
        )

    user = db.query(User).filter(User.id == record.user_id).first()
    if user:
        user.hashed_password = hash_password(password)
        user.must_change_password = False
        db.delete(record)
        db.commit()

    return templates.TemplateResponse(
        "reset_password.html",
        {"request": request, "token": token, "valid": True, "error": None, "success": True},
    )


# ── Integração Hub Chouest (Token de Aplicação) ──────────────────────────────
async def _log_login_to_authentik_background(email: str, name: str, role: str, client_ip: Optional[str]):
    """Envia evento de login do usuário Chouest para a auditoria do Authentik em background."""
    if not settings.AUTHENTIK_API_TOKEN or not settings.AUTHENTIK_EVENTS_API:
        return
    import httpx
    payload = {
        "action": "login",
        "app": "predial360",
        "user": {
            "username": email,
            "email": email,
            "name": name,
        },
        "context": {
            "authorized_application": "predial360",
            "message": "Login realizado via Hub Chouest (Token SSO)",
            "source": "https://hub.chouest.com.br/",
            "role": role,
        },
        "client_ip": client_ip,
    }
    try:
        async with httpx.AsyncClient(timeout=4.0) as client:
            await client.post(
                settings.AUTHENTIK_EVENTS_API,
                headers={
                    "Authorization": f"Bearer {settings.AUTHENTIK_API_TOKEN}",
                    "Content-Type": "application/json",
                },
                json=payload,
            )
    except Exception:
        pass


@router.get("/auth")
async def chouest_token_auth(
    request: Request,
    background_tasks: BackgroundTasks,
    token: Optional[str] = None,
    db: Session = Depends(get_db),
):
    """
    Recebe redirecionamento ?token=XXXX vindo do Hub Chouest,
    valida via Edge Function do Supabase e estabelece sessão local no Predial360.
    """
    if not token:
        return templates.TemplateResponse(
            "login.html",
            {
                "request": request,
                "error": "Nenhum token fornecido pelo Hub Chouest. Por favor, acesse através do portal hub.chouest.com.br.",
            },
            status_code=400,
        )

    import httpx
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(
                settings.HUB_CHOUEST_VALIDATE_URL,
                headers={"Content-Type": "application/json"},
                json={
                    "token": token.strip(),
                    "application_id": settings.HUB_CHOUEST_APP_ID,
                },
            )
            data = resp.json()
    except Exception as e:
        return templates.TemplateResponse(
            "login.html",
            {"request": request, "error": f"Falha na comunicação com o Hub Chouest: {e}"},
            status_code=502,
        )

    if resp.status_code != 200 or not data.get("valid"):
        erro_desc = data.get("error", "Token inválido ou expirado.")
        return templates.TemplateResponse(
            "login.html",
            {
                "request": request,
                "error": f"Acesso não autorizado pelo Hub Chouest ({erro_desc}). Retorne ao portal e tente novamente.",
            },
            status_code=401,
        )

    email = (data.get("user_email") or data.get("email") or "").strip().lower()
    name = data.get("user_name") or data.get("name") or (email.split("@")[0] if email else "Usuário Chouest")
    department = data.get("user_department") or data.get("department")

    if not email:
        return templates.TemplateResponse(
            "login.html",
            {"request": request, "error": "O Hub Chouest não retornou um e-mail válido para esta conta."},
            status_code=400,
        )

    # Usuários existentes mantêm rigorosamente sua role atual; novos entram sempre como USER.
    user = (
        db.query(User)
        .filter(func.lower(User.email) == email, User.is_active == True)
        .order_by(User.id.asc())
        .first()
    )

    if not user:
        user = User(
            name=name,
            email=email,
            hashed_password=hash_password(secrets.token_urlsafe(24)),
            role=Role.USER,
            department=department,
            is_active=True,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        add_audit(
            db,
            user.id,
            "user_created_via_hub_chouest",
            details={"email": email, "role": Role.USER.value, "dept": department},
            ip=request.client.host if request.client else None,
        )
    else:
        updated = False
        if department and not user.department:
            user.department = department
            updated = True
        if name and user.name != name:
            user.name = name
            updated = True
        if updated:
            db.commit()

    client_ip = (
        request.headers.get("x-forwarded-for", "").split(",")[0].strip()
        or (request.client.host if request.client else None)
    )
    background_tasks.add_task(
        _log_login_to_authentik_background,
        email=user.email,
        name=user.name,
        role=user.role.value,
        client_ip=client_ip,
    )

    jwt_token = create_access_token({"sub": str(user.id), "role": user.role.value})
    response = RedirectResponse("/dashboard", status_code=303)
    response.set_cookie(
        "access_token", jwt_token, httponly=True, samesite="lax", max_age=86400 * 7
    )
    add_audit(
        db,
        user.id,
        "login_hub_chouest",
        details={"source": "hub.chouest.com.br"},
        ip=request.client.host if request.client else None,
    )
    return response
