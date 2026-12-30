from datetime import date

from fastapi.testclient import TestClient
from sqlalchemy import func, select as _select

from tests.authkit import DEFAULT_ORG_ALIAS, make_authkit
from tests.grants import grant_role
from usali.db import make_session_factory
from usali.keycloak_admin import InMemoryKeycloakAdmin
from usali.models import (
    AuditEvent,
    FiscalCalendar,
    IngestBatch,
    Organization,
    OutOfOrderRoom,
    PmsDailyFinancialStage,
    Property,
    PropertyDetectionAlias,
    RoomInventory,
    UsaliFinancialFact,
)
from usali.server import create_app


def _client(db_engine, tmp_path, verifier) -> TestClient:
    app = create_app(
        inbox_dir=tmp_path / "inbox", processed_dir=tmp_path / "processed",
        failed_dir=tmp_path / "failed",
        session_factory=make_session_factory(db_engine),
        token_verifier=verifier, keycloak_admin=InMemoryKeycloakAdmin(),
    )
    return TestClient(app)


def _org_and_property(db_session, pid="HISJ"):
    db_session.merge(Organization(org_id=1, kc_org_alias=DEFAULT_ORG_ALIAS, name="Org"))
    db_session.add(Property(property_id=pid, org_id=1, name=pid, pms_source="OPERA"))
    db_session.commit()


def _admin_headers(mint, db_session):
    grant_role(db_session, "org_admin", sub="cfg-admin", org_id=1)
    tok = mint(roles=["org_admin"], sub="cfg-admin")
    return {"Authorization": f"Bearer {tok}"}


def test_get_config_returns_inventory_ooo_and_fiscal(db_engine, db_session, tmp_path):
    _org_and_property(db_session)
    db_session.add_all([
        RoomInventory(property_id="HISJ", effective_date=date(2026, 1, 1), total_rooms=140),
        OutOfOrderRoom(property_id="HISJ", start_date=date(2026, 2, 1), end_date=date(2026, 2, 7),
                       room_count=3, reason_code="renovation"),
        FiscalCalendar(property_id="HISJ", calendar_type="calendar_month",
                       fiscal_year_start_month=1, week_start_weekday=None),
    ])
    db_session.commit()
    verifier, mint = make_authkit()
    c = _client(db_engine, tmp_path, verifier)
    r = c.get("/api/properties/HISJ/config", headers=_admin_headers(mint, db_session))
    assert r.status_code == 200
    body = r.json()
    assert body["inventory"][0]["total_rooms"] == 140
    assert body["out_of_order"][0]["reason_code"] == "renovation"
    assert body["fiscal_calendar"]["calendar_type"] == "calendar_month"


def test_get_rooms_available(db_engine, db_session, tmp_path):
    _org_and_property(db_session)
    db_session.add(RoomInventory(property_id="HISJ", effective_date=date(2026, 1, 1), total_rooms=140))
    db_session.commit()
    verifier, mint = make_authkit()
    c = _client(db_engine, tmp_path, verifier)
    r = c.get("/api/properties/HISJ/rooms-available?start=2026-01-01&end=2026-01-31",
              headers=_admin_headers(mint, db_session))
    assert r.status_code == 200 and r.json()["room_nights"] == 4340


def test_rooms_available_refuses_unconfigured_window(db_engine, db_session, tmp_path):
    _org_and_property(db_session)
    db_session.add(RoomInventory(property_id="HISJ", effective_date=date(2026, 1, 1), total_rooms=140))
    db_session.commit()
    verifier, mint = make_authkit()
    c = _client(db_engine, tmp_path, verifier)
    r = c.get("/api/properties/HISJ/rooms-available?start=2025-12-01&end=2026-01-05",
              headers=_admin_headers(mint, db_session))
    assert r.status_code == 409  # fail-loud, named


def test_get_fiscal_periods_enumerates(db_engine, db_session, tmp_path):
    _org_and_property(db_session)
    db_session.add(FiscalCalendar(property_id="HISJ", calendar_type="calendar_month",
                                  fiscal_year_start_month=1, week_start_weekday=None))
    db_session.commit()
    verifier, mint = make_authkit()
    c = _client(db_engine, tmp_path, verifier)
    r = c.get("/api/properties/HISJ/fiscal-periods?fiscal_year=2026",
              headers=_admin_headers(mint, db_session))
    assert r.status_code == 200
    periods = r.json()["periods"]
    assert len(periods) == 12 and periods[0]["key"] == "2026-P01"


def test_read_refuses_out_of_scope_property(db_engine, db_session, tmp_path):
    _org_and_property(db_session)
    # The other hotel has to EXIST for a grant to name it — the composite FK
    # (org_id, property_id) is the tenancy wall doing its job (same idiom as
    # test_workforce_api.test_gm_cannot_touch_a_rate_at_another_property).
    _org_and_property(db_session, "SSSJ")
    verifier, mint = make_authkit()
    c = _client(db_engine, tmp_path, verifier)
    # A GM scoped to a DIFFERENT property.
    grant_role(db_session, "property_gm", sub="gm-other", property_id="SSSJ")
    tok = mint(roles=["property_gm"], sub="gm-other",
               scopes=[{"property_id": "SSSJ", "department_id": None}])
    r = c.get("/api/properties/HISJ/config", headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 403


def test_post_inventory_creates_and_audits(db_engine, db_session, tmp_path):
    _org_and_property(db_session)
    verifier, mint = make_authkit()
    c = _client(db_engine, tmp_path, verifier)
    h = _admin_headers(mint, db_session)
    r = c.post("/api/properties/HISJ/inventory",
               json={"effective_date": "2026-01-01", "total_rooms": 140}, headers=h)
    assert r.status_code == 201
    db_session.expire_all()
    assert db_session.execute(_select(func.count()).select_from(RoomInventory)).scalar_one() == 1
    audits = db_session.execute(
        _select(AuditEvent).where(AuditEvent.action == "property_inventory_set")
    ).scalars().all()
    assert len(audits) == 1 and audits[0].resource_id == "HISJ"


def test_post_inventory_same_date_is_a_correction(db_engine, db_session, tmp_path):
    _org_and_property(db_session)
    verifier, mint = make_authkit()
    c = _client(db_engine, tmp_path, verifier)
    h = _admin_headers(mint, db_session)
    c.post("/api/properties/HISJ/inventory",
           json={"effective_date": "2026-01-01", "total_rooms": 140}, headers=h)
    r = c.post("/api/properties/HISJ/inventory",
               json={"effective_date": "2026-01-01", "total_rooms": 145}, headers=h)
    assert r.status_code == 201
    db_session.expire_all()
    rows = db_session.execute(_select(RoomInventory)).scalars().all()
    assert len(rows) == 1 and rows[0].total_rooms == 145  # upsert, not a duplicate


def test_post_inventory_rejects_nonpositive(db_engine, db_session, tmp_path):
    _org_and_property(db_session)
    verifier, mint = make_authkit()
    c = _client(db_engine, tmp_path, verifier)
    r = c.post("/api/properties/HISJ/inventory",
               json={"effective_date": "2026-01-01", "total_rooms": 0},
               headers=_admin_headers(mint, db_session))
    assert r.status_code == 422


def test_post_and_delete_ooo(db_engine, db_session, tmp_path):
    _org_and_property(db_session)
    verifier, mint = make_authkit()
    c = _client(db_engine, tmp_path, verifier)
    h = _admin_headers(mint, db_session)
    r = c.post("/api/properties/HISJ/out-of-order",
               json={"start_date": "2026-02-01", "end_date": "2026-02-07",
                     "room_count": 3, "reason_code": "renovation"}, headers=h)
    assert r.status_code == 201
    ooo_id = r.json()["ooo_id"]
    db_session.expire_all()
    added = db_session.execute(
        _select(AuditEvent).where(AuditEvent.action == "ooo_added")
    ).scalars().all()
    assert len(added) == 1 and added[0].resource_id == "HISJ"
    r2 = c.delete(f"/api/properties/HISJ/out-of-order/{ooo_id}", headers=h)
    assert r2.status_code == 204
    db_session.expire_all()
    assert db_session.execute(_select(func.count()).select_from(OutOfOrderRoom)).scalar_one() == 0
    removed = db_session.execute(
        _select(AuditEvent).where(AuditEvent.action == "ooo_removed")
    ).scalars().all()
    assert len(removed) == 1 and removed[0].resource_id == "HISJ"


def test_post_ooo_rejects_bad_reason_and_backwards_range(db_engine, db_session, tmp_path):
    _org_and_property(db_session)
    verifier, mint = make_authkit()
    c = _client(db_engine, tmp_path, verifier)
    h = _admin_headers(mint, db_session)
    assert c.post("/api/properties/HISJ/out-of-order",
                  json={"start_date": "2026-02-01", "end_date": "2026-02-07",
                        "room_count": 3, "reason_code": "bogus"}, headers=h).status_code == 422
    assert c.post("/api/properties/HISJ/out-of-order",
                  json={"start_date": "2026-02-07", "end_date": "2026-02-01",
                        "room_count": 3, "reason_code": "damage"}, headers=h).status_code == 422


def test_put_fiscal_calendar_requires_weekday_for_445(db_engine, db_session, tmp_path):
    _org_and_property(db_session)
    verifier, mint = make_authkit()
    c = _client(db_engine, tmp_path, verifier)
    h = _admin_headers(mint, db_session)
    # 445 without a weekday -> 422 at the boundary
    assert c.put("/api/properties/HISJ/fiscal-calendar",
                 json={"calendar_type": "445", "fiscal_year_start_month": 1}, headers=h).status_code == 422
    # calendar_month with a weekday -> 422
    assert c.put("/api/properties/HISJ/fiscal-calendar",
                 json={"calendar_type": "calendar_month", "fiscal_year_start_month": 1,
                       "week_start_weekday": 6}, headers=h).status_code == 422
    # valid 445 upserts
    r = c.put("/api/properties/HISJ/fiscal-calendar",
              json={"calendar_type": "445", "fiscal_year_start_month": 1, "week_start_weekday": 6},
              headers=h)
    assert r.status_code == 200
    db_session.expire_all()
    row = db_session.get(FiscalCalendar, "HISJ")
    assert row.calendar_type == "445" and row.week_start_weekday == 6
    audits = db_session.execute(
        _select(AuditEvent).where(AuditEvent.action == "fiscal_calendar_set")
    ).scalars().all()
    assert len(audits) == 1 and audits[0].resource_id == "HISJ"


def test_delete_ooo_refuses_via_a_different_propertys_url(db_engine, db_session, tmp_path):
    # remove_ooo filters on BOTH ooo_id AND property_id: a block created under
    # SSSJ must not be deletable via the HISJ URL, even for an org_admin who can
    # touch both properties — the URL's property scopes the row, not just the id.
    # Pins the property_id filter (without it a same-org caller cross-deletes).
    _org_and_property(db_session)
    _org_and_property(db_session, "SSSJ")
    db_session.add(OutOfOrderRoom(property_id="SSSJ", start_date=date(2026, 2, 1),
                                  end_date=date(2026, 2, 7), room_count=3, reason_code="renovation"))
    db_session.commit()
    block_id = db_session.execute(_select(OutOfOrderRoom.ooo_id)).scalar_one()
    verifier, mint = make_authkit()
    c = _client(db_engine, tmp_path, verifier)
    h = _admin_headers(mint, db_session)
    r = c.delete(f"/api/properties/HISJ/out-of-order/{block_id}", headers=h)
    assert r.status_code == 404
    db_session.expire_all()
    assert db_session.execute(_select(func.count()).select_from(OutOfOrderRoom)).scalar_one() == 1


def test_rooms_available_refuses_when_ooo_exceeds_inventory(db_engine, db_session, tmp_path):
    # The service raises InventoryInconsistent (OOO > in-force on a day); the
    # endpoint maps it to a loud 409, never a negative room_nights.
    _org_and_property(db_session)
    db_session.add(RoomInventory(property_id="HISJ", effective_date=date(2026, 1, 1), total_rooms=10))
    db_session.add(OutOfOrderRoom(property_id="HISJ", start_date=date(2026, 1, 1),
                                  end_date=date(2026, 1, 1), room_count=25, reason_code="damage"))
    db_session.commit()
    verifier, mint = make_authkit()
    c = _client(db_engine, tmp_path, verifier)
    r = c.get("/api/properties/HISJ/rooms-available?start=2026-01-01&end=2026-01-01",
              headers=_admin_headers(mint, db_session))
    assert r.status_code == 409


def test_post_ooo_rejects_over_long_note(db_engine, db_session, tmp_path):
    # note is String(200); an over-long note is a clean 422 at the boundary,
    # not an unhandled Postgres StringDataRightTruncation 500.
    _org_and_property(db_session)
    verifier, mint = make_authkit()
    c = _client(db_engine, tmp_path, verifier)
    r = c.post("/api/properties/HISJ/out-of-order",
               json={"start_date": "2026-02-01", "end_date": "2026-02-07", "room_count": 3,
                     "reason_code": "damage", "note": "x" * 201},
               headers=_admin_headers(mint, db_session))
    assert r.status_code == 422


def test_every_endpoint_confines_an_out_of_scope_gm(db_engine, db_session, tmp_path):
    # The shipped suite proved confinement only for POST inventory + GET config.
    # A GM scoped to SSSJ must be refused on EVERY property-config endpoint for
    # HISJ — the two reads the suite left uncovered (rooms-available,
    # fiscal-periods) and the OOO/fiscal writes and the delete path.
    _org_and_property(db_session)
    _org_and_property(db_session, "SSSJ")
    verifier, mint = make_authkit()
    c = _client(db_engine, tmp_path, verifier)
    grant_role(db_session, "property_gm", sub="gm-sss", property_id="SSSJ")
    tok = mint(roles=["property_gm"], sub="gm-sss",
               scopes=[{"property_id": "SSSJ", "department_id": None}])
    h = {"Authorization": f"Bearer {tok}"}
    assert c.get("/api/properties/HISJ/rooms-available?start=2026-01-01&end=2026-01-02",
                 headers=h).status_code == 403
    assert c.get("/api/properties/HISJ/fiscal-periods?fiscal_year=2026", headers=h).status_code == 403
    assert c.post("/api/properties/HISJ/out-of-order",
                  json={"start_date": "2026-02-01", "end_date": "2026-02-07",
                        "room_count": 3, "reason_code": "damage"}, headers=h).status_code == 403
    assert c.put("/api/properties/HISJ/fiscal-calendar",
                 json={"calendar_type": "calendar_month", "fiscal_year_start_month": 1},
                 headers=h).status_code == 403
    # confinement precedes existence: a missing block under an out-of-scope
    # property is a 403, not a 404 (no existence oracle).
    assert c.delete("/api/properties/HISJ/out-of-order/1", headers=h).status_code == 403
    assert c.put("/api/properties/HISJ/crm-ref", json={"crm_ref": "DELPHI-HISJ"},
                 headers=h).status_code == 403


def test_write_refuses_out_of_scope_and_audits_nothing_extra(db_engine, db_session, tmp_path):
    _org_and_property(db_session)
    # The other hotel has to EXIST for a grant to name it — the composite FK
    # (org_id, property_id) is the tenancy wall doing its job (same fix Task 5
    # applied to test_read_refuses_out_of_scope_property).
    _org_and_property(db_session, "SSSJ")
    verifier, mint = make_authkit()
    c = _client(db_engine, tmp_path, verifier)
    grant_role(db_session, "property_gm", sub="gm-sss", property_id="SSSJ")
    tok = mint(roles=["property_gm"], sub="gm-sss",
               scopes=[{"property_id": "SSSJ", "department_id": None}])
    r = c.post("/api/properties/HISJ/inventory",
               json={"effective_date": "2026-01-01", "total_rooms": 140},
               headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 403
    db_session.expire_all()
    audits = db_session.execute(
        _select(AuditEvent).where(AuditEvent.resource_id == "HISJ")
    ).scalars().all()
    assert len(audits) == 0


def test_put_stat_config_upserts_and_audits(db_engine, db_session, tmp_path):
    _org_and_property(db_session)
    verifier, mint = make_authkit()
    c = _client(db_engine, tmp_path, verifier)
    h = _admin_headers(mint, db_session)
    assert c.put("/api/properties/HISJ/stat-config", json={"adr_room_basis": "bogus"},
                 headers=h).status_code == 422
    r = c.put("/api/properties/HISJ/stat-config",
              json={"adr_room_basis": "exclude_comp_house"}, headers=h)
    assert r.status_code == 200 and r.json()["adr_room_basis"] == "exclude_comp_house"
    assert c.get("/api/properties/HISJ/config", headers=h).json()["adr_room_basis"] == "exclude_comp_house"
    audits = db_session.execute(
        _select(AuditEvent).where(AuditEvent.action == "stat_config_set")
    ).scalars().all()
    assert len(audits) == 1


def test_put_crm_ref_sets_strips_clears_and_audits(db_engine, db_session, tmp_path):
    _org_and_property(db_session)
    verifier, mint = make_authkit()
    c = _client(db_engine, tmp_path, verifier)
    h = _admin_headers(mint, db_session)

    # Starts unset in GET /config.
    assert c.get("/api/properties/HISJ/config", headers=h).json()["crm_ref"] is None

    # Over-long values are a clean 422 bounded to Property.crm_ref's width.
    assert c.put("/api/properties/HISJ/crm-ref", json={"crm_ref": "x" * 101},
                 headers=h).status_code == 422

    # Leading/trailing whitespace is stripped on save.
    r = c.put("/api/properties/HISJ/crm-ref", json={"crm_ref": "  DELPHI-HISJ  "}, headers=h)
    assert r.status_code == 200 and r.json() == {"crm_ref": "DELPHI-HISJ"}
    assert c.get("/api/properties/HISJ/config", headers=h).json()["crm_ref"] == "DELPHI-HISJ"

    # Whitespace-only clears back to None.
    r = c.put("/api/properties/HISJ/crm-ref", json={"crm_ref": "   "}, headers=h)
    assert r.status_code == 200 and r.json() == {"crm_ref": None}
    assert c.get("/api/properties/HISJ/config", headers=h).json()["crm_ref"] is None

    audits = db_session.execute(
        _select(AuditEvent).where(AuditEvent.action == "crm_ref_set")
    ).scalars().all()
    assert len(audits) == 2
    assert all(a.resource_type == "property" and a.resource_id == "HISJ" for a in audits)


def test_put_crm_ref_refuses_non_writer_role(db_engine, db_session, tmp_path):
    _org_and_property(db_session)
    verifier, mint = make_authkit()
    c = _client(db_engine, tmp_path, verifier)
    grant_role(db_session, "accountant", sub="acct", org_id=1)
    tok = mint(roles=["accountant"], sub="acct")
    r = c.put("/api/properties/HISJ/crm-ref", json={"crm_ref": "DELPHI-HISJ"},
              headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 403


def test_get_config_includes_name_pms_source_and_detection_aliases(db_engine, db_session, tmp_path):
    db_session.merge(Organization(org_id=1, kc_org_alias=DEFAULT_ORG_ALIAS, name="Org"))
    db_session.add(
        Property(
            property_id="BW52088",
            org_id=1,
            name="SureStay Plus San Jose",
            pms_source="AUTOCLERK",
        )
    )
    db_session.flush()
    db_session.add_all([
        PropertyDetectionAlias(
            property_id="BW52088", pms_source="AUTOCLERK", match_phrase="SureStay Plus San Jose"
        ),
        PropertyDetectionAlias(
            property_id="BW52088", pms_source="AUTOCLERK", match_phrase="52088"
        ),
    ])
    db_session.commit()
    verifier, mint = make_authkit()
    c = _client(db_engine, tmp_path, verifier)
    r = c.get("/api/properties/BW52088/config", headers=_admin_headers(mint, db_session))
    assert r.status_code == 200
    body = r.json()
    assert body["name"] == "SureStay Plus San Jose"
    assert body["pms_source"] == "AUTOCLERK"
    assert body["detection_aliases"] == ["SureStay Plus San Jose", "52088"]


def test_patch_property_switches_pms_updates_aliases_and_audits(db_engine, db_session, tmp_path):
    db_session.merge(Organization(org_id=1, kc_org_alias=DEFAULT_ORG_ALIAS, name="Org"))
    db_session.add(
        Property(
            property_id="BW52088",
            org_id=1,
            name="SureStay Plus San Jose",
            pms_source="AUTOCLERK",
        )
    )
    db_session.flush()
    db_session.add(
        PropertyDetectionAlias(
            property_id="BW52088", pms_source="AUTOCLERK", match_phrase="SureStay Plus San Jose"
        )
    )
    db_session.commit()

    verifier, mint = make_authkit()
    c = _client(db_engine, tmp_path, verifier)
    h = _admin_headers(mint, db_session)

    r = c.patch(
        "/api/properties/BW52088",
        json={
            "pms_source": "hotelkey",
            "detection_aliases": [
                "  SureStay Plus San Jose  ",
                "52088",
                "surestay plus san jose",
            ],
        },
        headers=h,
    )
    assert r.status_code == 200
    assert r.json() == {
        "property_id": "BW52088",
        "name": "SureStay Plus San Jose",
        "pms_source": "HOTELKEY",
        "country_code": "US",
        "currency": "USD",
        "locale": "en-US",
        "timezone": "America/Los_Angeles",
        "detection_aliases": ["SureStay Plus San Jose", "52088"],
        "kiosk_auth_mode": "photo_audit",
        "biometric_enabled": False,
        "biometric_notice_version": None,
        "punch_photo_retention_days": 90,
        "biometric_cai_declaration_date": None,
    }

    cfg = c.get("/api/properties/BW52088/config", headers=h)
    assert cfg.status_code == 200
    assert cfg.json()["pms_source"] == "HOTELKEY"
    assert cfg.json()["detection_aliases"] == ["SureStay Plus San Jose", "52088"]

    db_session.expire_all()
    aliases = db_session.execute(
        _select(PropertyDetectionAlias)
        .where(PropertyDetectionAlias.property_id == "BW52088")
        .order_by(PropertyDetectionAlias.alias_id)
    ).scalars().all()
    assert [(a.pms_source, a.match_phrase) for a in aliases] == [
        ("HOTELKEY", "SureStay Plus San Jose"),
        ("HOTELKEY", "52088"),
    ]
    audits = db_session.execute(
        _select(AuditEvent).where(AuditEvent.action == "property_updated")
    ).scalars().all()
    assert len(audits) == 1
    assert audits[0].resource_type == "property" and audits[0].resource_id == "BW52088"


def test_patch_property_pms_only_syncs_existing_aliases(db_engine, db_session, tmp_path):
    _org_and_property(db_session, "BW01")
    db_session.add(
        PropertyDetectionAlias(
            property_id="BW01", pms_source="OPERA", match_phrase="BW01"
        )
    )
    db_session.commit()
    verifier, mint = make_authkit()
    c = _client(db_engine, tmp_path, verifier)
    h = _admin_headers(mint, db_session)

    r = c.patch("/api/properties/BW01", json={"pms_source": "HOTELKEY"}, headers=h)
    assert r.status_code == 200
    assert r.json()["pms_source"] == "HOTELKEY"
    assert r.json()["detection_aliases"] == ["BW01"]

    db_session.expire_all()
    alias = db_session.execute(
        _select(PropertyDetectionAlias).where(PropertyDetectionAlias.property_id == "BW01")
    ).scalar_one()
    assert alias.pms_source == "HOTELKEY"


def test_patch_property_refuses_non_admin_403(db_engine, db_session, tmp_path):
    _org_and_property(db_session)
    verifier, mint = make_authkit()
    c = _client(db_engine, tmp_path, verifier)
    grant_role(db_session, "property_gm", sub="gm-hisj", property_id="HISJ")
    tok = mint(
        roles=["property_gm"],
        sub="gm-hisj",
        scopes=[{"property_id": "HISJ", "department_id": None}],
    )
    r = c.patch(
        "/api/properties/HISJ",
        json={"pms_source": "HOTELKEY"},
        headers={"Authorization": f"Bearer {tok}"},
    )
    assert r.status_code == 403
    db_session.expire_all()
    assert db_session.execute(
        _select(func.count()).select_from(AuditEvent)
    ).scalar_one() == 0


def test_patch_property_refuses_pms_switch_with_existing_facts_409(db_engine, db_session, tmp_path):
    _org_and_property(db_session, "HISJ")
    batch = IngestBatch(
        pms_source="OPERA",
        report_type="trial_balance",
        source_file="tb.pdf",
        file_hash="a" * 64,
        status="transformed",
        row_count=1,
    )
    db_session.add(batch)
    db_session.flush()
    stage = PmsDailyFinancialStage(
        property_id="HISJ",
        pms_source="OPERA",
        report_type="trial_balance",
        business_date=date(2026, 7, 7),
        pms_trx_code="1000",
        pms_trx_desc="Room",
        raw_amount=100,
        room_count=1,
        source_file="tb.pdf",
        ingest_batch_id=batch.batch_id,
        row_hash="b" * 64,
    )
    db_session.add(stage)
    db_session.flush()
    db_session.add(
        UsaliFinancialFact(
            property_id="HISJ",
            pms_source="OPERA",
            business_date=date(2026, 7, 7),
            usali_edition=12,
            usali_schedule_id=1,
            usali_major_category="Operated Departments",
            usali_sub_category="Rooms",
            usali_line_item="Room Revenue",
            amount=100,
            room_count=1,
            gl_account_code="4000",
            ingest_batch_id=batch.batch_id,
            stage_id=stage.stage_id,
        )
    )
    db_session.commit()

    verifier, mint = make_authkit()
    c = _client(db_engine, tmp_path, verifier)
    h = _admin_headers(mint, db_session)

    r = c.patch("/api/properties/HISJ", json={"pms_source": "HOTELKEY"}, headers=h)
    assert r.status_code == 409
    assert "OPERA" in r.json()["detail"]

    # Updating aliases without changing pms_source is still permitted.
    r_ok = c.patch(
        "/api/properties/HISJ",
        json={"detection_aliases": ["HISJ", "Holiday Inn San Jose"]},
        headers=h,
    )
    assert r_ok.status_code == 200
    assert r_ok.json()["detection_aliases"] == ["HISJ", "Holiday Inn San Jose"]


def test_patch_property_validation_and_404(db_engine, db_session, tmp_path):
    _org_and_property(db_session)
    verifier, mint = make_authkit()
    c = _client(db_engine, tmp_path, verifier)
    h = _admin_headers(mint, db_session)

    # Unknown property -> 404
    assert c.patch(
        "/api/properties/NOPE", json={"pms_source": "HOTELKEY"}, headers=h
    ).status_code == 404

    # Empty aliases -> 422
    assert c.patch(
        "/api/properties/HISJ", json={"detection_aliases": []}, headers=h
    ).status_code == 422

    # Whitespace-only alias -> 422
    assert c.patch(
        "/api/properties/HISJ", json={"detection_aliases": ["   "]}, headers=h
    ).status_code == 422

    # Unsupported PMS -> 422
    assert c.patch(
        "/api/properties/HISJ", json={"pms_source": "UNKNOWN_PMS"}, headers=h
    ).status_code == 422

    # Extra unknown field forbidden -> 422
    assert c.patch(
        "/api/properties/HISJ", json={"name": "Nope"}, headers=h
    ).status_code == 422
