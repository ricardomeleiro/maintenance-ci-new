from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Optional
from fastapi import APIRouter, BackgroundTasks, Request, Depends, Form, HTTPException
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy.orm import Session
from config import get_public_base_url, get_effective_root_path
from database import get_db
from template_env import templates
from dependencies import require_login, require_approver, add_audit
from models.user import User, Role
from models.ticket import (
    Ticket, TicketStatusHistory, TicketStatus, TicketCategory,
    get_ticket_status_label, format_brl,
    STATUS_LABELS, STATUS_COLORS, PRIORITY_LABELS, PRIORITY_COLORS, CATEGORY_LABELS,
)
from models.settings import ApprovalConfig

router = APIRouter(prefix="/approvals")

CALENDAR_EVENT_COLORS = {
    TicketStatus.APPROVED: "#0d6efd",
    TicketStatus.IN_PROGRESS: "#f59e0b",
    TicketStatus.COMPLETED: "#198754",
}


def _get_config(db: Session) -> ApprovalConfig:
    cfg = db.query(ApprovalConfig).first()
    if not cfg:
        cfg = ApprovalConfig(num_levels=2)
        db.add(cfg)
        db.commit()
        db.refresh(cfg)
    return cfg


def _ticket_or_404(ticket_id: int, db: Session) -> Ticket:
    t = db.query(Ticket).filter(Ticket.id == ticket_id).first()
    if not t:
        raise HTTPException(status_code=404)
    return t


def _can_act_at_level(user: User, level: int) -> bool:
    """Admin age em qualquer nível. Aprovador com nível definido só age no seu nível;
    aprovador sem nível definido age em qualquer nível."""
    if user.role == Role.ADMIN:
        return True
    if user.role == Role.APPROVER:
        return user.approval_level is None or user.approval_level == level
    return False


def _parse_date(raw: Optional[str]) -> Optional[datetime]:
    if not raw or not raw.strip():
        return None
    try:
        return datetime.fromisoformat(raw.strip())
    except ValueError:
        raise HTTPException(400, "Data inválida. Use o formato AAAA-MM-DD.")


def _parse_currency(raw: Optional[str]) -> Optional[Decimal]:
    if not raw or not raw.strip():
        return None
    cleaned = raw.strip().replace("R$", "").replace("r$", "").replace("\xa0", "").replace(" ", "")
    if not cleaned:
        return None
    if "," in cleaned and "." in cleaned:
        if cleaned.rfind(",") > cleaned.rfind("."):
            cleaned = cleaned.replace(".", "").replace(",", ".")
        else:
            cleaned = cleaned.replace(",", "")
    elif "," in cleaned:
        cleaned = cleaned.replace(",", ".")
    try:
        val = Decimal(cleaned).quantize(Decimal("0.01"))
    except InvalidOperation:
        raise HTTPException(400, "Valor monetário inválido.")
    if val < 0:
        raise HTTPException(400, "O valor do serviço não pode ser negativo.")
    return val


def _safe_redirect(target: Optional[str], fallback: str) -> str:
    if target and target.startswith("/") and not target.startswith("//"):
        return target
    return fallback


# ── Calendário de Manutenções da Base ────────────────────────────────────────
@router.get("/calendar", response_class=HTMLResponse)
def maintenance_calendar(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_approver),
):
    approved_all = (
        db.query(Ticket)
        .filter(Ticket.status == TicketStatus.APPROVED)
        .order_by(Ticket.created_at.asc())
        .all()
    )
    unscheduled_approved = [
        t for t in approved_all if not t.scheduled_date and not t.started_at
    ]
    scheduled_approved = [
        t for t in approved_all if t.scheduled_date or t.started_at
    ]
    inprogress_count = (
        db.query(Ticket).filter(Ticket.status == TicketStatus.IN_PROGRESS).count()
    )
    now = datetime.utcnow()
    month_start = datetime(now.year, now.month, 1)
    completed_month_count = (
        db.query(Ticket)
        .filter(
            Ticket.status == TicketStatus.COMPLETED,
            Ticket.completed_at >= month_start,
        )
        .count()
    )

    return templates.TemplateResponse(
        "approvals/calendar.html",
        {
            "request": request,
            "current_user": current_user,
            "unscheduled_approved": unscheduled_approved,
            "scheduled_approved": scheduled_approved,
            "scheduled_count": len(scheduled_approved),
            "unscheduled_count": len(unscheduled_approved),
            "inprogress_count": inprogress_count,
            "completed_month_count": completed_month_count,
            "TicketCategory": TicketCategory,
            "STATUS_LABELS": STATUS_LABELS,
            "STATUS_COLORS": STATUS_COLORS,
            "PRIORITY_LABELS": PRIORITY_LABELS,
            "PRIORITY_COLORS": PRIORITY_COLORS,
            "CATEGORY_LABELS": CATEGORY_LABELS,
        },
    )


@router.get("/calendar/events", response_class=JSONResponse)
def calendar_events(
    request: Request,
    status: Optional[str] = None,
    category: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_approver),
):
    prefix = get_effective_root_path(request)
    query = db.query(Ticket).filter(
        Ticket.status.in_([
            TicketStatus.APPROVED,
            TicketStatus.IN_PROGRESS,
            TicketStatus.COMPLETED,
        ])
    )
    if status:
        query = query.filter(Ticket.status == status)
    if category:
        query = query.filter(Ticket.category == category)

    tickets = query.order_by(Ticket.id.desc()).all()
    events = []
    for t in tickets:
        start_dt = t.started_at or t.scheduled_date
        if not start_dt:
            if t.status == TicketStatus.IN_PROGRESS:
                start_dt = t.updated_at or t.created_at
            elif t.status == TicketStatus.COMPLETED and t.completed_at:
                start_dt = t.completed_at
            else:
                continue

        start_str = start_dt.strftime("%Y-%m-%d")
        end_str = None
        if t.status == TicketStatus.COMPLETED and t.completed_at:
            if t.completed_at.date() > start_dt.date():
                end_str = (t.completed_at.date() + timedelta(days=1)).isoformat()

        color = CALENDAR_EVENT_COLORS.get(t.status, "#6c757d")
        text_color = "#111827" if t.status == TicketStatus.IN_PROGRESS else "#ffffff"

        event = {
            "id": str(t.id),
            "title": f"#{t.id} {t.title}",
            "start": start_str,
            "allDay": True,
            "backgroundColor": color,
            "borderColor": color,
            "textColor": text_color,
            "extendedProps": {
                "ticket_id": t.id,
                "raw_title": t.title,
                "status": t.status.value,
                "status_label": STATUS_LABELS[t.status],
                "status_color": STATUS_COLORS[t.status],
                "priority_label": PRIORITY_LABELS[t.priority],
                "priority_color": PRIORITY_COLORS[t.priority],
                "category_label": CATEGORY_LABELS[t.category],
                "location": t.location or "—",
                "supplier": t.supplier or "—",
                "requester": t.creator.name if t.creator else "—",
                "scheduled_date": t.scheduled_date.strftime("%d/%m/%Y") if t.scheduled_date else None,
                "started_at": t.started_at.strftime("%d/%m/%Y") if t.started_at else None,
                "start_iso": start_str,
                "completed_at": t.completed_at.strftime("%d/%m/%Y") if t.completed_at else None,
                "duration_days": t.duration_days,
                "cost_formatted": t.cost_formatted if t.service_cost is not None else None,
                "ticket_url": f"{prefix}/tickets/{t.id}",
            },
        }
        if end_str:
            event["end"] = end_str
        events.append(event)

    return JSONResponse(events)


# ── Fila de aprovações pendentes ─────────────────────────────────────────────
@router.get("/pending", response_class=HTMLResponse)
def pending_approvals(
    request: Request,
    db: Session = Depends(get_db),
    current_user: User = Depends(require_approver),
):
    cfg = _get_config(db)

    all_review = (
        db.query(Ticket)
        .filter(Ticket.status == TicketStatus.UNDER_REVIEW)
        .order_by(Ticket.created_at.asc())
        .all()
    )

    if current_user.role == Role.APPROVER and current_user.approval_level:
        my_level = current_user.approval_level
        review_tickets = [t for t in all_review if t.current_approval_level == my_level]
        other_level_tickets = [t for t in all_review if t.current_approval_level != my_level]
    else:
        review_tickets = all_review
        other_level_tickets = []

    approved_tickets = (
        db.query(Ticket)
        .filter(Ticket.status == TicketStatus.APPROVED)
        .order_by(Ticket.created_at.asc())
        .all()
    )
    inprogress_tickets = (
        db.query(Ticket)
        .filter(Ticket.status == TicketStatus.IN_PROGRESS)
        .order_by(Ticket.created_at.asc())
        .all()
    )

    return templates.TemplateResponse(
        "approvals/pending.html",
        {
            "request": request,
            "current_user": current_user,
            "review_tickets": review_tickets,
            "other_level_tickets": other_level_tickets,
            "approved_tickets": approved_tickets,
            "inprogress_tickets": inprogress_tickets,
            "num_levels": cfg.num_levels,
            "STATUS_LABELS": STATUS_LABELS,
            "STATUS_COLORS": STATUS_COLORS,
            "PRIORITY_LABELS": PRIORITY_LABELS,
            "PRIORITY_COLORS": PRIORITY_COLORS,
            "CATEGORY_LABELS": CATEGORY_LABELS,
        },
    )


# ── Submeter para aprovação (OPEN → UNDER_REVIEW, nível 1) ────────────────
@router.post("/{ticket_id}/submit")
async def submit_for_approval(
    ticket_id: int,
    note: Optional[str] = Form(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_login),
):
    ticket = _ticket_or_404(ticket_id, db)
    if ticket.status != TicketStatus.OPEN:
        raise HTTPException(400, "Apenas chamados Abertos podem ser submetidos à análise.")

    if current_user.role == Role.USER and ticket.created_by_id != current_user.id:
        raise HTTPException(403, "Sem permissão para submeter este chamado.")

    old_status = ticket.status
    ticket.status = TicketStatus.UNDER_REVIEW
    ticket.current_approval_level = 1

    db.add(TicketStatusHistory(
        ticket_id=ticket_id,
        old_status=old_status,
        new_status=TicketStatus.UNDER_REVIEW,
        changed_by_id=current_user.id,
        note=note or "Chamado enviado para aprovação N1.",
    ))
    db.commit()
    add_audit(db, current_user.id, "ticket_submitted", "ticket", ticket_id)
    return RedirectResponse(f"/tickets/{ticket_id}", status_code=302)


# ── Aprovar no nível atual (aceita OPEN → auto-submit implícito) ───────────
@router.post("/{ticket_id}/approve")
async def approve_ticket(
    ticket_id: int,
    request: Request,
    background_tasks: BackgroundTasks,
    note: Optional[str] = Form(None),
    supplier: Optional[str] = Form(None),
    scheduled_date: Optional[str] = Form(None),
    assigned_to_id: Optional[int] = Form(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_approver),
):
    ticket = _ticket_or_404(ticket_id, db)
    cfg = _get_config(db)

    if ticket.status == TicketStatus.OPEN:
        # Implicitly submit before approving so history is complete
        db.add(TicketStatusHistory(
            ticket_id=ticket_id,
            old_status=TicketStatus.OPEN,
            new_status=TicketStatus.UNDER_REVIEW,
            changed_by_id=current_user.id,
            note="Chamado enviado para análise.",
        ))
        ticket.status = TicketStatus.UNDER_REVIEW
        ticket.current_approval_level = 1
    elif ticket.status != TicketStatus.UNDER_REVIEW:
        raise HTTPException(400, "Chamado não está em status aprovável.")

    level = ticket.current_approval_level or 1
    if not _can_act_at_level(current_user, level):
        raise HTTPException(403, f"Você não tem permissão para aprovar no nível N{level}.")

    old_status = ticket.status

    supplier_clean = supplier.strip() if supplier and supplier.strip() else None
    if supplier_clean:
        ticket.supplier = supplier_clean

    sched_dt = _parse_date(scheduled_date)

    if level >= cfg.num_levels:
        # Aprovação final
        ticket.status = TicketStatus.APPROVED
        ticket.approved_by_id = current_user.id
        ticket.current_approval_level = None
        if assigned_to_id:
            ticket.assigned_to_id = assigned_to_id
        if sched_dt:
            ticket.scheduled_date = sched_dt
        base_note = note or f"Aprovação final concedida pelo N{level}."
        if supplier_clean and (not note or supplier_clean not in note):
            history_note = f"{base_note} Fornecedor: {supplier_clean}."
        else:
            history_note = base_note
        new_status = TicketStatus.APPROVED
    else:
        # Avança para o próximo nível
        next_level = level + 1
        ticket.current_approval_level = next_level
        base_note = note or f"Aprovado pelo N{level}. Aguardando aprovação N{next_level}."
        if supplier_clean and (not note or supplier_clean not in note):
            history_note = f"{base_note} Fornecedor: {supplier_clean}."
        else:
            history_note = base_note
        new_status = TicketStatus.UNDER_REVIEW

    db.add(TicketStatusHistory(
        ticket_id=ticket_id,
        old_status=old_status,
        new_status=new_status,
        changed_by_id=current_user.id,
        note=history_note,
    ))
    db.commit()

    audit_details = {"supplier": supplier_clean} if supplier_clean else None
    add_audit(db, current_user.id, f"ticket_approved_n{level}", "ticket", ticket_id, audit_details)
    db.refresh(ticket)
    requester_email = ticket.creator.email
    _ = ticket.assignee

    from services.notifications import notify_requester_status_changed
    background_tasks.add_task(
        notify_requester_status_changed,
        ticket, new_status.value, requester_email, history_note, ticket.scheduled_date,
        get_public_base_url(request),
    )

    if new_status == TicketStatus.APPROVED:
        return RedirectResponse(f"/tickets/{ticket_id}", status_code=302)
    return RedirectResponse("/tickets", status_code=302)


# ── Rejeitar ──────────────────────────────────────────────────────────────
@router.post("/{ticket_id}/reject")
async def reject_ticket(
    ticket_id: int,
    request: Request,
    background_tasks: BackgroundTasks,
    rejection_reason: str = Form(...),
    note: Optional[str] = Form(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_approver),
):
    ticket = _ticket_or_404(ticket_id, db)
    if ticket.status not in (TicketStatus.OPEN, TicketStatus.UNDER_REVIEW):
        raise HTTPException(400, "Não é possível rejeitar este chamado.")

    level = ticket.current_approval_level
    if level and not _can_act_at_level(current_user, level):
        raise HTTPException(403, f"Você não tem permissão para rejeitar no nível N{level}.")

    old_status = ticket.status
    ticket.status = TicketStatus.REJECTED
    ticket.rejection_reason = rejection_reason
    ticket.current_approval_level = None

    db.add(TicketStatusHistory(
        ticket_id=ticket_id,
        old_status=old_status,
        new_status=TicketStatus.REJECTED,
        changed_by_id=current_user.id,
        note=note or rejection_reason,
    ))
    db.commit()

    add_audit(db, current_user.id, "ticket_rejected", "ticket", ticket_id)
    db.refresh(ticket)
    requester_email = ticket.creator.email

    from services.notifications import notify_requester_status_changed
    background_tasks.add_task(
        notify_requester_status_changed,
        ticket, "rejected", requester_email, rejection_reason,
        base_url=get_public_base_url(request),
    )

    return RedirectResponse("/tickets", status_code=302)


# ── Agendar / Atualizar data no Calendário (mantendo Aprovado ou Em Execução) ──
@router.post("/{ticket_id}/schedule")
async def schedule_execution(
    ticket_id: int,
    start_date: Optional[str] = Form(None),
    supplier: Optional[str] = Form(None),
    note: Optional[str] = Form(None),
    redirect_to: Optional[str] = Form(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_approver),
):
    ticket = _ticket_or_404(ticket_id, db)
    if ticket.status not in (TicketStatus.APPROVED, TicketStatus.IN_PROGRESS):
        raise HTTPException(400, "Apenas chamados aprovados ou em execução podem ser agendados.")

    dt = _parse_date(start_date)
    ticket.scheduled_date = dt
    if ticket.status == TicketStatus.IN_PROGRESS:
        ticket.started_at = dt

    if supplier is not None and supplier.strip():
        ticket.supplier = supplier.strip()

    date_txt = dt.strftime("%d/%m/%Y") if dt else "sem data definida"
    history_note = note or f"Agendamento de execução atualizado: {date_txt}."
    db.add(TicketStatusHistory(
        ticket_id=ticket_id,
        old_status=ticket.status,
        new_status=ticket.status,
        changed_by_id=current_user.id,
        note=history_note,
    ))
    db.commit()
    add_audit(
        db, current_user.id, "ticket_scheduled", "ticket", ticket_id,
        {"scheduled_date": dt.strftime("%Y-%m-%d") if dt else None},
    )
    return RedirectResponse(_safe_redirect(redirect_to, f"/tickets/{ticket_id}"), status_code=302)


# ── Ações de execução (Iniciar, Concluir, Editar Dados) ───────────────────
@router.post("/{ticket_id}/start")
async def start_execution(
    ticket_id: int,
    request: Request,
    background_tasks: BackgroundTasks,
    start_date: Optional[str] = Form(None),
    supplier: Optional[str] = Form(None),
    note: Optional[str] = Form(None),
    redirect_to: Optional[str] = Form(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_approver),
):
    ticket = _ticket_or_404(ticket_id, db)
    if ticket.status != TicketStatus.APPROVED:
        raise HTTPException(400, "Apenas chamados aprovados podem ser iniciados.")

    dt = _parse_date(start_date)
    if dt:
        ticket.started_at = dt
        if not ticket.scheduled_date:
            ticket.scheduled_date = dt
    elif ticket.scheduled_date and not ticket.started_at:
        ticket.started_at = ticket.scheduled_date

    if supplier and supplier.strip():
        ticket.supplier = supplier.strip()

    old_status = ticket.status
    ticket.status = TicketStatus.IN_PROGRESS

    details_parts = []
    if ticket.started_at:
        details_parts.append(f"Início: {ticket.started_at.strftime('%d/%m/%Y')}")
    if ticket.supplier:
        details_parts.append(f"Fornecedor: {ticket.supplier}")
    suffix = f" ({' · '.join(details_parts)})" if details_parts else ""

    history_note = note or f"Execução iniciada por {current_user.name}{suffix}."
    db.add(TicketStatusHistory(
        ticket_id=ticket_id,
        old_status=old_status,
        new_status=TicketStatus.IN_PROGRESS,
        changed_by_id=current_user.id,
        note=history_note,
    ))
    db.commit()
    add_audit(
        db, current_user.id, "ticket_in_progress", "ticket", ticket_id,
        {"started_at": ticket.started_at.strftime("%Y-%m-%d") if ticket.started_at else None},
    )
    db.refresh(ticket)
    requester_email = ticket.creator.email
    _ = ticket.assignee

    from services.notifications import notify_requester_status_changed
    background_tasks.add_task(
        notify_requester_status_changed,
        ticket, "in_progress", requester_email, history_note,
        base_url=get_public_base_url(request),
    )

    return RedirectResponse(_safe_redirect(redirect_to, f"/tickets/{ticket_id}"), status_code=302)


@router.post("/{ticket_id}/complete")
async def complete_ticket(
    ticket_id: int,
    request: Request,
    background_tasks: BackgroundTasks,
    completion_date: Optional[str] = Form(None),
    service_cost: Optional[str] = Form(None),
    note: Optional[str] = Form(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_approver),
):
    ticket = _ticket_or_404(ticket_id, db)
    if ticket.status != TicketStatus.IN_PROGRESS:
        raise HTTPException(400, "Apenas chamados em execução podem ser concluídos.")

    comp_dt = _parse_date(completion_date)
    cost_val = _parse_currency(service_cost)

    old_status = ticket.status
    ticket.status = TicketStatus.COMPLETED
    ticket.completed_at = comp_dt if comp_dt else datetime.utcnow()
    if cost_val is not None:
        ticket.service_cost = cost_val

    extra_info = []
    if comp_dt:
        extra_info.append(f"Data de conclusão: {comp_dt.strftime('%d/%m/%Y')}")
    if cost_val is not None:
        extra_info.append(f"Valor: {format_brl(cost_val)}")

    base_note = note or "Serviço concluído."
    history_note = f"{base_note} ({' · '.join(extra_info)})" if extra_info and not note else base_note

    db.add(TicketStatusHistory(
        ticket_id=ticket_id,
        old_status=old_status,
        new_status=TicketStatus.COMPLETED,
        changed_by_id=current_user.id,
        note=history_note,
    ))
    db.commit()

    add_audit(
        db, current_user.id, "ticket_completed", "ticket", ticket_id,
        {
            "completed_at": ticket.completed_at.strftime("%Y-%m-%d"),
            "service_cost": float(cost_val) if cost_val is not None else None,
        },
    )
    db.refresh(ticket)
    requester_email = ticket.creator.email

    from services.notifications import notify_requester_status_changed
    background_tasks.add_task(
        notify_requester_status_changed,
        ticket, "completed", requester_email, base_note,
        base_url=get_public_base_url(request),
    )

    return RedirectResponse(f"/tickets/{ticket_id}", status_code=302)


@router.post("/{ticket_id}/execution-data")
async def update_execution_data(
    ticket_id: int,
    supplier: Optional[str] = Form(None),
    scheduled_date: Optional[str] = Form(None),
    start_date: Optional[str] = Form(None),
    completion_date: Optional[str] = Form(None),
    service_cost: Optional[str] = Form(None),
    db: Session = Depends(get_db),
    current_user: User = Depends(require_approver),
):
    ticket = _ticket_or_404(ticket_id, db)

    ticket.supplier = supplier.strip() if supplier and supplier.strip() else None
    ticket.scheduled_date = _parse_date(scheduled_date)
    ticket.started_at = _parse_date(start_date)

    comp_dt = _parse_date(completion_date)
    if comp_dt:
        ticket.completed_at = comp_dt

    ticket.service_cost = _parse_currency(service_cost)

    db.commit()
    add_audit(
        db, current_user.id, "ticket_execution_data_updated", "ticket", ticket_id,
        {
            "supplier": ticket.supplier,
            "started_at": ticket.started_at.strftime("%Y-%m-%d") if ticket.started_at else None,
            "completed_at": ticket.completed_at.strftime("%Y-%m-%d") if ticket.completed_at else None,
            "service_cost": float(ticket.service_cost) if ticket.service_cost is not None else None,
        },
    )
    return RedirectResponse(f"/tickets/{ticket_id}", status_code=302)
