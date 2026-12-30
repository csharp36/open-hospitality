"""Load the curated PMS -> USALI global base mapping dictionary from YAML into the DB.

Global base contract (ADR-013, OH-20):
- `usali_mapping_dictionary` is platform-curated reference data, read-only to
  the tenant-facing `usali_app` role (`l2a0rlswall`).
- Re-running `load_mappings` / `load_all_base_mappings` upserts base rows
  idempotently and NEVER touches `org_mapping_override`, so upstream fixes flow
  automatically to tenants without clobbering per-org customizations.
- `BASE_MAPPING_FILES` is the single registry of curated base YAML files per
  registered PMS source, pinned against `detect.supported_pms_sources()` by
  `tests/mapping/test_loader.py::test_base_mapping_files_cover_every_supported_source`.
"""

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, field_validator
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from usali.detect import supported_pms_sources
from usali.models import (
    MAPPING_CONFIDENCES,
    MAPPING_REVIEW_STATUSES,
    UsaliMappingDictionary,
    UsaliSchedule,
)

SUPPORTED_USALI_EDITIONS: frozenset[int] = frozenset({11, 12})

_REPO_ROOT = Path(__file__).resolve().parents[3]
_MAPPING_DIR = _REPO_ROOT / "mapping"

# One base YAML per registered PMS source. Pinned to `supported_pms_sources()`.
BASE_MAPPING_FILES: dict[str, Path] = {
    "OPERA": _MAPPING_DIR / "opera.yaml",
    "AUTOCLERK": _MAPPING_DIR / "autoclerk.yaml",
    "CHOICEADVANTAGE": _MAPPING_DIR / "choiceadvantage.yaml",
    "HOTELKEY": _MAPPING_DIR / "hotelkey.yaml",
    "MEWS": _MAPPING_DIR / "mews.yaml",
    "CLOUDBEDS": _MAPPING_DIR / "cloudbeds.yaml",
    "APALEO": _MAPPING_DIR / "apaleo.yaml",
}


class MappingEntry(BaseModel):
    source: str
    code: str
    edition: int
    schedule_id: int | None = None
    major: str
    sub: str
    line_item: str
    gl_account_code: str | None = None
    confidence: str = "MEDIUM"
    review_status: str = "unreviewed"
    notes: str | None = None

    @field_validator("source")
    @classmethod
    def _valid_source(cls, v: str) -> str:
        allowed = {s.upper() for s in supported_pms_sources()}
        if v not in allowed:
            raise ValueError(f"unknown pms_source {v!r}; expected one of {sorted(allowed)}")
        return v

    @field_validator("edition")
    @classmethod
    def _valid_edition(cls, v: int) -> int:
        if v not in SUPPORTED_USALI_EDITIONS:
            raise ValueError(
                f"unsupported usali_edition {v}; expected one of {sorted(SUPPORTED_USALI_EDITIONS)}"
            )
        return v

    @field_validator("confidence")
    @classmethod
    def _valid_confidence(cls, v: str) -> str:
        if v not in MAPPING_CONFIDENCES:
            raise ValueError(
                f"invalid confidence {v!r}; expected one of {list(MAPPING_CONFIDENCES)}"
            )
        return v

    @field_validator("review_status")
    @classmethod
    def _valid_review_status(cls, v: str) -> str:
        if v not in MAPPING_REVIEW_STATUSES:
            raise ValueError(
                f"invalid review_status {v!r}; expected one of {list(MAPPING_REVIEW_STATUSES)}"
            )
        return v

    @field_validator("code", "major", "sub", "line_item")
    @classmethod
    def _non_blank(cls, v: str) -> str:
        stripped = v.strip()
        if not stripped:
            raise ValueError("mapping text fields must not be blank")
        return stripped


def load_mappings(session: Session, yaml_path: str | Path) -> int:
    """Upsert curated global base mapping rows from a YAML file into
    `usali_mapping_dictionary`.

    Idempotent: re-running with the same file updates existing global base rows
    (keyed on pms_source + pms_trx_code + usali_edition) without duplicating
    them and without touching `org_mapping_override`.

    When `usali_schedule` rows exist for an entry's edition, validates that any
    non-null `schedule_id` exists in `usali_schedule` (fail-loud, ADR-010).

    Returns the number of rows processed.
    """
    raw: list[dict[str, Any]] = yaml.safe_load(Path(yaml_path).read_text())
    entries = [MappingEntry(**row) for row in raw]

    # Validate schedule_ids against `usali_schedule` when schedules are seeded
    # for the edition (unit tests that seed only mappings without schedules keep
    # working; any seeded DB refuses a typo'd schedule_id loudly).
    editions = {e.edition for e in entries}
    seeded_schedules: dict[int, set[int]] = {}
    for ed in editions:
        ids = set(
            session.scalars(
                select(UsaliSchedule.schedule_id).where(UsaliSchedule.usali_edition == ed)
            )
        )
        if ids:
            seeded_schedules[ed] = ids
    for e in entries:
        if e.schedule_id is not None and e.edition in seeded_schedules:
            if e.schedule_id not in seeded_schedules[e.edition]:
                raise ValueError(
                    f"mapping {e.source}/{e.code} (edition {e.edition}) references "
                    f"unknown usali_schedule_id {e.schedule_id}"
                )

    for e in entries:
        stmt = insert(UsaliMappingDictionary).values(
            pms_source=e.source,
            pms_trx_code=e.code,
            usali_edition=e.edition,
            usali_schedule_id=e.schedule_id,
            usali_major_category=e.major,
            usali_sub_category=e.sub,
            usali_line_item=e.line_item,
            gl_account_code=e.gl_account_code,
            confidence=e.confidence,
            review_status=e.review_status,
            notes=e.notes,
        )
        stmt = stmt.on_conflict_do_update(
            index_elements=["pms_source", "pms_trx_code", "usali_edition"],
            set_={
                "usali_schedule_id": e.schedule_id,
                "usali_major_category": e.major,
                "usali_sub_category": e.sub,
                "usali_line_item": e.line_item,
                "gl_account_code": e.gl_account_code,
                "confidence": e.confidence,
                "review_status": e.review_status,
                "notes": e.notes,
            },
        )
        session.execute(stmt)
    return len(entries)


def load_all_base_mappings(session: Session) -> dict[str, int]:
    """Upsert every registered PMS's curated global base YAML in canonical order."""
    return {
        source: load_mappings(session, path)
        for source, path in BASE_MAPPING_FILES.items()
    }
