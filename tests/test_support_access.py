"""Consent-gated one-time support access (Sprint 3) integration & RLS tests.

Every HTTP test here connects through `app_role_engine` (`usali_app` — no
BYPASSRLS, not the table owner) so FORCE ROW LEVEL SECURITY genuinely applies
to `support_access_grant`, `property`, `audit_event`, and all tenant tables.
"""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, select
from sqlalchemy.orm import Session

from tests.authkit import DEFAULT_ORG_ALIAS, make_authkit
from tests.employees import make_employee
from tests.grants import grant_role
from usali.auth import ACTIVE_ORG_HEADER, PLATFORM_SUPPORT, SUPPORT_GRANT_HEADER
from usali.db import make_session_factory
from usali.keycloak_admin import InMemoryKeycloakAdmin
from usali.mapping.property_registry import ensure_default_org
from usali.models import (
    IngestBatch,
    Organization,
    PmsDailyFinancialStage,
    Property,
    SupportAccessGrant,
    UsaliFinancialFact,
)
from usali.opener import SoftwareOpener
from usali.photo_store import InMemoryPhotoStore
from usali.server import create_app

RIVAL_ALIAS = "rival-hotel-group"
ADMIN_A_SUB = "org-a-owner"
ADMIN_B_SUB = "org-b-owner"
SUPPORT_SUB = "support-eng-1"
OTHER_SUPPORT_SUB = "support-eng-2"


@pytest.fixture
def support_world(db_session: Session) -> dict[str, object]:
    """Two orgs with properties, one financial fact per org, and an employee in Org A."""
    ensure_default_org(db_session)  # org 1 = pilot-hotel-group
    db_session.add(
        Organization(org_id=2, name="Rival Hotel Group", kc_org_alias=RIVAL_ALIAS)
    )
    db_session.flush()
    db_session.add(
        Property(property_id="SUPA", org_id=1, name="Org A Hotel", pms_source="OPERA")
    )
    db_session.add(
        Property(property_id="SUPB", org_id=2, name="Org B Hotel", pms_source="OPERA")
    )
    db_session.flush()

    for org_id, prop_id in ((1, "SUPA"), (2, "SUPB")):
        batch = IngestBatch(
            org_id=org_id,
            pms_source="OPERA",
            report_type="trial_balance",
            source_file=f"{prop_id}.pdf",
            file_hash=f"hash-{prop_id}",
            status="completed",
            row_count=1,
        )
        db_session.add(batch)
        db_session.flush()
        stage = PmsDailyFinancialStage(
            org_id=org_id,
            property_id=prop_id,
            pms_source="OPERA",
            report_type="trial_balance",
            business_date=date(2026, 7, 7),
            pms_trx_code="1000",
            pms_trx_desc="Room Revenue",
            raw_amount=Decimal("1000.00"),
            room_count=10,
            source_file=f"{prop_id}.pdf",
            ingest_batch_id=batch.batch_id,
            row_hash=f"row-{prop_id}",
        )
        db_session.add(stage)
        db_session.flush()
        db_session.add(
            UsaliFinancialFact(
                org_id=org_id,
                property_id=prop_id,
                pms_source="OPERA",
                business_date=date(2026, 7, 7),
                usali_edition=12,
                usali_schedule_id=1,
                usali_major_category="Operated Departments",
                usali_sub_category="Rooms",
                usali_line_item="Transient Rooms Revenue",
                amount=Decimal("1000.00"),
                room_count=10,
                ingest_batch_id=batch.batch_id,
                stage_id=stage.stage_id,
            )
        )

    emp = make_employee(
        db_session,
        property_id="SUPA",
        full_name="Ada Lovelace",
        pay_type="hourly",
    )
    db_session.commit()

    grant_role(db_session, "org_admin", sub=ADMIN_A_SUB, org_id=1)
    grant_role(db_session, "org_admin", sub=ADMIN_B_SUB, org_id=2)
    grant_role(db_session, "accountant", sub="acct-a", org_id=1)
    return {"employee_id": emp.employee_id}


def _client(app_role_engine: Engine, tmp_path: Path, verifier: object) -> TestClient:
    app = create_app(
        inbox_dir=tmp_path / "in",
        processed_dir=tmp_path / "p",
        failed_dir=tmp_path / "f",
        session_factory=make_session_factory(app_role_engine),
        token_verifier=verifier,  # type: ignore[arg-type]
        keycloak_admin=InMemoryKeycloakAdmin(),
        photo_store=InMemoryPhotoStore(),
        opener=SoftwareOpener.generate(key_id="sup"),
    )
    return TestClient(app)


def _auth(token: str, **extra: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", **extra}


def test_platform_support_without_grant_refused_everywhere(
    app_role_engine: Engine, tmp_path: Path, support_world: dict[str, object]
) -> None:
    """Zero standing access: platform_support has no org access without a valid grant."""
    _ = support_world
    verifier, mint = make_authkit()
    client = _client(app_role_engine, tmp_path, verifier)
    # Platform support engineers carry no tenant org membership in Keycloak.
    support_tok = mint(roles=[PLATFORM_SUPPORT], sub=SUPPORT_SUB, organizations=None)

    assert client.get("/api/properties", headers=_auth(support_tok)).status_code == 403
    assert (
        client.get(
            "/api/sos?property=SUPA&date=2026-07-07", headers=_auth(support_tok)
        ).status_code
        == 403
    )
    assert client.get("/api/support/grants", headers=_auth(support_tok)).status_code == 403

    # Bogus or malformed X-Support-Grant headers are refused before any handler runs.
    for bad in ("not-a-token", f"{DEFAULT_ORG_ALIAS}.bogus-secret", "unknown-org.secret"):
        r = client.get(
            "/api/properties",
            headers=_auth(support_tok, **{SUPPORT_GRANT_HEADER: bad}),
        )
        assert r.status_code == 403


def test_non_org_admin_cannot_manage_grants_and_owner_cannot_redeem(
    app_role_engine: Engine, tmp_path: Path, support_world: dict[str, object]
) -> None:
    _ = support_world
    verifier, mint = make_authkit()
    client = _client(app_role_engine, tmp_path, verifier)

    acct_tok = mint(roles=["accountant"], sub="acct-a", organizations=[DEFAULT_ORG_ALIAS])
    assert (
        client.post(
            "/api/support/grants",
            json={"reason": "Should fail for accountant"},
            headers=_auth(acct_tok),
        ).status_code
        == 403
    )
    assert client.get("/api/support/grants", headers=_auth(acct_tok)).status_code == 403

    owner_tok = mint(roles=["org_admin"], sub=ADMIN_A_SUB, organizations=[DEFAULT_ORG_ALIAS])
    assert (
        client.post(
            "/api/support/redeem",
            json={"code": f"{DEFAULT_ORG_ALIAS}.anything"},
            headers=_auth(owner_tok),
        ).status_code
        == 403
    )


def test_read_only_grant_lifecycle_hard_gates_and_instant_revoke(
    app_role_engine: Engine, tmp_path: Path, support_world: dict[str, object]
) -> None:
    verifier, mint = make_authkit()
    client = _client(app_role_engine, tmp_path, verifier)
    emp_id = support_world["employee_id"]

    owner_tok = mint(roles=["org_admin"], sub=ADMIN_A_SUB, organizations=[DEFAULT_ORG_ALIAS])
    support_tok = mint(roles=[PLATFORM_SUPPORT], sub=SUPPORT_SUB, organizations=None)
    other_support_tok = mint(
        roles=[PLATFORM_SUPPORT], sub=OTHER_SUPPORT_SUB, organizations=None
    )

    # 1. Owner mints a read_only grant.
    created = client.post(
        "/api/support/grants",
        json={"scope": "read_only", "ttl_hours": 2, "reason": "Investigate Opera night audit"},
        headers=_auth(owner_tok),
    )
    assert created.status_code == 201, created.text
    body = created.json()
    grant_id = body["grant_id"]
    one_time_code = body["one_time_code"]
    assert one_time_code.startswith(f"{DEFAULT_ORG_ALIAS}.")
    assert body["scope"] == "read_only"

    # 2. Platform support redeems the one-time code ONCE.
    redeemed = client.post(
        "/api/support/redeem",
        json={"code": one_time_code},
        headers=_auth(support_tok),
    )
    assert redeemed.status_code == 200, redeemed.text
    session_data = redeemed.json()
    session_token = session_data["support_session_token"]
    assert session_token.startswith(f"{DEFAULT_ORG_ALIAS}.")
    assert session_data["grant_id"] == grant_id
    assert session_data["org_alias"] == DEFAULT_ORG_ALIAS
    assert session_data["scope"] == "read_only"
    assert session_data["reason"] == "Investigate Opera night audit"

    # 3. Second redemption of the same one-time code fails with 403!
    second = client.post(
        "/api/support/redeem",
        json={"code": one_time_code},
        headers=_auth(support_tok),
    )
    assert second.status_code == 403

    # 4. Token is bound to the redeeming platform_support principal only.
    assert (
        client.get(
            "/api/properties",
            headers=_auth(other_support_tok, **{SUPPORT_GRANT_HEADER: session_token}),
        ).status_code
        == 403
    )
    assert (
        client.get(
            "/api/properties",
            headers=_auth(owner_tok, **{SUPPORT_GRANT_HEADER: session_token}),
        ).status_code
        == 403
    )

    sup_headers = _auth(support_tok, **{SUPPORT_GRANT_HEADER: session_token})

    # 5. Allowed read paths inside Org A work cleanly.
    props = client.get("/api/properties", headers=sup_headers)
    assert props.status_code == 200, props.text
    assert [p["property_id"] for p in props.json()] == ["SUPA"]

    cfg = client.get("/api/properties/SUPA/config", headers=sup_headers)
    assert cfg.status_code == 200, cfg.text
    assert cfg.json()["property_id"] == "SUPA"

    # /api/sos passes auth + scope + RLS and sees SUPA's staged/fact data (no 403).
    sos = client.get("/api/sos?property=SUPA&date=2026-07-07", headers=sup_headers)
    assert sos.status_code != 403, sos.text
    assert "SUPA" in sos.text

    integ_read = client.get("/api/integrations", headers=sup_headers)
    assert integ_read.status_code == 200, integ_read.text

    # 6. Hard read-only gate blocks mutations (e.g. POST /api/properties).
    create_prop = client.post(
        "/api/properties",
        json={"property_id": "NEWP", "name": "Blocked Hotel", "pms_source": "OPERA"},
        headers=sup_headers,
    )
    assert create_prop.status_code == 403
    assert "read-only" in create_prop.json()["detail"].lower()

    # 7. Permanent exclusions: ADR-004 PII, payroll_admin, and support grant management.
    for method, path, kwargs in (
        ("GET", "/api/payroll/pii-public-key", {}),
        ("GET", f"/api/payroll/employees/{emp_id}/profile", {}),
        ("GET", f"/api/payroll/employees/{emp_id}/deposit-accounts", {}),
        ("GET", f"/api/employees/{emp_id}/compensation", {}),
        ("GET", "/api/payroll/runs?property=SUPA", {}),
        ("GET", "/api/integrations/accounting/authorize", {}),
        ("GET", "/api/support/grants", {}),
        (
            "POST",
            "/api/support/grants",
            {"json": {"scope": "read_write", "ttl_hours": 24, "reason": "Self-extend"}},
        ),
        ("POST", f"/api/support/grants/{grant_id}/revoke", {}),
    ):
        resp = client.request(method, path, headers=sup_headers, **kwargs)
        assert resp.status_code == 403, f"{method} {path} returned {resp.status_code}: {resp.text}"

    # 8. Owner revokes the grant -> next read IMMEDIATELY returns 403!
    revoked = client.post(
        f"/api/support/grants/{grant_id}/revoke",
        headers=_auth(owner_tok),
    )
    assert revoked.status_code == 200, revoked.text
    assert revoked.json()["status"] == "revoked"
    assert revoked.json()["grant_id"] == grant_id

    after_revoke = client.get("/api/properties", headers=sup_headers)
    assert after_revoke.status_code == 403

    # 9. Audit trail visible to owner includes created, redeemed, and revoked events.
    listing = client.get("/api/support/grants", headers=_auth(owner_tok))
    assert listing.status_code == 200, listing.text
    data = listing.json()
    assert len(data["grants"]) == 1
    assert data["grants"][0]["status"] == "revoked"
    assert data["grants"][0]["redeemed_by_username"] == SUPPORT_SUB
    actions = [ev["action"] for ev in data["audit_events"]]
    assert "support_grant_created" in actions
    assert "support_grant_redeemed" in actions
    assert "support_grant_revoked" in actions


def test_read_write_grant_still_enforces_permanent_sensitive_exclusions(
    app_role_engine: Engine, tmp_path: Path, support_world: dict[str, object]
) -> None:
    verifier, mint = make_authkit()
    client = _client(app_role_engine, tmp_path, verifier)
    emp_id = support_world["employee_id"]

    owner_tok = mint(roles=["org_admin"], sub=ADMIN_A_SUB, organizations=[DEFAULT_ORG_ALIAS])
    support_tok = mint(roles=[PLATFORM_SUPPORT], sub=SUPPORT_SUB, organizations=None)

    code = client.post(
        "/api/support/grants",
        json={"scope": "read_write", "ttl_hours": 1, "reason": "Fix property setup"},
        headers=_auth(owner_tok),
    ).json()["one_time_code"]

    session_token = client.post(
        "/api/support/redeem", json={"code": code}, headers=_auth(support_tok)
    ).json()["support_session_token"]
    sup_headers = _auth(support_tok, **{SUPPORT_GRANT_HEADER: session_token})

    # Normal write succeeds under read_write scope.
    created_prop = client.post(
        "/api/properties",
        json={"property_id": "SUPA2", "name": "Support Added Hotel", "pms_source": "OPERA"},
        headers=sup_headers,
    )
    assert created_prop.status_code == 201, created_prop.text

    # Permanent exclusions remain 403 even under read_write scope.
    for method, path, kwargs in (
        ("GET", "/api/payroll/pii-public-key", {}),
        ("PUT", f"/api/payroll/employees/{emp_id}/profile", {"json": {"ssn": "x"}}),
        ("POST", "/api/payroll/runs", {"json": {"property": "SUPA", "in_period": "2026-07-07"}}),
        ("PUT", "/api/integrations/demand_feed", {"json": {"provider": "delphi", "subscription_key": "k"}}),
        ("DELETE", "/api/integrations/demand_feed", {}),
        ("POST", "/api/support/grants", {"json": {"reason": "Self-mint"}}),
        ("GET", f"/api/employees/{emp_id}/compensation", {}),
    ):
        resp = client.request(method, path, headers=sup_headers, **kwargs)
        assert resp.status_code == 403, f"{method} {path} returned {resp.status_code}: {resp.text}"


def test_support_engineer_can_end_own_read_only_session(
    app_role_engine: Engine, tmp_path: Path, support_world: dict[str, object]
) -> None:
    _ = support_world
    verifier, mint = make_authkit()
    client = _client(app_role_engine, tmp_path, verifier)

    owner_tok = mint(roles=["org_admin"], sub=ADMIN_A_SUB, organizations=[DEFAULT_ORG_ALIAS])
    support_tok = mint(roles=[PLATFORM_SUPPORT], sub=SUPPORT_SUB, organizations=None)

    code = client.post(
        "/api/support/grants",
        json={"scope": "read_only", "ttl_hours": 1, "reason": "Quick diagnostic"},
        headers=_auth(owner_tok),
    ).json()["one_time_code"]
    session_token = client.post(
        "/api/support/redeem", json={"code": code}, headers=_auth(support_tok)
    ).json()["support_session_token"]
    sup_headers = _auth(support_tok, **{SUPPORT_GRANT_HEADER: session_token})

    # POST /api/support/end is allowed even for read_only grants.
    ended = client.post("/api/support/end", headers=sup_headers)
    assert ended.status_code == 200, ended.text
    assert ended.json() == {"ended": True}

    # Subsequent calls fail immediately.
    assert client.get("/api/properties", headers=sup_headers).status_code == 403

    # Audit trail records support_session_ended.
    listing = client.get("/api/support/grants", headers=_auth(owner_tok)).json()
    assert listing["grants"][0]["status"] == "revoked"
    actions = [ev["action"] for ev in listing["audit_events"]]
    assert "support_session_ended" in actions


def test_expired_grant_and_expired_session_rejected(
    app_role_engine: Engine,
    db_session: Session,
    tmp_path: Path,
    support_world: dict[str, object],
) -> None:
    _ = support_world
    verifier, mint = make_authkit()
    client = _client(app_role_engine, tmp_path, verifier)

    owner_tok = mint(roles=["org_admin"], sub=ADMIN_A_SUB, organizations=[DEFAULT_ORG_ALIAS])
    support_tok = mint(roles=[PLATFORM_SUPPORT], sub=SUPPORT_SUB, organizations=None)

    # Unredeemed expired grant cannot be redeemed.
    r1 = client.post(
        "/api/support/grants",
        json={"scope": "read_only", "ttl_hours": 1, "reason": "Will expire before redeem"},
        headers=_auth(owner_tok),
    ).json()
    g1 = db_session.execute(
        select(SupportAccessGrant).where(SupportAccessGrant.grant_id == r1["grant_id"])
    ).scalar_one()
    g1.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    db_session.commit()

    assert (
        client.post(
            "/api/support/redeem",
            json={"code": r1["one_time_code"]},
            headers=_auth(support_tok),
        ).status_code
        == 403
    )

    # Active session whose expires_at lapses is immediately refused.
    r2 = client.post(
        "/api/support/grants",
        json={"scope": "read_only", "ttl_hours": 1, "reason": "Will expire mid-session"},
        headers=_auth(owner_tok),
    ).json()
    session_token = client.post(
        "/api/support/redeem",
        json={"code": r2["one_time_code"]},
        headers=_auth(support_tok),
    ).json()["support_session_token"]
    sup_headers = _auth(support_tok, **{SUPPORT_GRANT_HEADER: session_token})
    assert client.get("/api/properties", headers=sup_headers).status_code == 200

    g2 = db_session.execute(
        select(SupportAccessGrant).where(SupportAccessGrant.grant_id == r2["grant_id"])
    ).scalar_one()
    g2.expires_at = datetime.now(UTC) - timedelta(seconds=5)
    db_session.commit()

    assert client.get("/api/properties", headers=sup_headers).status_code == 403

    listing = client.get("/api/support/grants", headers=_auth(owner_tok)).json()
    statuses = {g["grant_id"]: g["status"] for g in listing["grants"]}
    assert statuses[r1["grant_id"]] == "expired"
    assert statuses[r2["grant_id"]] == "expired"


def test_cross_org_rls_isolation_under_app_role(
    app_role_engine: Engine, tmp_path: Path, support_world: dict[str, object]
) -> None:
    """Org A's grant cannot see Org B's properties, and Org B cannot see/revoke Org A's grant."""
    _ = support_world
    verifier, mint = make_authkit()
    client = _client(app_role_engine, tmp_path, verifier)

    owner_a = mint(roles=["org_admin"], sub=ADMIN_A_SUB, organizations=[DEFAULT_ORG_ALIAS])
    owner_b = mint(roles=["org_admin"], sub=ADMIN_B_SUB, organizations=[RIVAL_ALIAS])
    support_tok = mint(roles=[PLATFORM_SUPPORT], sub=SUPPORT_SUB, organizations=None)

    created = client.post(
        "/api/support/grants",
        json={"scope": "read_only", "ttl_hours": 2, "reason": "Org A audit"},
        headers=_auth(owner_a),
    ).json()
    grant_a_id = created["grant_id"]
    session_token = client.post(
        "/api/support/redeem",
        json={"code": created["one_time_code"]},
        headers=_auth(support_tok),
    ).json()["support_session_token"]
    _, secret_part = session_token.split(".", 1)

    # Org A grant sees ONLY Org A properties, never Org B's SUPB.
    props = client.get(
        "/api/properties",
        headers=_auth(support_tok, **{SUPPORT_GRANT_HEADER: session_token}),
    )
    assert props.status_code == 200
    assert [p["property_id"] for p in props.json()] == ["SUPA"]

    # Attempting to read Org B's property via Org A's grant yields 404 (RLS empties SUPB).
    cross_sos = client.get(
        "/api/sos?property=SUPB&date=2026-07-07",
        headers=_auth(support_tok, **{SUPPORT_GRANT_HEADER: session_token}),
    )
    assert cross_sos.status_code == 404

    # Sending X-Active-Org for Org B with Org A's support token refuses 403.
    mismatch = client.get(
        "/api/properties",
        headers=_auth(
            support_tok,
            **{
                SUPPORT_GRANT_HEADER: session_token,
                ACTIVE_ORG_HEADER: RIVAL_ALIAS,
            },
        ),
    )
    assert mismatch.status_code == 403

    # Re-prefixing Org A's secret with Org B's alias fails 403 (FORCE RLS hides Org A's grant).
    forged = client.get(
        "/api/properties",
        headers=_auth(
            support_tok,
            **{SUPPORT_GRANT_HEADER: f"{RIVAL_ALIAS}.{secret_part}"},
        ),
    )
    assert forged.status_code == 403

    # Org B owner cannot see or revoke Org A's grant (FORCE RLS).
    b_list = client.get("/api/support/grants", headers=_auth(owner_b))
    assert b_list.status_code == 200
    assert b_list.json()["grants"] == []
    assert b_list.json()["audit_events"] == []

    b_revoke = client.post(
        f"/api/support/grants/{grant_a_id}/revoke",
        headers=_auth(owner_b),
    )
    assert b_revoke.status_code == 404


def test_pii_prefix_helper_blocks_any_pii_or_sensitive_path() -> None:
    """Direct unit pin on `_is_support_blocked_surface` covering `/api/pii` and writes."""
    from usali.auth import _is_support_blocked_surface

    assert _is_support_blocked_surface("GET", "/api/pii")
    assert _is_support_blocked_surface("GET", "/api/pii/vault")
    assert _is_support_blocked_surface("POST", "/api/pii/seal")
    assert _is_support_blocked_surface("GET", "/api/payroll/pii-public-key")
    assert _is_support_blocked_surface("GET", "/api/payroll/employees/1/profile")
    assert _is_support_blocked_surface("POST", "/api/payroll/runs")
    assert _is_support_blocked_surface("PUT", "/api/integrations/accounting")
    assert _is_support_blocked_surface("DELETE", "/api/integrations/demand_feed")
    assert _is_support_blocked_surface("GET", "/api/integrations/accounting/authorize")
    assert _is_support_blocked_surface("GET", "/api/support/grants")
    assert _is_support_blocked_surface("POST", "/api/support/grants")
    assert _is_support_blocked_surface("POST", "/api/support/grants/1/revoke")
    assert not _is_support_blocked_surface("GET", "/api/integrations")
    assert not _is_support_blocked_surface("GET", "/api/properties")
    assert not _is_support_blocked_surface("POST", "/api/support/end")

