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

from datetime import date
from typing import Annotated

import anyio
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from usali import ai_tools, anomalies, reporting
from usali.auth import Principal, request_session_factory, require_operator
from usali.llm_provider import LLMProvider, LLMProviderError, verify_grounding
from usali.models import AuditEvent, Property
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
        session.add(
            AuditEvent(
                actor_subject=principal.subject[:64],
                action="ai_copilot_read",
                resource_type="ai",
                resource_id=f"briefing:{pid}:{as_of.isoformat()}"[:64],
            )
        )
        session.commit()

    det_headline, det_narrative = ai_tools.compose_deterministic_briefing(radar)
    headline = det_headline
    narrative = det_narrative
    provider_mode = "deterministic"
    model = provider.model_name
    provider_warning: str | None = None

    if provider.is_live:
        sys_prompt, user_prompt = ai_tools.build_briefing_prompts(radar)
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
        f"{headline}\n{narrative}", radar.facts
    )
    return {
        "property_id": radar.property_id,
        "property_name": radar.property_name,
        "as_of_date": radar.as_of_date.isoformat(),
        "provider_mode": provider_mode,
        "model": model,
        "provider_warning": provider_warning,
        "headline": headline,
        "narrative": narrative,
        "disclosure_redacted": radar.disclosure_redacted,
        "disclosure_notes": radar.disclosure_notes,
        "grounding_verified": grounding_verified,
        "grounding_warnings": grounding_warnings,
        "alerts": [a.to_dict() for a in radar.alerts],
        "highlights": [h.to_dict() for h in radar.highlights],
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
