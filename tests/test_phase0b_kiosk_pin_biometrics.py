"""Phase 0B tests: photo-free PIN kiosk, per-property biometric controls,
international jurisdiction postures, opt-out cleanup, per-property photo
retention purge, and multi-org kiosk RLS isolation."""

from __future__ import annotations

import hashlib
import io
import os
from datetime import UTC, date, datetime, timedelta

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from testcontainers.postgres import PostgresContainer

from tests.authkit import DEFAULT_ORG_ALIAS, make_authkit
from tests.employees import make_employee, place
from tests.grants import grant_role
from tests.orgwall import app_role_url, ensure_app_role, ensure_provisioner_role
from usali.auth import ACTIVE_ORG_HEADER
from usali.biometric_rules import (
    BiometricProhibitedError,
    UnknownBiometricJurisdiction,
    biometric_posture_for,
    biometric_rules_for,
)
from usali.db import make_engine, make_session_factory
from usali.face_match import embedding_to_bytes
from usali.kiosk import hash_device_token, hash_kiosk_pin, verify_kiosk_pin
from usali.models import (
    AuditEvent,
    Department,
    EmployeeAssignment,
    EmployeeFaceTemplate,
    KioskDevice,
    Organization,
    Property,
    Punch,
    Timecard,
)
from usali.photo_store import InMemoryPhotoStore
from usali.server import create_app
from usali.tenancy import RLS_KIOSK_TOKEN_VAR, resolve_kiosk_device_org
from usali.timecards import assemble_timecard, purge_approved_photos

_JPEG = b"\xff\xd8\xff\xe0" + b"fake-jpeg-payload" * 10
_VEC = [1.0, 0.0, 0.0, 0.0]
_ANCHOR = date(2026, 1, 5)


class _FakeEngine:
    model_version = "fake-embedder-v1"

    def __init__(self, vec: list[float] | None = None) -> None:
        self.vec = list(_VEC) if vec is None else vec

    def embed_largest_face(self, image_bytes: bytes) -> list[float] | None:
        return self.vec


def _make_client(
    engine,
    tmp_path,
    verifier=None,
    *,
    store: InMemoryPhotoStore | None = None,
    face_engine: _FakeEngine | None = None,
) -> TestClient:
    if verifier is None:
        verifier, _ = make_authkit()
    app = create_app(
        inbox_dir=tmp_path / "inbox",
        processed_dir=tmp_path / "processed",
        failed_dir=tmp_path / "failed",
        session_factory=make_session_factory(engine),
        token_verifier=verifier,
        photo_store=store or InMemoryPhotoStore(),
        face_engine_factory=lambda: face_engine or _FakeEngine(),
    )
    return TestClient(app)


# =============================================================================
# 1. Biometric rules & jurisdiction postures
# =============================================================================


@pytest.mark.parametrize(
    "juris",
    [
        "GB",
        "GB-ENG",
        "GB-ENGLAND-2026",
        "IE",
        "DE",
        "DE-BY",
        "AT",
        "CH",
        "FR",
        "FR-IDF",
        "ES",
        "IT",
        "NZ",
    ],
)
def test_prohibited_jurisdictions_raise_biometric_prohibited_error(juris: str):
    with pytest.raises(BiometricProhibitedError):
        biometric_rules_for(juris)

    posture = biometric_posture_for(juris)
    assert posture["status"] == "prohibited"
    assert posture["requires_written_release"] is False
    assert posture["requires_cai_declaration_days"] == 0
    assert posture["citation"]


def test_australia_and_quebec_opt_in_rules_and_bare_ca_unknown():
    for au in ("AU", "AU-NSW", "AU-VIC"):
        rules = biometric_rules_for(au)
        assert rules.prohibited is False
        assert rules.requires_written_release is True
        assert rules.requires_cai_declaration_days == 0
        assert "Superior Wood" in rules.citation
        posture = biometric_posture_for(au)
        assert posture["status"] == "allowed"
        assert posture["requires_written_release"] is True

    qc = biometric_rules_for("CA-QC")
    assert qc.prohibited is False
    assert qc.requires_written_release is True
    assert qc.requires_cai_declaration_days == 60
    assert "CAI" in qc.citation
    qc_posture = biometric_posture_for("CA-QC")
    assert qc_posture["status"] == "allowed"
    assert qc_posture["requires_written_release"] is True
    assert qc_posture["requires_cai_declaration_days"] == 60

    # Bare CA and non-Quebec Canadian provinces stay unknown (fail-closed)
    for unknown in ("CA", "CA-ON", "US", "US-TX", "US-FEDERAL", ""):
        with pytest.raises(UnknownBiometricJurisdiction):
            biometric_rules_for(unknown)
        assert biometric_posture_for(unknown)["status"] == "unknown"
    assert biometric_posture_for(None)["status"] == "unknown"


# =============================================================================
# 2. PIN hashing unit tests & PIN management endpoints
# =============================================================================


def test_hash_and_verify_kiosk_pin():
    h1 = hash_kiosk_pin("1234")
    h2 = hash_kiosk_pin("1234")
    assert h1 != h2  # salted
    assert h1.startswith("pbkdf2_sha256$")
    assert len(h1) <= 128
    assert verify_kiosk_pin("1234", h1) is True
    assert verify_kiosk_pin("1235", h1) is False
    assert verify_kiosk_pin("", h1) is False
    assert verify_kiosk_pin("1234", "malformed") is False

    h6 = hash_kiosk_pin("042918")
    assert verify_kiosk_pin("042918", h6) is True

    for bad in ("", "123", "1234567", "12ab", " 1234 "):
        with pytest.raises(ValueError):
            hash_kiosk_pin(bad)


def test_pin_management_and_photo_free_pin_punch(db_engine, db_session, tmp_path, monkeypatch):
    monkeypatch.setenv("USALI_BIOMETRIC_MATCHING_ENABLED", "true")
    db_session.add(Organization(org_id=1, kc_org_alias=DEFAULT_ORG_ALIAS, name="Euro Group"))
    db_session.add(
        Property(
            property_id="BER1",
            org_id=1,
            name="Berlin Mitte Hotel",
            pms_source="OPERA",
            country_code="DE",
            currency="EUR",
            locale="de-DE",
            timezone="Europe/Berlin",
            wage_jurisdiction="DE",
            kiosk_auth_mode="pin",
            punch_photo_retention_days=0,
        )
    )
    db_session.add(
        Property(
            property_id="MUN1",
            org_id=1,
            name="Munich Hotel",
            pms_source="OPERA",
            country_code="DE",
            currency="EUR",
            locale="de-DE",
            timezone="Europe/Berlin",
            wage_jurisdiction="DE",
            kiosk_auth_mode="badge_nfc",
            punch_photo_retention_days=0,
        )
    )
    db_session.flush()
    emp = make_employee(db_session, property_id="BER1", full_name="Lukas Weber", pay_type="hourly")
    emp_badge = make_employee(
        db_session, property_id="MUN1", full_name="Anna Bauer", pay_type="hourly"
    )
    tok_pin = "pin-device-secret-token"
    tok_badge = "badge-device-secret-token"
    db_session.add_all(
        [
            KioskDevice(
                property_id="BER1",
                name="Berlin iPad",
                token_hash=hash_device_token(tok_pin),
                enrolled_by="adm",
            ),
            KioskDevice(
                property_id="MUN1",
                name="Munich Badge Reader",
                token_hash=hash_device_token(tok_badge),
                enrolled_by="adm",
            ),
        ]
    )
    db_session.commit()
    grant_role(db_session, "org_admin", sub="adm-1")
    grant_role(db_session, "property_gm", sub="gm-mun", property_id="MUN1")

    verifier, mint = make_authkit()
    store = InMemoryPhotoStore()
    c = _make_client(db_engine, tmp_path, verifier, store=store)
    adm_hdr = {"Authorization": f"Bearer {mint(roles=['org_admin'], sub='adm-1')}"}
    gm_mun_hdr = {
        "Authorization": f"Bearer {mint(roles=['property_gm'], sub='gm-mun', scopes=[{'property_id': 'MUN1', 'department_id': None}])}"
    }

    # Kiosk config in PIN mode never enables matching or requires photo, even with global flag true
    cfg = c.get("/api/kiosk/config", headers={"X-Kiosk-Token": tok_pin})
    assert cfg.status_code == 200
    assert cfg.json() == {
        "matching_enabled": False,
        "kiosk_auth_mode": "pin",
        "require_photo": False,
        "require_pin": True,
        "property_locale": "de-DE",
    }

    # Punch before PIN configured -> 409
    r_unset = c.post(
        "/api/kiosk/punch",
        data={"employee_id": str(emp.employee_id), "punch_type": "clock_in", "pin": "1234"},
        headers={"X-Kiosk-Token": tok_pin},
    )
    assert r_unset.status_code == 409
    assert "not configured" in r_unset.json()["detail"]

    # Out-of-scope GM cannot set BER1 employee's PIN -> 403
    assert (
        c.put(
            f"/api/employees/{emp.employee_id}/kiosk-pin",
            json={"pin": "2468"},
            headers=gm_mun_hdr,
        ).status_code
        == 403
    )

    # Invalid PIN rejected with 422
    assert (
        c.put(
            f"/api/employees/{emp.employee_id}/kiosk-pin",
            json={"pin": "12"},
            headers=adm_hdr,
        ).status_code
        == 422
    )

    # Set PIN -> 200 and visible as has_kiosk_pin=True
    r_set = c.put(
        f"/api/employees/{emp.employee_id}/kiosk-pin",
        json={"pin": "2468"},
        headers=adm_hdr,
    )
    assert r_set.status_code == 200
    assert r_set.json() == {"employee_id": emp.employee_id, "has_kiosk_pin": True}

    roster = c.get("/api/employees", headers=adm_hdr).json()
    lukas_row = next(e for e in roster if e["employee_id"] == emp.employee_id)
    assert lukas_row["has_kiosk_pin"] is True

    # Missing or wrong PIN -> 401
    assert (
        c.post(
            "/api/kiosk/punch",
            data={"employee_id": str(emp.employee_id), "punch_type": "clock_in"},
            headers={"X-Kiosk-Token": tok_pin},
        ).status_code
        == 401
    )
    assert (
        c.post(
            "/api/kiosk/punch",
            data={"employee_id": str(emp.employee_id), "punch_type": "clock_in", "pin": "9999"},
            headers={"X-Kiosk-Token": tok_pin},
        ).status_code
        == 401
    )

    # Valid PIN, NO photo -> 201, photo_key is None, store untouched
    r_ok = c.post(
        "/api/kiosk/punch",
        data={"employee_id": str(emp.employee_id), "punch_type": "clock_in", "pin": "2468"},
        headers={"X-Kiosk-Token": tok_pin},
    )
    assert r_ok.status_code == 201, r_ok.text
    assert store.keys() == set()
    db_session.expire_all()
    punch = db_session.execute(
        select(Punch).where(Punch.employee_id == emp.employee_id)
    ).scalar_one()
    assert punch.photo_key is None
    assert punch.match_state is None
    assert punch.match_score is None

    # Clear PIN -> 204 and punch returns 409 again
    r_del = c.delete(f"/api/employees/{emp.employee_id}/kiosk-pin", headers=adm_hdr)
    assert r_del.status_code == 204
    assert (
        c.post(
            "/api/kiosk/punch",
            data={"employee_id": str(emp.employee_id), "punch_type": "clock_out", "pin": "2468"},
            headers={"X-Kiosk-Token": tok_pin},
        ).status_code
        == 409
    )

    # badge_nfc mode allows photo-free punch without PIN
    r_badge = c.post(
        "/api/kiosk/punch",
        data={"employee_id": str(emp_badge.employee_id), "punch_type": "clock_in"},
        headers={"X-Kiosk-Token": tok_badge},
    )
    assert r_badge.status_code == 201, r_badge.text
    assert store.keys() == set()


# =============================================================================
# 3. Multi-org kiosk RLS isolation (under FORCE RLS on usali_app)
# =============================================================================


def test_multi_org_kiosk_rls_isolation_on_app_role(db_url, db_session, tmp_path):
    """Org 2's kiosk device resolves org 2 via `kiosk_token_lookup` on the
    non-owner RLS-bound `usali_app` role, reads only Org 2's roster, punches
    cleanly into Org 2, and is completely isolated from Org 1."""
    db_session.add_all(
        [
            Organization(org_id=1, kc_org_alias=DEFAULT_ORG_ALIAS, name="Founding Org"),
            Organization(org_id=2, kc_org_alias="rival-uk", name="Rival UK Hotels"),
        ]
    )
    db_session.flush()
    db_session.add_all(
        [
            Property(
                property_id="ORG1_US",
                org_id=1,
                name="Org1 California",
                pms_source="OPERA",
                wage_jurisdiction="US-CA",
                kiosk_auth_mode="pin",
                punch_photo_retention_days=0,
            ),
            Property(
                property_id="ORG2_UK",
                org_id=2,
                name="Org2 London",
                pms_source="OPERA",
                country_code="GB",
                currency="GBP",
                locale="en-GB",
                timezone="Europe/London",
                wage_jurisdiction="GB",
                kiosk_auth_mode="pin",
                punch_photo_retention_days=0,
            ),
        ]
    )
    db_session.flush()
    emp1 = make_employee(
        db_session,
        property_id="ORG1_US",
        org_id=1,
        full_name="Org1 Alice",
        pay_type="hourly",
        kiosk_pin_hash=hash_kiosk_pin("1111"),
    )
    emp2 = make_employee(
        db_session,
        property_id="ORG2_UK",
        org_id=2,
        place_primary=False,
        full_name="Org2 Oliver",
        pay_type="hourly",
        kiosk_pin_hash=hash_kiosk_pin("2222"),
    )
    db_session.add(
        EmployeeAssignment(
            org_id=2,
            employee_id=emp2.employee_id,
            property_id="ORG2_UK",
            is_primary=True,
            status="active",
            effective_from=date(2026, 1, 1),
        )
    )
    tok1 = "org1-device-token-abc"
    tok2 = "org2-device-token-xyz"
    db_session.add_all(
        [
            KioskDevice(
                org_id=1,
                property_id="ORG1_US",
                name="Org1 Tablet",
                token_hash=hash_device_token(tok1),
                enrolled_by="adm1",
            ),
            KioskDevice(
                org_id=2,
                property_id="ORG2_UK",
                name="Org2 Tablet",
                token_hash=hash_device_token(tok2),
                enrolled_by="adm2",
            ),
        ]
    )
    db_session.commit()

    app_engine = make_engine(app_role_url(db_url))
    try:
        # 1. Direct RLS proof on usali_app: unset variable -> 0 rows; resolve_kiosk_device_org sees exact org
        with app_engine.connect() as conn:
            assert conn.execute(text("SELECT count(*) FROM kiosk_device")).scalar() == 0
        factory = make_session_factory(app_engine)
        with factory() as s:
            assert resolve_kiosk_device_org(s, hash_device_token(tok1)) == 1
            assert resolve_kiosk_device_org(s, hash_device_token(tok2)) == 2
            assert resolve_kiosk_device_org(s, hash_device_token("unknown-tok")) is None
            # Variable did not leak after rollback
            assert (
                s.execute(
                    text("SELECT NULLIF(current_setting(:v, true), '')"),
                    {"v": RLS_KIOSK_TOKEN_VAR},
                ).scalar()
                is None
            )

        # 2. Full HTTP stack on usali_app
        verifier, _ = make_authkit()
        c = _make_client(app_engine, tmp_path, verifier)

        # Org 2 device sees ONLY Org 2's roster
        r_roster = c.get("/api/kiosk/employees", headers={"X-Kiosk-Token": tok2})
        assert r_roster.status_code == 200, r_roster.text
        assert [row["full_name"] for row in r_roster.json()] == ["Org2 Oliver"]

        # Org 2 device punches Org 2 employee cleanly -> 201
        r_punch = c.post(
            "/api/kiosk/punch",
            data={
                "employee_id": str(emp2.employee_id),
                "punch_type": "clock_in",
                "pin": "2222",
            },
            headers={"X-Kiosk-Token": tok2},
        )
        assert r_punch.status_code == 201, r_punch.text

        # Org 2 device CANNOT punch Org 1 employee -> 403
        r_cross = c.post(
            "/api/kiosk/punch",
            data={
                "employee_id": str(emp1.employee_id),
                "punch_type": "clock_in",
                "pin": "1111",
            },
            headers={"X-Kiosk-Token": tok2},
        )
        assert r_cross.status_code == 403

        # Org 1 device sees ONLY Org 1's roster and cannot punch Org 2's employee
        r_roster1 = c.get("/api/kiosk/employees", headers={"X-Kiosk-Token": tok1})
        assert [row["full_name"] for row in r_roster1.json()] == ["Org1 Alice"]
        assert (
            c.post(
                "/api/kiosk/punch",
                data={
                    "employee_id": str(emp2.employee_id),
                    "punch_type": "clock_in",
                    "pin": "2222",
                },
                headers={"X-Kiosk-Token": tok1},
            ).status_code
            == 403
        )

        # Verify persisted rows landed strictly in Org 2
        db_session.expire_all()
        punches = db_session.execute(select(Punch)).scalars().all()
        assert len(punches) == 1
        assert punches[0].org_id == 2
        assert punches[0].employee_id == emp2.employee_id
        cards = db_session.execute(select(Timecard)).scalars().all()
        assert len(cards) == 1
        assert cards[0].org_id == 2
    finally:
        app_engine.dispose()


# =============================================================================
# 4. Per-property biometric controls & legal refusal (POST / PATCH / config)
# =============================================================================


def test_property_config_legal_refusals_and_posture(db_engine, db_session, tmp_path):
    db_session.add(Organization(org_id=1, kc_org_alias=DEFAULT_ORG_ALIAS, name="Global Group"))
    db_session.commit()
    grant_role(db_session, "org_admin", sub="adm-1")

    verifier, mint = make_authkit()
    c = _make_client(db_engine, tmp_path, verifier)
    h = {
        "Authorization": f"Bearer {mint(roles=['org_admin'], sub='adm-1')}",
        ACTIVE_ORG_HEADER: DEFAULT_ORG_ALIAS,
    }

    # Prohibited jurisdictions refused on POST when enabling biometrics or biometric_opt_in
    for code, juris in (("UK1", "GB"), ("DE1", "DE"), ("NZ1", "NZ")):
        r_bad_flag = c.post(
            "/api/properties",
            json={
                "property_id": code,
                "name": f"Hotel {code}",
                "pms_source": "OPERA",
                "country_code": juris,
                "wage_jurisdiction": juris,
                "kiosk_auth_mode": "photo_audit",
                "biometric_enabled": True,
            },
            headers=h,
        )
        assert r_bad_flag.status_code == 422, r_bad_flag.text
        r_bad_mode = c.post(
            "/api/properties",
            json={
                "property_id": code,
                "name": f"Hotel {code}",
                "pms_source": "OPERA",
                "country_code": juris,
                "wage_jurisdiction": juris,
                "kiosk_auth_mode": "biometric_opt_in",
            },
            headers=h,
        )
        assert r_bad_mode.status_code == 422, r_bad_mode.text

    # Combining biometric_enabled=True with pin/badge_nfc is refused on POST
    assert (
        c.post(
            "/api/properties",
            json={
                "property_id": "CA1",
                "name": "California Pin",
                "pms_source": "OPERA",
                "country_code": "US",
                "wage_jurisdiction": "US-CA",
                "kiosk_auth_mode": "pin",
                "biometric_enabled": True,
            },
            headers=h,
        ).status_code
        == 422
    )

    # Create UK property with defaults -> kiosk_auth_mode='pin', retention=0
    r_uk = c.post(
        "/api/properties",
        json={
            "property_id": "LON1",
            "name": "London Hotel",
            "pms_source": "OPERA",
            "country_code": "GB",
            "currency": "GBP",
            "locale": "en-GB",
            "timezone": "Europe/London",
            "wage_jurisdiction": "GB",
        },
        headers=h,
    )
    assert r_uk.status_code == 201, r_uk.text
    assert r_uk.json()["kiosk_auth_mode"] == "pin"
    assert r_uk.json()["punch_photo_retention_days"] == 0

    # Config exposes prohibited biometric_posture
    cfg_uk = c.get("/api/properties/LON1/config", headers=h).json()
    assert cfg_uk["biometric_posture"]["status"] == "prohibited"
    assert "Serco" in cfg_uk["biometric_posture"]["citation"]

    # PATCH enabling biometrics on UK property -> 422
    assert (
        c.patch(
            "/api/properties/LON1",
            json={"kiosk_auth_mode": "biometric_opt_in", "biometric_enabled": True},
            headers=h,
        ).status_code
        == 422
    )

    # Create CA-QC property and PATCH biometric_opt_in + CAI date -> 200
    r_qc = c.post(
        "/api/properties",
        json={
            "property_id": "MTL1",
            "name": "Montreal Hotel",
            "pms_source": "OPERA",
            "country_code": "CA",
            "currency": "CAD",
            "locale": "fr-CA",
            "timezone": "America/Toronto",
            "wage_jurisdiction": "CA-QC",
        },
        headers=h,
    )
    assert r_qc.status_code == 201
    r_qc_patch = c.patch(
        "/api/properties/MTL1",
        json={
            "kiosk_auth_mode": "biometric_opt_in",
            "biometric_enabled": True,
            "biometric_notice_version": "qc-law25-v1",
            "biometric_cai_declaration_date": "2026-01-01",
            "punch_photo_retention_days": 30,
        },
        headers=h,
    )
    assert r_qc_patch.status_code == 200, r_qc_patch.text
    assert r_qc_patch.json()["biometric_notice_version"] == "qc-law25-v1"
    assert r_qc_patch.json()["biometric_cai_declaration_date"] == "2026-01-01"
    assert r_qc_patch.json()["punch_photo_retention_days"] == 30

    # Switching back to pin while leaving biometric_enabled=True -> 422
    assert (
        c.patch(
            "/api/properties/MTL1",
            json={"kiosk_auth_mode": "pin"},
            headers=h,
        ).status_code
        == 422
    )
    # Switching to pin WITH biometric_enabled=False -> 200
    assert (
        c.patch(
            "/api/properties/MTL1",
            json={"kiosk_auth_mode": "pin", "biometric_enabled": False},
            headers=h,
        ).status_code
        == 200
    )


# =============================================================================
# 5. Enrollment gates: AU written release, CA-QC 60-day CAI, GB prohibited
# =============================================================================


def test_au_written_release_and_quebec_cai_60_day_gates(
    db_engine, db_session, tmp_path, monkeypatch
):
    # Global flag OFF: per-property biometric_opt_in + biometric_enabled=True still works!
    monkeypatch.setenv("USALI_BIOMETRIC_MATCHING_ENABLED", "false")
    monkeypatch.setenv("USALI_BIOMETRIC_NOTICE_VERSION", "global-fallback-v1")

    db_session.add(Organization(org_id=1, kc_org_alias=DEFAULT_ORG_ALIAS, name="Intl Org"))
    db_session.add_all(
        [
            Property(
                property_id="SYD1",
                org_id=1,
                name="Sydney Harbour",
                pms_source="OPERA",
                country_code="AU",
                currency="AUD",
                locale="en-AU",
                timezone="Australia/Sydney",
                wage_jurisdiction="AU-NSW",
                kiosk_auth_mode="biometric_opt_in",
                biometric_enabled=True,
                biometric_notice_version="au-privacy-v2",
            ),
            Property(
                property_id="MTL1",
                org_id=1,
                name="Montreal Old Port",
                pms_source="OPERA",
                country_code="CA",
                currency="CAD",
                locale="fr-CA",
                timezone="America/Toronto",
                wage_jurisdiction="CA-QC",
                kiosk_auth_mode="biometric_opt_in",
                biometric_enabled=True,
                biometric_cai_declaration_date=None,
            ),
            Property(
                property_id="LON1",
                org_id=1,
                name="London Soho",
                pms_source="OPERA",
                country_code="GB",
                currency="GBP",
                locale="en-GB",
                timezone="Europe/London",
                wage_jurisdiction="GB",
                kiosk_auth_mode="photo_audit",
                biometric_enabled=True,
            ),
        ]
    )
    db_session.flush()
    au_emp = make_employee(db_session, property_id="SYD1", full_name="Mia Clark", pay_type="hourly")
    qc_emp = make_employee(db_session, property_id="MTL1", full_name="Jean Tremblay", pay_type="hourly")
    uk_emp = make_employee(db_session, property_id="LON1", full_name="Harry Smith", pay_type="hourly")
    qc_tok = "qc-kiosk-token"
    db_session.add(
        KioskDevice(
            property_id="MTL1",
            name="MTL iPad",
            token_hash=hash_device_token(qc_tok),
            enrolled_by="adm",
        )
    )
    db_session.commit()
    grant_role(db_session, "org_admin", sub="adm-1")

    verifier, mint = make_authkit()
    c = _make_client(db_engine, tmp_path, verifier)
    hdr = {"Authorization": f"Bearer {mint(roles=['org_admin'], sub='adm-1')}"}

    # UK prohibited -> 422
    r_uk = c.post(
        f"/api/employees/{uk_emp.employee_id}/face-template",
        files={"photo": ("face.jpg", io.BytesIO(_JPEG), "image/jpeg")},
        headers=hdr,
    )
    assert r_uk.status_code == 422
    assert "prohibited" in r_uk.json()["detail"].lower()

    # AU without written_release_signed_on -> 422
    r_au_no_rel = c.post(
        f"/api/employees/{au_emp.employee_id}/face-template",
        files={"photo": ("face.jpg", io.BytesIO(_JPEG), "image/jpeg")},
        headers=hdr,
    )
    assert r_au_no_rel.status_code == 422
    assert "written release" in r_au_no_rel.json()["detail"].lower()

    # AU with written_release_signed_on -> 201 and property-level notice overrides settings
    r_au_ok = c.post(
        f"/api/employees/{au_emp.employee_id}/face-template",
        files={"photo": ("face.jpg", io.BytesIO(_JPEG), "image/jpeg")},
        data={"written_release_signed_on": "2026-07-01"},
        headers=hdr,
    )
    assert r_au_ok.status_code == 201, r_au_ok.text
    assert r_au_ok.json()["notice_version"] == "au-privacy-v2"
    assert r_au_ok.json()["written_release_signed_on"] == "2026-07-01"
    db_session.expire_all()
    au_tpl = db_session.execute(
        select(EmployeeFaceTemplate).where(EmployeeFaceTemplate.employee_id == au_emp.employee_id)
    ).scalar_one()
    assert au_tpl.written_release_signed_on == date(2026, 7, 1)

    # CA-QC without CAI date -> 422 & kiosk matching_enabled is False
    assert (
        c.get("/api/kiosk/config", headers={"X-Kiosk-Token": qc_tok}).json()["matching_enabled"]
        is False
    )
    r_qc_no_cai = c.post(
        f"/api/employees/{qc_emp.employee_id}/face-template",
        files={"photo": ("face.jpg", io.BytesIO(_JPEG), "image/jpeg")},
        data={"written_release_signed_on": "2026-07-01"},
        headers=hdr,
    )
    assert r_qc_no_cai.status_code == 422
    assert "CAI" in r_qc_no_cai.json()["detail"]

    # CA-QC with CAI date only 30 days ago (< 60 days) -> still 422 & matching_enabled False
    mtl = db_session.get_one(Property, "MTL1")
    mtl.biometric_cai_declaration_date = date.today() - timedelta(days=30)
    db_session.commit()
    assert (
        c.get("/api/kiosk/config", headers={"X-Kiosk-Token": qc_tok}).json()["matching_enabled"]
        is False
    )
    assert (
        c.post(
            f"/api/employees/{qc_emp.employee_id}/face-template",
            files={"photo": ("face.jpg", io.BytesIO(_JPEG), "image/jpeg")},
            data={"written_release_signed_on": "2026-07-01"},
            headers=hdr,
        ).status_code
        == 422
    )

    # CA-QC with CAI date 61 days ago -> 201 & matching_enabled True (falls back to settings notice)
    mtl.biometric_cai_declaration_date = date.today() - timedelta(days=61)
    db_session.commit()
    assert (
        c.get("/api/kiosk/config", headers={"X-Kiosk-Token": qc_tok}).json()["matching_enabled"]
        is True
    )
    r_qc_ok = c.post(
        f"/api/employees/{qc_emp.employee_id}/face-template",
        files={"photo": ("face.jpg", io.BytesIO(_JPEG), "image/jpeg")},
        data={"written_release_signed_on": "2026-07-01"},
        headers=hdr,
    )
    assert r_qc_ok.status_code == 201, r_qc_ok.text
    assert r_qc_ok.json()["notice_version"] == "global-fallback-v1"


# =============================================================================
# 6. Biometric opt-out: auto-deletion, enrollment block, clean punch, identify skip
# =============================================================================


def test_biometric_opt_out_deletes_template_and_skips_matching(
    db_engine, db_session, tmp_path, monkeypatch
):
    monkeypatch.setenv("USALI_BIOMETRIC_MATCHING_ENABLED", "true")
    db_session.add(Organization(org_id=1, kc_org_alias=DEFAULT_ORG_ALIAS, name="CA Org"))
    db_session.add(
        Property(
            property_id="HISJ",
            org_id=1,
            name="HISJ",
            pms_source="OPERA",
            wage_jurisdiction="US-CA",
            kiosk_auth_mode="photo_audit",
        )
    )
    db_session.flush()
    dept = Department(property_id="HISJ", name="Front Desk")
    db_session.add(dept)
    db_session.flush()
    emp = make_employee(
        db_session,
        property_id="HISJ",
        department_id=dept.department_id,
        full_name="Dana Optout",
        pay_type="hourly",
    )
    kiosk_tok = "hisj-kiosk-tok"
    db_session.add(
        KioskDevice(
            property_id="HISJ",
            name="Lobby iPad",
            token_hash=hash_device_token(kiosk_tok),
            enrolled_by="adm",
        )
    )
    db_session.commit()
    grant_role(db_session, "org_admin", sub="adm-1")

    verifier, mint = make_authkit()
    store = InMemoryPhotoStore()
    c = _make_client(db_engine, tmp_path, verifier, store=store, face_engine=_FakeEngine(_VEC))
    hdr = {"Authorization": f"Bearer {mint(roles=['org_admin'], sub='adm-1')}"}

    # Enroll face template first
    r_enr = c.post(
        f"/api/employees/{emp.employee_id}/face-template",
        files={"photo": ("face.jpg", io.BytesIO(_JPEG), "image/jpeg")},
        headers=hdr,
    )
    assert r_enr.status_code == 201
    assert f"org/1/face-reference/{emp.employee_id}.jpg" in store.keys()

    # Explicit null biometric_opt_out rejected with 422; bad preferred_locale rejected with 422
    assert (
        c.patch(
            f"/api/employees/{emp.employee_id}",
            json={"biometric_opt_out": None},
            headers=hdr,
        ).status_code
        == 422
    )
    assert (
        c.patch(
            f"/api/employees/{emp.employee_id}",
            json={"preferred_locale": "not a valid locale!"},
            headers=hdr,
        ).status_code
        == 422
    )

    # Flip biometric_opt_out=True & set preferred_locale -> deletes template + ref photo + audits
    r_patch = c.patch(
        f"/api/employees/{emp.employee_id}",
        json={"biometric_opt_out": True, "preferred_locale": "es-MX"},
        headers=hdr,
    )
    assert r_patch.status_code == 200, r_patch.text
    assert r_patch.json()["biometric_opt_out"] is True
    assert r_patch.json()["preferred_locale"] == "es-MX"

    db_session.expire_all()
    assert db_session.execute(select(EmployeeFaceTemplate)).first() is None
    assert f"org/1/face-reference/{emp.employee_id}.jpg" not in store.keys()
    audit_actions = set(db_session.execute(select(AuditEvent.action)).scalars().all())
    assert "employee_biometric_opt_out" in audit_actions
    assert "face_template_deleted" in audit_actions

    # Re-enrollment refused with 409
    assert (
        c.post(
            f"/api/employees/{emp.employee_id}/face-template",
            files={"photo": ("face.jpg", io.BytesIO(_JPEG), "image/jpeg")},
            headers=hdr,
        ).status_code
        == 409
    )

    # Missing photo in photo_audit mode still refused with 422
    assert (
        c.post(
            "/api/kiosk/punch",
            data={"employee_id": str(emp.employee_id), "punch_type": "clock_in"},
            headers={"X-Kiosk-Token": kiosk_tok},
        ).status_code
        == 422
    )

    # Punch with photo succeeds and records match_state=None (NOT no_template!)
    r_punch = c.post(
        "/api/kiosk/punch",
        data={"employee_id": str(emp.employee_id), "punch_type": "clock_in"},
        files={"photo": ("p.jpg", io.BytesIO(_JPEG), "image/jpeg")},
        headers={"X-Kiosk-Token": kiosk_tok},
    )
    assert r_punch.status_code == 201, r_punch.text
    db_session.expire_all()
    p = db_session.execute(select(Punch).where(Punch.employee_id == emp.employee_id)).scalar_one()
    assert p.match_state is None
    assert p.match_score is None

    # Even if a template row somehow existed directly in DB, /identify excludes biometric_opt_out=True
    db_session.add(
        EmployeeFaceTemplate(
            org_id=1,
            employee_id=emp.employee_id,
            embedding=embedding_to_bytes(_VEC),
            model_version="fake-embedder-v1",
            created_by="seed",
        )
    )
    db_session.commit()
    r_id = c.post(
        "/api/kiosk/identify",
        files={"photo": ("probe.jpg", io.BytesIO(_JPEG), "image/jpeg")},
        headers={"X-Kiosk-Token": kiosk_tok},
    )
    assert r_id.status_code == 200
    assert r_id.json()["state"] == "no_match"


# =============================================================================
# 7. Per-property photo retention purge (0-day & mixed-retention cards)
# =============================================================================


def test_per_property_photo_purge_zero_day_and_mixed_retention_card(db_session):
    db_session.add(Organization(org_id=1, kc_org_alias=DEFAULT_ORG_ALIAS, name="Org"))
    db_session.add_all(
        [
            Property(
                property_id="ZERO",
                org_id=1,
                name="Zero Retention",
                pms_source="OPERA",
                wage_jurisdiction="DE",
                punch_photo_retention_days=0,
            ),
            Property(
                property_id="LONG",
                org_id=1,
                name="90-Day Retention",
                pms_source="OPERA",
                wage_jurisdiction="US-CA",
                punch_photo_retention_days=90,
            ),
        ]
    )
    db_session.flush()
    dev_zero = KioskDevice(
        property_id="ZERO",
        name="Zero iPad",
        token_hash=hashlib.sha256(b"zero").hexdigest(),
        enrolled_by="adm",
    )
    dev_long = KioskDevice(
        property_id="LONG",
        name="Long iPad",
        token_hash=hashlib.sha256(b"long").hexdigest(),
        enrolled_by="adm",
    )
    emp_zero = make_employee(db_session, property_id="ZERO", full_name="Zero Only", pay_type="hourly")
    emp_mix = make_employee(db_session, property_id="LONG", full_name="Mixed Worker", pay_type="hourly")
    place(db_session, emp_mix, property_id="ZERO", department_id=None, position_id=None, is_primary=False)
    db_session.add_all([dev_zero, dev_long])
    db_session.flush()

    p_zero_only = Punch(
        employee_id=emp_zero.employee_id,
        kiosk_device_id=dev_zero.device_id,
        punch_type="clock_in",
        punched_at=datetime(2026, 7, 7, 9, tzinfo=UTC),
        business_date=date(2026, 7, 7),
        photo_key="ZERO/only.bin",
    )
    p_mix_zero = Punch(
        employee_id=emp_mix.employee_id,
        kiosk_device_id=dev_zero.device_id,
        punch_type="clock_in",
        punched_at=datetime(2026, 7, 7, 9, tzinfo=UTC),
        business_date=date(2026, 7, 7),
        photo_key="ZERO/mix.bin",
    )
    p_mix_long = Punch(
        employee_id=emp_mix.employee_id,
        kiosk_device_id=dev_long.device_id,
        punch_type="clock_out",
        punched_at=datetime(2026, 7, 7, 17, tzinfo=UTC),
        business_date=date(2026, 7, 7),
        photo_key="LONG/mix.bin",
    )
    db_session.add_all([p_zero_only, p_mix_zero, p_mix_long])
    db_session.flush()

    card_zero = assemble_timecard(db_session, emp_zero.employee_id, date(2026, 7, 7), anchor=_ANCHOR)
    card_zero.status = "approved"
    card_zero.approved_at = datetime.now(UTC)  # just approved!

    card_mix = assemble_timecard(db_session, emp_mix.employee_id, date(2026, 7, 7), anchor=_ANCHOR)
    card_mix.status = "approved"
    card_mix.approved_at = datetime.now(UTC) - timedelta(days=10)
    db_session.commit()

    store = InMemoryPhotoStore()
    for key in ("ZERO/only.bin", "ZERO/mix.bin", "LONG/mix.bin"):
        store.put(key, b"\xff\xd8\xff x")

    # Run 1 (with legacy retention_days=90 arg): both ZERO photos purge immediately; LONG stays!
    purged = purge_approved_photos(db_session, store, retention_days=90)
    db_session.commit()
    assert purged == 2
    assert store.keys() == {"LONG/mix.bin"}

    db_session.refresh(card_zero)
    db_session.refresh(card_mix)
    assert card_zero.photos_purged_at is not None  # all photos purged
    assert card_mix.photos_purged_at is None       # LONG/mix.bin still unpurged!

    # Run 2: advance mixed card past 90 days -> LONG/mix.bin purges and card gets stamped
    card_mix.approved_at = datetime.now(UTC) - timedelta(days=95)
    db_session.commit()
    assert purge_approved_photos(db_session, store, retention_days=90) == 1
    db_session.commit()
    assert store.keys() == set()
    db_session.refresh(card_mix)
    assert card_mix.photos_purged_at is not None


# =============================================================================
# 8. Alembic downgrade to l3a0aliaslookup & upgrade back to head
# =============================================================================


def test_b2b0kiosk_downgrade_to_l3a0aliaslookup_and_reupgrade():
    previous = os.environ.get("USALI_DB_URL")
    try:
        with PostgresContainer("postgres:16", driver="psycopg") as pg:
            url = pg.get_connection_url()
            os.environ["USALI_DB_URL"] = url
            ensure_app_role(url)
            ensure_provisioner_role(url)
            cfg = Config("alembic.ini")
            cfg.set_main_option("script_location", "migrations")
            cfg.set_main_option("sqlalchemy.url", url)

            command.upgrade(cfg, "head")
            command.downgrade(cfg, "l3a0aliaslookup")
            command.upgrade(cfg, "head")

            engine = make_engine(url)
            try:
                with engine.connect() as conn:
                    policies = {
                        r[0]
                        for r in conn.execute(
                            text(
                                "SELECT policyname FROM pg_policies "
                                "WHERE schemaname = 'public' AND tablename = 'kiosk_device'"
                            )
                        )
                    }
                    assert {"org_wall", "kiosk_token_lookup"} <= policies
            finally:
                engine.dispose()
    finally:
        if previous is None:
            os.environ.pop("USALI_DB_URL", None)
        else:
            os.environ["USALI_DB_URL"] = previous
