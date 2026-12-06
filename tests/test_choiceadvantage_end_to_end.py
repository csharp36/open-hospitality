import shutil
from pathlib import Path

import pytest
from sqlalchemy import func, select

import usali.ingestion as ingestion
from usali.adaptors.pack import split_pack
from usali.adaptors.pdf import extract_pages
from usali.detect import detect_report_signature
from usali.ingestion import ProcessingError, process_pack
from usali.mapping.loader import load_mappings
from usali.mapping.property_registry import seed_properties
from usali.mapping.schedules import seed_schedules
from usali.models import IngestBatch, PmsDailyFinancialStage

SAMPLE = Path("docs/reference/samples/choiceADVANTAGE - Standard Audit Pack (mock).pdf")


def test_choiceadvantage_pack_end_to_end(db_session, tmp_path):
    seed_schedules(db_session, "mapping/usali_schedules.yaml")
    load_mappings(db_session, "mapping/choiceadvantage.yaml")
    seed_properties(db_session, "mapping/properties.yaml")
    db_session.commit()

    drop = tmp_path / SAMPLE.name
    shutil.copy(SAMPLE, drop)

    results = process_pack(
        db_session, drop, processed_dir=tmp_path / "done", failed_dir=tmp_path / "fail"
    )

    kinds = {(r.pms_source, r.report_type) for r in results}
    assert ("CHOICEADVANTAGE", "hotel_journal") in kinds
    # Hotel Statistics ingests now that its adapter is calibrated against a real
    # export's header shape; it used to be un-registered and skipped.
    assert ("CHOICEADVANTAGE", "hotel_statistics") in kinds
    assert all(r.property_id == "STDEMO" for r in results)
    # The pack has 4 sections (A/R Aging + Cancellation List + Hotel Journal +
    # Hotel Statistics). Exactly 2 results prove BOTH recognised sections ingested and
    # the two unrecognised ones were dropped, with nothing extra leaking.
    assert len(results) == 2
    # Cancellation List prints a `Rate Plan` COLUMN and must not be attributed to the
    # AutoClerk rate_plan report (issue #78).
    assert ("AUTOCLERK", "rate_plan") not in kinds
    # One redacted artifact was filed to processed_dir for the whole pack, and every
    # result's destination was fixed up to point at it (the dataclasses.replace after
    # the filing). The pack PDF itself is never filed.
    artifacts = list((tmp_path / "done").glob("*.redacted.json"))
    assert len(artifacts) == 1
    assert {r.destination for r in results} == {artifacts[0]}


def test_all_skipped_pack_raises_and_quarantines(db_session, tmp_path, founding_org):
    # Seed schedules + mappings but NOT properties: detect() matches each report
    # signature yet cannot resolve the property (ValueError), so every section is
    # skipped -> no results -> the pack is a failure. `founding_org` supplies org 1
    # (which seed_properties would otherwise create via ensure_default_org) so the
    # `failed` IngestBatch can be written without an FK violation.
    seed_schedules(db_session, "mapping/usali_schedules.yaml")
    load_mappings(db_session, "mapping/choiceadvantage.yaml")
    db_session.commit()

    drop = tmp_path / SAMPLE.name
    shutil.copy(SAMPLE, drop)

    with pytest.raises(ProcessingError):
        process_pack(
            db_session, drop, processed_dir=tmp_path / "done", failed_dir=tmp_path / "fail"
        )

    # An error record went to failed_dir; nothing was filed to processed_dir.
    assert len(list((tmp_path / "fail").glob("*.error.json"))) == 1
    assert not (tmp_path / "done").exists()
    # Exactly one failed batch recorded.
    failed = db_session.scalar(
        select(func.count()).select_from(IngestBatch).where(IngestBatch.status == "failed")
    )
    assert failed == 1


def test_pack_section_failure_rolls_back_and_quarantines(
    db_session, tmp_path, monkeypatch
):
    # Everything seeded, so the choiceADVANTAGE Hotel Journal section would normally succeed.
    # (Hotel Statistics is recognised too, but blowing up the journal handler is
    # enough to fail the whole pack.) Blow up the journal handler to exercise the pack failure
    # path: any staged work must roll back with the transaction, and the file is
    # quarantined rather than filed. Patch the _PIPELINES entry itself (not the module
    # attribute): the dict captured the handler reference at import, so _process_section
    # reads it from there, not the name.
    seed_schedules(db_session, "mapping/usali_schedules.yaml")
    load_mappings(db_session, "mapping/choiceadvantage.yaml")
    seed_properties(db_session, "mapping/properties.yaml")
    db_session.commit()

    def _boom(*args, **kwargs):
        raise RuntimeError("journal handler exploded mid-pack")

    monkeypatch.setitem(ingestion._PIPELINES, ("CHOICEADVANTAGE", "hotel_journal"), _boom)

    drop = tmp_path / SAMPLE.name
    shutil.copy(SAMPLE, drop)

    with pytest.raises(ProcessingError):
        process_pack(
            db_session, drop, processed_dir=tmp_path / "done", failed_dir=tmp_path / "fail"
        )

    # No financial rows survived the rolled-back transaction.
    staged = db_session.scalar(
        select(func.count()).select_from(PmsDailyFinancialStage)
    )
    assert staged == 0
    # Exactly one failed batch, and the file is quarantined.
    failed = db_session.scalar(
        select(func.count()).select_from(IngestBatch).where(IngestBatch.status == "failed")
    )
    assert failed == 1
    assert len(list((tmp_path / "fail").glob("*.error.json"))) == 1
    assert not (tmp_path / "done").exists()


def test_pack_section_title_decides_the_signature_not_a_body_column():
    """Regression for issue #78, at the level the bug actually lives.

    `Cancellation List` is an ordinary choiceADVANTAGE section that happens to print a
    `Rate Plan` column heading. Matching signatures against the 120-word header
    window reaches that column and calls the section an AutoClerk rate_plan
    report; matching against the section title does not. Both halves are asserted
    so the test fails if either the false positive returns OR the title stops
    being consulted.
    """
    sections = {s.title: s for s in split_pack(extract_pages(SAMPLE))}
    cancellation = sections["Cancellation List"]

    header_window = " ".join(w.text for w in cancellation.words[:120]).upper()
    assert "RATE PLAN" in header_window, "fixture no longer reproduces the false positive"

    assert detect_report_signature(cancellation.words) == ("AUTOCLERK", "rate_plan")
    assert detect_report_signature(cancellation.words, cancellation.title) is None

    # The sections that genuinely are what their titles say still resolve.
    journal = sections["Hotel Journal Summary"]
    stats = sections["Hotel Statistics"]
    assert detect_report_signature(journal.words, journal.title) == (
        "CHOICEADVANTAGE",
        "hotel_journal",
    )
    assert detect_report_signature(stats.words, stats.title) == (
        "CHOICEADVANTAGE",
        "hotel_statistics",
    )
