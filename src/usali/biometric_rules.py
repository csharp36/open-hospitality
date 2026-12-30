"""Encoded biometric-processing postures, per wage jurisdiction (F1 + Phase 0B).

`biometric_rules_for()` is fail-closed:
- Allowed jurisdictions (`US-CA`, `AU`/`AU-*`, exact `CA-QC`) return an explicit
  :class:`BiometricRules` carrying consent mode, written-release requirements,
  retention ceiling, and (for Quebec) the 60-day CAI prior declaration wait.
- Explicitly prohibited jurisdictions (`GB`, `IE`, `DE`, `AT`, `CH`, `FR`, `ES`,
  `IT`, `NZ`, plus sub-jurisdictions like `GB-*` / `DE-*`) raise
  :class:`BiometricProhibitedError` naming the statutory basis.
- Everything else — including bare `US`, `US-IL`/`US-TX`/`US-WA`/`US-CO`/`US-NV`,
  and bare `CA` — raises :class:`UnknownBiometricJurisdiction` rather than
  defaulting to California's weaker notice-only posture.
"""

from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any


class UnknownBiometricJurisdiction(ValueError):
    """No encoded biometric posture for this jurisdiction. Refused rather
    than defaulted: running CA's notice flow in a consent state would be
    silently unlawful, with a private right of action behind it in IL."""


class BiometricProhibitedError(ValueError):
    """Biometric attendance processing is legally prohibited in this jurisdiction."""


@dataclass(frozen=True)
class BiometricRules:
    jurisdiction: str
    # "notice_at_collection" (CA) or "written_release" (AU, CA-QC).
    consent_mode: str
    requires_written_release: bool
    # Template + reference photo deleted within this many days of separation.
    retention_after_separation_days: int
    citation: str
    reference_doc: str
    recheck_by: date
    prohibited: bool = False
    # Prior declaration waiting period to the regulator (60 days for CA-QC CAI).
    requires_cai_declaration_days: int = 0


_CALIFORNIA = BiometricRules(
    jurisdiction="US-CA",
    consent_mode="notice_at_collection",
    requires_written_release=False,
    retention_after_separation_days=30,
    citation=(
        "Cal. Civ. Code §1798.100 (notice at collection), §1798.140(c)/(ae) "
        "(biometric information as sensitive PI); Cal. Labor Code §1051"
    ),
    reference_doc="docs/reference/biometric-attendance.md",
    recheck_by=date(2026, 12, 1),
    prohibited=False,
    requires_cai_declaration_days=0,
)

_AUSTRALIA_CITATION = (
    "Australian Privacy Act 1988 APP 3 (sensitive information); "
    "Jeremy Lee v. Superior Wood Pty Ltd [2019] FWCFB 2946 (express consent required)"
)

_QUEBEC = BiometricRules(
    jurisdiction="CA-QC",
    consent_mode="written_release",
    requires_written_release=True,
    retention_after_separation_days=30,
    citation=(
        "Quebec Law 25 (Act respecting the protection of personal information "
        "in the private sector); AELFIT §§ 44–45 (60-day prior declaration to "
        "Commission d'accès à l'information (CAI))"
    ),
    reference_doc="docs/reference/biometric-attendance.md",
    recheck_by=date(2027, 6, 1),
    prohibited=False,
    requires_cai_declaration_days=60,
)

_PROHIBITED_CITATIONS: dict[str, str] = {
    "GB": (
        "UK GDPR Art. 9; ICO Serco Leisure Enforcement Notice (Feb 2024) — "
        "biometric workplace attendance monitoring unlawful where less intrusive "
        "alternatives exist"
    ),
    "IE": (
        "EU GDPR Art. 9; Irish Data Protection Commission (DPC) workplace "
        "biometrics guidance — biometric attendance disproportionate"
    ),
    "DE": (
        "EU GDPR Art. 9; BDSG § 26; BetrVG § 87 — biometric employee attendance "
        "tracking prohibited"
    ),
    "AT": (
        "EU GDPR Art. 9; Austrian DSG / DSB workplace biometrics guidance — "
        "biometric attendance prohibited"
    ),
    "CH": (
        "Swiss FADP Art. 5(c) / Art. 6 — biometric workplace attendance "
        "disproportionate"
    ),
    "FR": (
        "EU GDPR Art. 9; CNIL Règlement type biométrie (2019) — biometric "
        "time-clocking prohibited"
    ),
    "ES": (
        "EU GDPR Art. 9; AEPD Guide on Presence Control Using Biometric "
        "Systems (Nov 2023) — biometric attendance prohibited"
    ),
    "IT": (
        "EU GDPR Art. 9; Garante per la protezione dei dati personali workplace "
        "biometrics decisions — biometric attendance prohibited"
    ),
    "NZ": (
        "New Zealand Biometric Processing Privacy Code 2025 (Privacy Act 2020) — "
        "biometric workplace attendance prohibited"
    ),
}


def _prohibited_citation_for(jurisdiction: str) -> str | None:
    norm = jurisdiction.strip().upper()
    if not norm:
        return None
    if norm in _PROHIBITED_CITATIONS:
        return _PROHIBITED_CITATIONS[norm]
    if "-" in norm:
        prefix, rest = norm.split("-", 1)
        if rest and prefix in _PROHIBITED_CITATIONS:
            return _PROHIBITED_CITATIONS[prefix]
    return None


def biometric_rules_for(jurisdiction: str) -> BiometricRules:
    """The encoded posture, or a refusal — never a default."""
    norm = jurisdiction.strip().upper()
    if norm == "US-CA":
        return _CALIFORNIA
    if norm == "CA-QC":
        return _QUEBEC
    if norm == "AU" or (norm.startswith("AU-") and len(norm) > 3):
        return BiometricRules(
            jurisdiction=norm,
            consent_mode="written_release",
            requires_written_release=True,
            retention_after_separation_days=30,
            citation=_AUSTRALIA_CITATION,
            reference_doc="docs/reference/biometric-attendance.md",
            recheck_by=date(2027, 6, 1),
            prohibited=False,
            requires_cai_declaration_days=0,
        )
    prohibited_citation = _prohibited_citation_for(norm)
    if prohibited_citation is not None:
        raise BiometricProhibitedError(
            f"biometric attendance processing is prohibited in jurisdiction "
            f"{jurisdiction!r}: {prohibited_citation}"
        )
    raise UnknownBiometricJurisdiction(
        f"no encoded biometric posture for jurisdiction {jurisdiction!r}; "
        "refusing to enable face matching rather than defaulting to "
        "California's notice-mode rules. See "
        "docs/reference/biometric-attendance.md for the encoding standard."
    )


def biometric_posture_for(jurisdiction: str | None) -> dict[str, Any]:
    """Read-only jurisdiction posture summary for Property Config UI & API
    responses — never raises."""
    if jurisdiction is None or not jurisdiction.strip():
        return {
            "status": "unknown",
            "requires_written_release": False,
            "requires_cai_declaration_days": 0,
            "citation": None,
        }
    prohibited_citation = _prohibited_citation_for(jurisdiction)
    if prohibited_citation is not None:
        return {
            "status": "prohibited",
            "requires_written_release": False,
            "requires_cai_declaration_days": 0,
            "citation": prohibited_citation,
        }
    try:
        rules = biometric_rules_for(jurisdiction)
    except UnknownBiometricJurisdiction:
        return {
            "status": "unknown",
            "requires_written_release": False,
            "requires_cai_declaration_days": 0,
            "citation": None,
        }
    return {
        "status": "allowed",
        "requires_written_release": rules.requires_written_release,
        "requires_cai_declaration_days": rules.requires_cai_declaration_days,
        "citation": rules.citation,
    }


def property_biometric_effective(
    kiosk_auth_mode: str,
    biometric_enabled: bool,
    settings_biometric_enabled: bool,
) -> bool:
    """Whether a property's kiosk auth configuration permits biometric processing
    (before jurisdiction & CAI declaration checks).

    - Photo-free modes (`pin`, `badge_nfc`) ALWAYS disable biometrics.
    - `biometric_opt_in` honors the property's explicit `biometric_enabled` flag
      independently of the deployment-wide default.
    - `photo_audit` (legacy default) honors either the property toggle or the
      deployment-wide `USALI_BIOMETRIC_MATCHING_ENABLED` flag for backwards
      compatibility with existing US-CA deployments.
    """
    if kiosk_auth_mode in ("pin", "badge_nfc"):
        return False
    if kiosk_auth_mode == "biometric_opt_in":
        return bool(biometric_enabled)
    return bool(biometric_enabled or settings_biometric_enabled)


def cai_declaration_satisfied(
    rules: BiometricRules,
    declaration_date: date | None,
    *,
    today: date | None = None,
) -> bool:
    """True if the jurisdiction requires no CAI declaration waiting period or if
    the declared date is at least `requires_cai_declaration_days` in the past."""
    if rules.requires_cai_declaration_days <= 0:
        return True
    if declaration_date is None:
        return False
    as_of = today or date.today()
    return as_of >= declaration_date + timedelta(days=rules.requires_cai_declaration_days)
