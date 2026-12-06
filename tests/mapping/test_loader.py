import pytest
from sqlalchemy import select

from usali.detect import supported_pms_sources
from usali.mapping.loader import (
    BASE_MAPPING_FILES,
    load_all_base_mappings,
    load_mappings,
)
from usali.mapping.schedules import seed_schedules
from usali.models import OrgMappingOverride, Organization, UsaliMappingDictionary


def test_load_opera_mappings_covers_trial_balance_codes(db_session):
    load_mappings(db_session, "mapping/opera.yaml")
    db_session.commit()
    codes = set(
        db_session.execute(
            select(UsaliMappingDictionary.pms_trx_code).where(
                UsaliMappingDictionary.pms_source == "OPERA",
                UsaliMappingDictionary.usali_edition == 12,
            )
        ).scalars()
    )
    required = {"1000", "5105", "5106", "5107", "5007", "7100", "7101", "7102", "7104",
                "9002", "9003", "9004", "9005", "9007"}
    assert required <= codes


def test_loader_is_idempotent(db_session):
    load_mappings(db_session, "mapping/opera.yaml")
    load_mappings(db_session, "mapping/opera.yaml")
    db_session.commit()
    rows = db_session.execute(select(UsaliMappingDictionary)).scalars().all()
    keys = {(r.pms_source, r.pms_trx_code, r.usali_edition) for r in rows}
    assert len(rows) == len(keys)


def test_base_mapping_files_cover_every_supported_source():
    """Single registry invariant: every registered PMS has a base YAML file
    and every listed file exists on disk."""
    assert set(BASE_MAPPING_FILES) == {s.upper() for s in supported_pms_sources()}
    for path in BASE_MAPPING_FILES.values():
        assert path.exists(), f"missing base mapping file: {path}"


def test_load_all_base_mappings_and_preserves_org_overrides(db_session):
    """Re-seeding the global base upserts `usali_mapping_dictionary` and NEVER
    clobbers `org_mapping_override` (ADR-013)."""
    seed_schedules(db_session, "mapping/usali_schedules.yaml")
    db_session.merge(Organization(org_id=1, kc_org_alias="founding", name="Founding"))
    counts = load_all_base_mappings(db_session)
    assert set(counts) == set(BASE_MAPPING_FILES)
    assert all(n > 0 for n in counts.values())

    db_session.add(
        OrgMappingOverride(
            org_id=1,
            pms_source="OPERA",
            pms_trx_code="1000",
            usali_edition=12,
            usali_schedule_id=1,
            usali_major_category="Operated Departments",
            usali_sub_category="Rooms",
            usali_line_item="Custom Room Line",
            gl_account_code="4000",
            review_status="reviewed",
            updated_by="admin",
        )
    )
    db_session.commit()

    # Re-seed global base — override must survive untouched.
    load_all_base_mappings(db_session)
    db_session.commit()
    ovr = db_session.execute(
        select(OrgMappingOverride).where(
            OrgMappingOverride.pms_source == "OPERA",
            OrgMappingOverride.pms_trx_code == "1000",
        )
    ).scalar_one()
    assert ovr.usali_line_item == "Custom Room Line"


def test_loader_refuses_invalid_global_base_entries(db_session, tmp_path):
    seed_schedules(db_session, "mapping/usali_schedules.yaml")
    db_session.commit()

    bad_source = tmp_path / "bad_source.yaml"
    bad_source.write_text(
        '- {source: BOGUS, code: "1", edition: 12, schedule_id: 1, '
        'major: "M", sub: "S", line_item: "L", confidence: HIGH, review_status: reviewed}\n'
    )
    with pytest.raises(ValueError, match="unknown pms_source"):
        load_mappings(db_session, bad_source)

    bad_status = tmp_path / "bad_status.yaml"
    bad_status.write_text(
        '- {source: OPERA, code: "1", edition: 12, schedule_id: 1, '
        'major: "M", sub: "S", line_item: "L", confidence: HIGH, review_status: bogus}\n'
    )
    with pytest.raises(ValueError, match="invalid review_status"):
        load_mappings(db_session, bad_status)

    bad_sched = tmp_path / "bad_sched.yaml"
    bad_sched.write_text(
        '- {source: OPERA, code: "1", edition: 12, schedule_id: 999, '
        'major: "M", sub: "S", line_item: "L", confidence: HIGH, review_status: reviewed}\n'
    )
    with pytest.raises(ValueError, match="unknown usali_schedule_id"):
        load_mappings(db_session, bad_sched)
