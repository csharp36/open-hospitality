"""Tests for Backend AI Core Engine: LLMProvider, Grounding Verifier,
Deterministic Anomaly Radar, Grounded Tools, and `/api/ai/*` endpoints (OH-21)."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from tests.authkit import DEFAULT_ORG_ALIAS, make_authkit
from tests.conftest import prod_settings
from tests.employees import make_employee
from tests.grants import grant_role
from tests.test_portfolio import _fin_fact, _post_je, _stat
from tests.test_property_config_api import _admin_headers
from usali import crm_pull, gl_chart
from usali.config import Settings
from usali.crm_feed import CrmDemandDay, CrmDemandPull
from usali.db import make_session_factory
from usali.keycloak_admin import InMemoryKeycloakAdmin
from usali.llm_provider import (
    DeterministicFallbackProvider,
    GeminiLLMProvider,
    LLMProvider,
    LLMProviderError,
    llm_provider_from_settings,
    verify_grounding,
)
from usali.models import (
    AuditEvent,
    Department,
    Organization,
    Property,
    PropertyBridgeConfig,
    PropertyDebtTranche,
    RoomInventory,
    Timecard,
    UsaliLaborFact,
)
from usali.server import create_app


def _ai_client(
    db_engine,
    tmp_path,
    verifier,
    *,
    llm_provider: LLMProvider | None = None,
) -> TestClient:
    app = create_app(
        inbox_dir=tmp_path / "inbox",
        processed_dir=tmp_path / "processed",
        failed_dir=tmp_path / "failed",
        session_factory=make_session_factory(db_engine),
        token_verifier=verifier,
        keycloak_admin=InMemoryKeycloakAdmin(),
        llm_provider=llm_provider,
    )
    return TestClient(app)


def _seed_two_properties(db_session) -> None:
    db_session.merge(
        Organization(org_id=1, kc_org_alias=DEFAULT_ORG_ALIAS, name="Demo Hospitality")
    )
    db_session.add_all(
        [
            Property(
                property_id="HISJ",
                org_id=1,
                name="Holiday Inn San Jose",
                pms_source="OPERA",
                wage_jurisdiction="US-CA",
            ),
            Property(
                property_id="SSSJ",
                org_id=1,
                name="Staybridge Suites San Jose",
                pms_source="AUTOCLERK",
                wage_jurisdiction="US-CA",
            ),
        ]
    )
    db_session.flush()
    gl_chart.seed_chart(db_session, org_id=1)
    db_session.add_all(
        [
            RoomInventory(property_id="HISJ", effective_date=date(2025, 1, 1), total_rooms=100),
            RoomInventory(property_id="SSSJ", effective_date=date(2025, 1, 1), total_rooms=80),
        ]
    )
    db_session.flush()


# =============================================================================
# 1. UNIT TESTS: GROUNDING VERIFIER & CONFIG GUARDS
# =============================================================================


def test_verify_grounding_accepts_exact_rounded_k_and_pct_forms():
    facts = {
        "operating_revenue": "123456.78",
        "occupancy": "0.8642",
        "dscr": "1.5842",
        "revpar": "142.35",
        "wow_delta_pct": "12.4",
    }
    prose = (
        "Through 2026-07-31 in 2026, revenue reached $123,456.78 (or $123,457 / $123.5k) "
        "with occupancy at 86.4% (86%), RevPAR of $142.35, WoW growth of +12.4%, "
        "and DSCR coverage at 1.58x."
    )
    ok, warnings = verify_grounding(prose, facts)
    assert ok is True
    assert warnings == []


def test_verify_grounding_flags_invented_currency_pct_and_multiplier():
    facts = {
        "operating_revenue": "50000.00",
        "occupancy": "0.7500",
        "dscr": "1.4000",
    }
    prose = (
        "Revenue jumped to $999,999.00 with occupancy at 92.5% and DSCR of 2.85x in 2026."
    )
    ok, warnings = verify_grounding(prose, facts)
    assert ok is False
    assert len(warnings) == 3
    joined = " ".join(warnings)
    assert "$999,999.00" in joined
    assert "92.5%" in joined
    assert "2.85x" in joined


def test_llm_base_url_enforces_https_in_prod():
    with pytest.raises(ValueError, match="llm_base_url"):
        prod_settings(llm_base_url="http://generativelanguage.example.com")
    ok = prod_settings(llm_base_url="https://generativelanguage.googleapis.com")
    assert ok.llm_base_url == "https://generativelanguage.googleapis.com"


def test_llm_provider_from_settings_selection():
    det = llm_provider_from_settings(Settings(env="dev", llm_provider="deterministic"))
    assert isinstance(det, DeterministicFallbackProvider)
    assert det.is_live is False

    no_key = llm_provider_from_settings(
        Settings(env="dev", llm_provider="gemini", llm_api_key="")
    )
    assert isinstance(no_key, DeterministicFallbackProvider)

    live = llm_provider_from_settings(
        Settings(env="dev", llm_provider="gemini", llm_api_key="test-key-123")
    )
    assert isinstance(live, GeminiLLMProvider)
    assert live.is_live is True
    assert live.provider_name == "gemini"


# =============================================================================
# 2. UNIT TESTS: GEMINI PROVIDER HTTP CONTRACT & ERROR HANDLING
# =============================================================================


def test_gemini_provider_sends_header_not_query_param_and_parses_text():
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "content": {
                            "parts": [{"text": "MTD revenue is $50,000 with 75.0% occupancy."}]
                        }
                    }
                ]
            },
        )

    provider = GeminiLLMProvider(
        api_key="super-secret-key",
        model="gemini-2.5-flash",
        base_url="https://generativelanguage.googleapis.com",
        transport=httpx.MockTransport(handler),
    )
    res = provider.generate("system instructions", "user facts")
    assert res.provider == "gemini"
    assert res.model == "gemini-2.5-flash"
    assert res.text == "MTD revenue is $50,000 with 75.0% occupancy."
    assert len(captured) == 1
    req = captured[0]
    assert req.url.path == "/v1beta/models/gemini-2.5-flash:generateContent"
    assert "super-secret-key" not in str(req.url)
    assert req.headers.get("x-goog-api-key") == "super-secret-key"


def test_gemini_provider_routes_aq_keys_to_generativelanguage_and_explicit_vertex_base_url():
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": "Gemini OK"}]}}]},
        )

    # Default base URL routes AQ.* keys to generativelanguage.googleapis.com
    provider = GeminiLLMProvider(
        api_key="AQ.fake-key",
        model="gemini-3.5-flash-lite",
        transport=httpx.MockTransport(handler),
    )
    res = provider.generate("sys", "usr")
    assert res.text == "Gemini OK"
    assert captured[0].url.host == "generativelanguage.googleapis.com"
    assert captured[0].url.path == "/v1beta/models/gemini-3.5-flash-lite:generateContent"
    assert captured[0].headers.get("x-goog-api-key") == "AQ.fake-key"

    # Explicit aiplatform.googleapis.com base URL routes to Vertex Express path
    vertex = GeminiLLMProvider(
        api_key="AQ.fake-key",
        model="gemini-3.5-flash-lite",
        base_url="https://aiplatform.googleapis.com",
        transport=httpx.MockTransport(handler),
    )
    vertex.generate("sys", "usr")
    assert captured[1].url.host == "aiplatform.googleapis.com"
    assert captured[1].url.path == "/v1/publishers/google/models/gemini-3.5-flash-lite:generateContent"


def test_gemini_provider_raises_on_http_error_timeout_and_empty_response():
    def err_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(503, text="Service Unavailable")

    p_err = GeminiLLMProvider(api_key="k", transport=httpx.MockTransport(err_handler))
    with pytest.raises(LLMProviderError, match="HTTP 503"):
        p_err.generate("sys", "usr")

    def timeout_handler(_req: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out")

    p_timeout = GeminiLLMProvider(api_key="k", transport=httpx.MockTransport(timeout_handler))
    with pytest.raises(LLMProviderError, match="timed out"):
        p_timeout.generate("sys", "usr")

    def empty_handler(_req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"candidates": []})

    p_empty = GeminiLLMProvider(api_key="k", transport=httpx.MockTransport(empty_handler))
    with pytest.raises(LLMProviderError, match="no candidates"):
        p_empty.generate("sys", "usr")


# =============================================================================
# 3. INTEGRATION TESTS: /api/ai/status, /api/ai/briefing, /api/ai/ask
# =============================================================================


def test_ai_status_and_briefing_with_dscr_crm_and_audit(db_engine, db_session, tmp_path):
    _seed_two_properties(db_session)
    day = date(2026, 7, 31)
    _stat(db_session, "HISJ", "OPERA", day, "ROOMS_OCCUPIED", 85)
    _stat(db_session, "HISJ", "OPERA", day, "ROOM_REVENUE", 17000)
    _stat(db_session, "HISJ", "OPERA", day, "TOTAL_REVENUE", 20000)
    _fin_fact(
        db_session,
        "HISJ",
        "OPERA",
        day,
        schedule_id=1,
        major="Operated Departments",
        sub="Rooms",
        line_item="Room Revenue",
        amount=Decimal("17000.00"),
    )
    # Post operating expense so GOP & DSCR compute cleanly
    _post_je(
        db_session,
        "HISJ",
        day,
        "ap_bill",
        [("5100", "Debit", "6000"), ("2000", "Credit", "6000")],
    )
    # Configure bridge + debt tranche with DSCR covenant
    db_session.add(
        PropertyBridgeConfig(
            property_id="HISJ",
            base_mgmt_fee_pct=Decimal("0.0300"),
            incentive_mgmt_fee_pct=Decimal("0.0000"),
            ffe_reserve_pct=Decimal("0.0400"),
            monthly_property_tax=Decimal("1000.00"),
            monthly_insurance=Decimal("500.00"),
            monthly_rent_fixed=Decimal("0.00"),
            monthly_depreciation=Decimal("1000.00"),
            min_dscr_covenant=Decimal("1.2500"),
            updated_by="seed",
        )
    )
    db_session.add(
        PropertyDebtTranche(
            property_id="HISJ",
            lender_name="First Hospitality Bank",
            tranche_name="Senior Mortgage",
            original_principal=Decimal("5000000.00"),
            current_balance=Decimal("4500000.00"),
            annual_interest_rate=Decimal("0.06500"),
            monthly_principal=Decimal("2000.00"),
            monthly_interest=Decimal("6000.00"),
            start_date=date(2025, 1, 1),
            maturity_date=date(2030, 12, 31),
            is_active=True,
            created_by="seed",
        )
    )
    # Forward CRM group surge ("Fat Thursday" on 2026-08-06)
    crm_pull.store_pull(
        db_session,
        property_id="HISJ",
        provider="delphi",
        horizon_start=date(2026, 7, 31),
        horizon_end=date(2026, 8, 15),
        pull=CrmDemandPull(
            days=(
                CrmDemandDay(
                    stay_date=date(2026, 8, 6),
                    rooms_on_books=92,
                    group_rooms=45,
                    event_covers=140,
                    labels=("Fat Thursday Tech Summit",),
                ),
            ),
            dropped_fields={},
        ),
    )
    db_session.commit()

    verifier, mint = make_authkit()
    client = _ai_client(db_engine, tmp_path, verifier)
    headers = _admin_headers(mint, db_session)

    # 1. /api/ai/status
    st = client.get("/api/ai/status", headers=headers)
    assert st.status_code == 200
    assert st.json() == {
        "provider": "deterministic",
        "model": "deterministic-v1",
        "live_llm_configured": False,
    }

    # 2. /api/ai/briefing
    br = client.get(
        "/api/ai/briefing",
        params={"property_id": "HISJ", "date": "2026-07-31"},
        headers=headers,
    )
    assert br.status_code == 200, br.text
    body = br.json()
    assert body["property_id"] == "HISJ"
    assert body["property_name"] == "Holiday Inn San Jose"
    assert body["as_of_date"] == "2026-07-31"
    assert body["provider_mode"] == "deterministic"
    assert body["model"] == "deterministic-v1"
    assert body["provider_warning"] is None
    assert body["grounding_verified"] is True
    assert body["grounding_warnings"] == []
    assert len(body["highlights"]) >= 3
    alert_ids = [a["id"] for a in body["alerts"]]
    assert any(aid.startswith("crm-demand-surge-2026-08-06") for aid in alert_ids)
    assert any(aid.startswith("dscr-") for aid in alert_ids)
    crm_alert = next(a for a in body["alerts"] if aid_matches(a["id"], "crm-demand-surge"))
    assert crm_alert["deep_link"] == "/schedule"
    assert "Fat Thursday" in crm_alert["detail"]
    assert crm_alert["ask_prompt"]

    # 3. AuditEvent recorded
    db_session.expire_all()
    events = db_session.scalars(
        select(AuditEvent).where(
            AuditEvent.action == "ai_copilot_read",
            AuditEvent.resource_type == "ai",
        )
    ).all()
    assert len(events) == 1
    assert events[0].resource_id == "briefing:HISJ:2026-07-31"


def aid_matches(value: str, prefix: str) -> bool:
    return value.startswith(prefix)


def test_ai_ask_portfolio_comparison_and_adr006_suppression(db_engine, db_session, tmp_path):
    _seed_two_properties(db_session)
    day = date(2026, 7, 15)
    _stat(db_session, "HISJ", "OPERA", day, "ROOMS_OCCUPIED", 80)
    _stat(db_session, "HISJ", "OPERA", day, "ROOM_REVENUE", 16000)
    _stat(db_session, "HISJ", "OPERA", day, "TOTAL_REVENUE", 18000)
    _fin_fact(
        db_session,
        "HISJ",
        "OPERA",
        day,
        schedule_id=1,
        major="Operated Departments",
        sub="Rooms",
        line_item="Room Revenue",
        amount=Decimal("16000.00"),
    )

    _stat(db_session, "SSSJ", "AUTOCLERK", day, "ROOMS_OCCUPIED", 60)
    _stat(db_session, "SSSJ", "AUTOCLERK", day, "ROOM_REVENUE", 9000)
    _stat(db_session, "SSSJ", "AUTOCLERK", day, "TOTAL_REVENUE", 10000)
    _fin_fact(
        db_session,
        "SSSJ",
        "AUTOCLERK",
        day,
        schedule_id=1,
        major="Operated Departments",
        sub="Rooms",
        line_item="Room Revenue",
        amount=Decimal("9000.00"),
    )

    # Seed a single-employee Maintenance department (ADR-006 must withhold $247.68 wage!)
    maint_dept = Department(property_id="HISJ", name="Maintenance")
    db_session.add(maint_dept)
    db_session.flush()
    solo_emp = make_employee(
        db_session, property_id="HISJ", full_name="Solo Engineer", pay_type="hourly"
    )
    db_session.flush()
    card = Timecard(
        employee_id=solo_emp.employee_id,
        period_start=date(2026, 7, 6),
        period_end=date(2026, 7, 19),
        status="approved",
    )
    db_session.add(card)
    db_session.flush()
    db_session.add(
        UsaliLaborFact(
            property_id="HISJ",
            business_date=day,
            department_id=maint_dept.department_id,
            hours=Decimal("8.00"),
            ot_hours=Decimal("0.00"),
            est_cost=Decimal("247.68"),
            timecard_id=card.timecard_id,
        )
    )
    db_session.commit()

    verifier, mint = make_authkit()
    client = _ai_client(db_engine, tmp_path, verifier)
    headers = _admin_headers(mint, db_session)

    # 1. Portfolio comparison question
    r_port = client.post(
        "/api/ai/ask",
        json={
            "question": "Compare HISJ and SSSJ performance in July 2026",
            "property_id": "HISJ",
            "as_of_date": "2026-07-31",
        },
        headers=headers,
    )
    assert r_port.status_code == 200, r_port.text
    p_body = r_port.json()
    assert p_body["provider_mode"] == "deterministic"
    assert p_body["grounding_verified"] is True
    assert p_body["grounding_warnings"] == []
    assert "HISJ" in p_body["answer_markdown"]
    assert "SSSJ" in p_body["answer_markdown"]
    assert any(
        e["tool"] == "portfolio_rollup"
        and e["deep_link"] == "/portfolio"
        and isinstance(e["highlights"], list)
        and len(e["highlights"]) >= 1
        for e in p_body["evidence"]
    )

    # 2. ADR-006 suppression check on single-employee Maintenance department
    r_priv = client.post(
        "/api/ai/ask",
        json={
            "question": "What are Maintenance wages and hourly pay rate in July 2026?",
            "property_id": "HISJ",
            "as_of_date": "2026-07-31",
        },
        headers=headers,
    )
    assert r_priv.status_code == 200, r_priv.text
    priv_body = r_priv.json()
    assert priv_body["disclosure_redacted"] is True
    assert len(priv_body["disclosure_notes"]) >= 1
    assert any("ADR-006" in note for note in priv_body["disclosure_notes"])
    # Must NEVER expose the solo employee's name, cost ($247.68), or hourly rate ($30.96)
    serialized = str(priv_body)
    assert "Solo Engineer" not in serialized
    assert "247.68" not in serialized
    assert "30.96" not in serialized
    # Operational hours remain visible
    assert "8.00" in priv_body["answer_markdown"]
    assert priv_body["grounding_verified"] is True

    # 3. Verify AuditEvent rows were written for both asks
    db_session.expire_all()
    ask_events = db_session.scalars(
        select(AuditEvent).where(
            AuditEvent.action == "ai_copilot_read",
            AuditEvent.resource_type == "ai",
        )
    ).all()
    assert len(ask_events) == 2


def test_ai_live_gemini_fallback_and_grounding_detection(db_engine, db_session, tmp_path):
    _seed_two_properties(db_session)
    day = date(2026, 7, 15)
    _stat(db_session, "HISJ", "OPERA", day, "ROOMS_OCCUPIED", 75)
    _stat(db_session, "HISJ", "OPERA", day, "ROOM_REVENUE", 15000)
    _stat(db_session, "HISJ", "OPERA", day, "TOTAL_REVENUE", 16000)
    _fin_fact(
        db_session,
        "HISJ",
        "OPERA",
        day,
        schedule_id=1,
        major="Operated Departments",
        sub="Rooms",
        line_item="Room Revenue",
        amount=Decimal("15000.00"),
    )
    db_session.commit()

    verifier, mint = make_authkit()
    headers = _admin_headers(mint, db_session)

    # 1. Failing Gemini provider -> loud deterministic_fallback with provider_warning
    failing_gemini = GeminiLLMProvider(
        api_key="live-key",
        transport=httpx.MockTransport(lambda _r: httpx.Response(500, text="Internal Error")),
    )
    c_fail = _ai_client(db_engine, tmp_path, verifier, llm_provider=failing_gemini)
    st = c_fail.get("/api/ai/status", headers=headers)
    assert st.status_code == 200
    assert st.json()["live_llm_configured"] is True

    r_fallback = c_fail.post(
        "/api/ai/ask",
        json={
            "question": "How is HISJ performing in July 2026?",
            "property_id": "HISJ",
            "as_of_date": "2026-07-31",
        },
        headers=headers,
    )
    assert r_fallback.status_code == 200, r_fallback.text
    fb = r_fallback.json()
    assert fb["provider_mode"] == "deterministic_fallback"
    assert fb["model"] == "deterministic-v1"
    assert fb["provider_warning"] is not None
    assert "HTTP 500" in fb["provider_warning"]
    assert fb["grounding_verified"] is True

    # 2. Live Gemini provider returning an ungrounded hallucinated figure -> flagged!
    hallucinating_gemini = GeminiLLMProvider(
        api_key="live-key",
        transport=httpx.MockTransport(
            lambda _r: httpx.Response(
                200,
                json={
                    "candidates": [
                        {
                            "content": {
                                "parts": [
                                    {
                                        "text": (
                                            "HISJ room revenue was $15,000.00, plus a "
                                            "bonus $888,888.00 windfall."
                                        )
                                    }
                                ]
                            }
                        }
                    ]
                },
            )
        ),
    )
    c_live = _ai_client(db_engine, tmp_path, verifier, llm_provider=hallucinating_gemini)
    r_halluc = c_live.post(
        "/api/ai/ask",
        json={
            "question": "Summarize HISJ performance in July 2026",
            "property_id": "HISJ",
            "as_of_date": "2026-07-31",
        },
        headers=headers,
    )
    assert r_halluc.status_code == 200
    hb = r_halluc.json()
    assert hb["provider_mode"] == "gemini"
    assert hb["provider_warning"] is None
    assert hb["grounding_verified"] is False
    assert any("$888,888.00" in w for w in hb["grounding_warnings"])


def test_ai_property_scope_enforcement_and_auth(db_engine, db_session, tmp_path):
    _seed_two_properties(db_session)
    _stat(db_session, "HISJ", "OPERA", date(2026, 7, 15), "ROOMS_OCCUPIED", 50)
    _stat(db_session, "HISJ", "OPERA", date(2026, 7, 15), "ROOM_REVENUE", 10000)
    _stat(db_session, "HISJ", "OPERA", date(2026, 7, 15), "TOTAL_REVENUE", 10000)
    grant_role(db_session, "property_gm", sub="gm-hisj", org_id=1, property_id="HISJ")
    db_session.commit()

    verifier, mint = make_authkit()
    client = _ai_client(db_engine, tmp_path, verifier)

    # Unauthenticated -> 401
    assert client.get("/api/ai/status").status_code == 401

    gm_headers = {"Authorization": f"Bearer {mint(sub='gm-hisj', roles=['property_gm'])}"}

    # In-scope property -> 200
    r_ok = client.get(
        "/api/ai/briefing",
        params={"property_id": "HISJ", "date": "2026-07-15"},
        headers=gm_headers,
    )
    assert r_ok.status_code == 200

    # Out-of-scope property -> 403 on both /briefing and /ask
    r_403_b = client.get(
        "/api/ai/briefing",
        params={"property_id": "SSSJ", "date": "2026-07-15"},
        headers=gm_headers,
    )
    assert r_403_b.status_code == 403

    r_403_a = client.post(
        "/api/ai/ask",
        json={"question": "How is SSSJ doing?", "property_id": "SSSJ"},
        headers=gm_headers,
    )
    assert r_403_a.status_code == 403
