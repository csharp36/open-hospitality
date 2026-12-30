"""AI Owner Copilot & Grounded Morning Briefing HTTP API (OH-21 / OH-9 / OH-12).

Endpoints (all mounted behind `operator_gates = [require_operator, require_active_org]`):
- `GET /api/ai/status`
- `GET /api/ai/briefing?property_id=...&date=...`
- `POST /api/ai/ask`

Invariants:
- Blocking DB + outbound LLM HTTP work executes via `anyio.to_thread.run_sync`.
- Database sessions are opened strictly through `request_session_factory(request)`
  (active-org FORCE RLS) and closed before any outbound LLM call.
- Property scope is enforced via `workforce.resolve_scope`; out-of-scope
  property requests return 403.
- Every `/briefing` and `/ask` read records an `AuditEvent(action="ai_copilot_read")`.
- Live LLM failures fail loudly via `provider_mode="deterministic_fallback"` +
  `provider_warning` rather than silently hiding errors or crashing the request.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime
from typing import Annotated, Literal

import anyio
from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from usali import ai_tools, anomalies, reporting
from usali.auth import Principal, request_session_factory, require_operator
from usali.llm_provider import LLMProvider, LLMProviderError, verify_grounding
from usali.models import AnomalyResolution, AuditEvent, Property
from usali.tenancy import SessionFactory
from usali.workforce import resolve_scope

router = APIRouter(prefix="/api/ai", tags=["ai"])


class ChatTurn(BaseModel):
    role: str = Field(min_length=1, max_length=20)
    content: str = Field(min_length=1, max_length=2000)


class AskRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)
    property_id: str | None = Field(default=None, max_length=50)
    as_of_date: date | None = None
    history: list[ChatTurn] | None = None


class ResolveAnomalyBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    property_id: str = Field(min_length=1, max_length=50)
    status: Literal["acknowledged", "dismissed"]
    note: str | None = Field(default=None, max_length=500)


def _resolve_property_and_allowed(
    session: Session,
    principal: Principal,
    requested_property_id: str | None,
) -> tuple[str, list[str]]:
    scope = resolve_scope(principal, session)
    org_props = list(
        session.scalars(
            select(Property.property_id).order_by(Property.property_id.asc())
        ).all()
    )
    allowed = [pid for pid in org_props if scope.allows_property(pid)]

    if requested_property_id is not None and requested_property_id.strip():
        clean_pid = requested_property_id.strip()
        if not scope.allows_property(clean_pid):
            raise HTTPException(status_code=403, detail="property out of scope")
        if clean_pid not in org_props:
            raise HTTPException(status_code=404, detail="property not found")
        return clean_pid, allowed

    if not allowed:
        raise HTTPException(status_code=404, detail="no properties available in scope")
    return allowed[0], allowed


def _resolve_as_of_date(
    session: Session,
    property_id: str,
    requested_date: date | None,
) -> date:
    if requested_date is not None:
        return requested_date
    for info in reporting.list_properties(session):
        if info.property_id == property_id:
            return info.last_date
    return date.today()


def _llm_provider(request: Request) -> LLMProvider:
    provider: LLMProvider = request.app.state.llm_provider
    return provider


@router.get("/status")
def get_ai_status(
    request: Request,
    principal: Principal = Depends(require_operator),
) -> dict[str, object]:
    """Report the active AI provider mode without exposing any credentials."""
    _ = principal
    provider = _llm_provider(request)
    return {
        "provider": provider.provider_name,
        "model": provider.model_name,
        "live_llm_configured": provider.is_live,
    }


def _run_briefing_sync(
    factory: SessionFactory,
    provider: LLMProvider,
    principal: Principal,
    requested_property_id: str | None,
    requested_date: date | None,
) -> dict[str, object]:
    with factory() as session:
        pid, allowed = _resolve_property_and_allowed(session, principal, requested_property_id)
        as_of = _resolve_as_of_date(session, pid, requested_date)
        radar = anomalies.build_anomaly_radar(
            session,
            pid,
            as_of,
            scope_properties=allowed,
        )
        resolutions: dict[str, dict[str, object]] = {
            row.anomaly_id: {
                "status": row.status,
                "note": row.note,
                "resolved_by": row.resolved_by,
                "resolved_at": row.resolved_at.isoformat(),
            }
            for row in session.scalars(
                select(AnomalyResolution).where(AnomalyResolution.property_id == pid)
            ).all()
        }
        session.add(
            AuditEvent(
                actor_subject=principal.subject[:64],
                action="ai_copilot_read",
                resource_type="ai",
                resource_id=f"briefing:{pid}:{as_of.isoformat()}"[:64],
            )
        )
        session.commit()

    active_alerts: list[anomalies.AnomalyAlert] = []
    resolved_alerts_payload: list[dict[str, object]] = []
    for alert in radar.alerts:
        res_info = resolutions.get(alert.id)
        if res_info is not None:
            resolved_alerts_payload.append({**alert.to_dict(), "resolution": res_info})
        else:
            active_alerts.append(alert)
    active_radar = replace(radar, alerts=active_alerts)

    det_headline, det_narrative = ai_tools.compose_deterministic_briefing(active_radar)
    headline = det_headline
    narrative = det_narrative
    provider_mode = "deterministic"
    model = provider.model_name
    provider_warning: str | None = None

    if provider.is_live:
        sys_prompt, user_prompt = ai_tools.build_briefing_prompts(active_radar)
        try:
            llm_res = provider.generate(sys_prompt, user_prompt, temperature=0.2, max_tokens=500)
            if llm_res.text.strip():
                narrative = llm_res.text.strip()
                provider_mode = llm_res.provider
                model = llm_res.model
            else:
                provider_mode = "deterministic_fallback"
                model = "deterministic-v1"
                provider_warning = (
                    "Live LLM returned an empty response; served verified deterministic briefing."
                )
        except LLMProviderError as exc:
            provider_mode = "deterministic_fallback"
            model = "deterministic-v1"
            provider_warning = (
                f"Live LLM unavailable ({exc}); served verified deterministic briefing."
            )

    grounding_verified, grounding_warnings = verify_grounding(
        f"{headline}\n{narrative}", active_radar.facts
    )
    return {
        "property_id": active_radar.property_id,
        "property_name": active_radar.property_name,
        "as_of_date": active_radar.as_of_date.isoformat(),
        "provider_mode": provider_mode,
        "model": model,
        "provider_warning": provider_warning,
        "headline": headline,
        "narrative": narrative,
        "disclosure_redacted": active_radar.disclosure_redacted,
        "disclosure_notes": active_radar.disclosure_notes,
        "grounding_verified": grounding_verified,
        "grounding_warnings": grounding_warnings,
        "alerts": [a.to_dict() for a in active_alerts],
        "resolved_alerts": resolved_alerts_payload,
        "resolved_count": len(resolved_alerts_payload),
        "highlights": [h.to_dict() for h in active_radar.highlights],
    }


@router.get("/briefing")
async def get_morning_briefing(
    request: Request,
    principal: Principal = Depends(require_operator),
    property_id: Annotated[str | None, Query()] = None,
    as_of_date: Annotated[date | None, Query(alias="date")] = None,
) -> dict[str, object]:
    """Return the Owner Morning Briefing & Deterministic Anomaly Radar."""
    factory = request_session_factory(request)
    provider = _llm_provider(request)
    return await anyio.to_thread.run_sync(
        _run_briefing_sync,
        factory,
        provider,
        principal,
        property_id,
        as_of_date,
    )


def _run_ask_sync(
    factory: SessionFactory,
    provider: LLMProvider,
    principal: Principal,
    body: AskRequest,
) -> dict[str, object]:
    question = body.question.strip()
    if not question:
        raise HTTPException(status_code=422, detail="question must not be blank")

    with factory() as session:
        pid, allowed = _resolve_property_and_allowed(session, principal, body.property_id)
        as_of = _resolve_as_of_date(session, pid, body.as_of_date)
        bundle = ai_tools.select_and_run_tools(
            session,
            question=question,
            property_id=pid,
            as_of_date=as_of,
            allowed_properties=allowed,
        )
        session.add(
            AuditEvent(
                actor_subject=principal.subject[:64],
                action="ai_copilot_read",
                resource_type="ai",
                resource_id=f"ask:{bundle.property_id}:{as_of.isoformat()}"[:64],
            )
        )
        session.commit()

    answer_markdown = ai_tools.compose_deterministic_answer(question, bundle)
    provider_mode = "deterministic"
    model = provider.model_name
    provider_warning: str | None = None

    if provider.is_live:
        history_dicts = (
            [{"role": turn.role, "content": turn.content} for turn in body.history]
            if body.history
            else None
        )
        sys_prompt, user_prompt = ai_tools.build_ask_prompts(
            question, bundle, history=history_dicts
        )
        try:
            llm_res = provider.generate(sys_prompt, user_prompt, temperature=0.2, max_tokens=900)
            if llm_res.text.strip():
                answer_markdown = llm_res.text.strip()
                provider_mode = llm_res.provider
                model = llm_res.model
            else:
                provider_mode = "deterministic_fallback"
                model = "deterministic-v1"
                provider_warning = (
                    "Live LLM returned an empty response; served verified deterministic analysis."
                )
        except LLMProviderError as exc:
            provider_mode = "deterministic_fallback"
            model = "deterministic-v1"
            provider_warning = (
                f"Live LLM unavailable ({exc}); served verified deterministic analysis."
            )

    grounding_verified, grounding_warnings = verify_grounding(answer_markdown, bundle.facts)
    return {
        "answer_markdown": answer_markdown,
        "provider_mode": provider_mode,
        "model": model,
        "provider_warning": provider_warning,
        "grounding_verified": grounding_verified,
        "grounding_warnings": grounding_warnings,
        "disclosure_redacted": bundle.disclosure_redacted,
        "disclosure_notes": bundle.disclosure_notes,
        "evidence": bundle.evidence,
        "suggested_followups": bundle.suggested_followups,
    }


@router.post("/ask")
async def ask_copilot(
    body: AskRequest,
    request: Request,
    principal: Principal = Depends(require_operator),
) -> dict[str, object]:
    """Ask Open Hospitality's grounded AI Financial Analyst a natural-language question."""
    factory = request_session_factory(request)
    provider = _llm_provider(request)
    return await anyio.to_thread.run_sync(
        _run_ask_sync,
        factory,
        provider,
        principal,
        body,
    )


def _resolve_anomaly_sync(
    factory: SessionFactory,
    principal: Principal,
    anomaly_id: str,
    body: ResolveAnomalyBody,
) -> dict[str, object]:
    clean_anomaly_id = anomaly_id.strip()
    if not clean_anomaly_id:
        raise HTTPException(status_code=422, detail="anomaly_id must not be blank")
    clean_note = body.note.strip() if body.note is not None else None
    if clean_note == "":
        clean_note = None
    actor = principal.subject[:64]
    now = datetime.now(UTC)

    with factory() as session:
        pid, _allowed = _resolve_property_and_allowed(session, principal, body.property_id)
        existing = session.scalar(
            select(AnomalyResolution).where(
                AnomalyResolution.property_id == pid,
                AnomalyResolution.anomaly_id == clean_anomaly_id,
            )
        )
        if existing is None:
            row = AnomalyResolution(
                property_id=pid,
                anomaly_id=clean_anomaly_id,
                status=body.status,
                note=clean_note,
                resolved_by=actor,
                resolved_at=now,
            )
            session.add(row)
        else:
            existing.status = body.status
            existing.note = clean_note
            existing.resolved_by = actor
            existing.resolved_at = now
            row = existing

        session.add(
            AuditEvent(
                actor_subject=actor,
                action="anomaly_resolved",
                resource_type="property",
                resource_id=pid[:64],
            )
        )
        session.commit()
        session.refresh(row)
        return {
            "anomaly_id": row.anomaly_id,
            "property_id": row.property_id,
            "status": row.status,
            "note": row.note,
            "resolved_by": row.resolved_by,
            "resolved_at": row.resolved_at.isoformat(),
        }


@router.post("/anomalies/{anomaly_id}/resolve")
async def resolve_anomaly(
    anomaly_id: Annotated[str, Path(min_length=1, max_length=128)],
    body: ResolveAnomalyBody,
    request: Request,
    principal: Principal = Depends(require_operator),
) -> dict[str, object]:
    """Acknowledge or dismiss a Morning Briefing anomaly for a property."""
    factory = request_session_factory(request)
    return await anyio.to_thread.run_sync(
        _resolve_anomaly_sync,
        factory,
        principal,
        anomaly_id,
        body,
    )


def _restore_anomaly_sync(
    factory: SessionFactory,
    principal: Principal,
    anomaly_id: str,
    property_id: str,
) -> dict[str, object]:
    clean_anomaly_id = anomaly_id.strip()
    if not clean_anomaly_id:
        raise HTTPException(status_code=422, detail="anomaly_id must not be blank")
    actor = principal.subject[:64]

    with factory() as session:
        pid, _allowed = _resolve_property_and_allowed(session, principal, property_id)
        existing = session.scalar(
            select(AnomalyResolution).where(
                AnomalyResolution.property_id == pid,
                AnomalyResolution.anomaly_id == clean_anomaly_id,
            )
        )
        if existing is None:
            raise HTTPException(status_code=404, detail="anomaly resolution not found")
        session.delete(existing)
        session.add(
            AuditEvent(
                actor_subject=actor,
                action="anomaly_restored",
                resource_type="property",
                resource_id=pid[:64],
            )
        )
        session.commit()
        return {"restored": True, "anomaly_id": clean_anomaly_id}


@router.delete("/anomalies/{anomaly_id}/resolve")
async def restore_anomaly(
    anomaly_id: Annotated[str, Path(min_length=1, max_length=128)],
    property_id: Annotated[str, Query(min_length=1, max_length=50)],
    request: Request,
    principal: Principal = Depends(require_operator),
) -> dict[str, object]:
    """Restore a previously acknowledged or dismissed anomaly back to active radar."""
    factory = request_session_factory(request)
    return await anyio.to_thread.run_sync(
        _restore_anomaly_sync,
        factory,
        principal,
        anomaly_id,
        property_id,
    )
