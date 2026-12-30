"""Property configuration endpoints: room inventory, out-of-order rooms, and
fiscal calendar (issue #8).

Auth mirrors POST /api/departments: reads gate on `_require_readable_property`,
writes on `require_grants(ORG_ADMIN, PROPERTY_GM)` + `_require_onboardable_property`
(org_admin bypass; a GM confined to assigned properties). Every write emits one
AuditEvent. Confinement refuses with an authz 403 raised BEFORE any `session.add`,
so a refused write leaves nothing to roll back and — correctly — audits nothing;
there is no post-confinement operational refusal path here (unlike crm_api's
`crm_refresh_refused`).

Fail-loud reads: an unconfigured fiscal calendar, or a rooms-available window
reaching before the first inventory row, returns 409 with a named message
rather than a guess (adr-010).

Writes gate on `require_grants(ORG_ADMIN, PROPERTY_GM)` composed with
`_require_onboardable_property` (org_admin bypass; a GM confined to assigned
properties), and each write emits exactly one `AuditEvent`. The two upserts
(POST inventory, PUT fiscal-calendar) are implemented as an ORM
get-or-update rather than a Core `pg_insert(...).on_conflict_do_update(...)`:
automatic org_id stamping happens in the ORM `before_flush` hook, and a Core
insert bypasses that hook, so on an org != 1 session the row would fall back
to the column server-default org_id=1 and RLS `WITH CHECK` would then reject
the write — the same "Core insert bypasses the stamp" gap the K-pillar F3
finding fixed for ingestion.
"""

from datetime import UTC, date, datetime
import logging
import re
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from usali import detect, fiscal
from usali.billing_provider import BillingError
from usali.biometric_rules import (
    BiometricProhibitedError,
    UnknownBiometricJurisdiction,
    biometric_posture_for,
    biometric_rules_for,
)
from usali.auth import (
    ORG_ADMIN,
    PROPERTY_GM,
    Principal,
    request_session_factory,
    require_grants,
    require_operator,
)
from usali.fiscal import (
    FiscalCalendarNotConfigured,
    FiscalConfig,
    period_containing,
    periods_in_year,
    require_config,
    resolve_period,
)
from usali.inventory import (
    InventoryInconsistent,
    InventoryNotConfigured,
    rooms_available,
)
from usali.models import (
    ADR_ROOM_BASES,
    CALENDAR_TYPES,
    OOO_REASON_CODES,
    AuditEvent,
    FiscalCalendar,
    JournalEntry,
    OrgSubscription,
    OutOfOrderRoom,
    Property,
    PropertyDetectionAlias,
    PropertyStatConfig,
    RoomInventory,
    UsaliFinancialFact,
    UsaliLedgerBalanceFact,
    UsaliSegmentFact,
    UsaliStatisticFact,
)
from usali.workforce import (
    _require_onboardable_property,
    _require_readable_property,
    resolve_scope,
)

require_config_writer = require_grants(ORG_ADMIN, PROPERTY_GM)
require_property_creator = require_grants(ORG_ADMIN)

logger = logging.getLogger("usali.property_config")

_PROPERTY_ID_RE = re.compile(r"^[A-Z0-9_-]{2,16}$")
_COUNTRY_CODE_RE = re.compile(r"^[A-Z]{2}$")
_CURRENCY_RE = re.compile(r"^[A-Z]{3}$")
_LOCALE_RE = re.compile(r"^[a-z]{2,3}(-[A-Za-z0-9]{2,8})*$")

KioskAuthMode = Literal["pin", "badge_nfc", "photo_audit", "biometric_opt_in"]


def _normalize_biometric_notice_version(value: Any) -> Any:
    if value is None or not isinstance(value, str):
        return value
    stripped = value.strip()
    if not stripped:
        return None
    if len(stripped) > 50:
        raise ValueError("biometric_notice_version must be at most 50 characters")
    return stripped


def _validate_biometric_property_settings(
    wage_jurisdiction: str | None,
    kiosk_auth_mode: str,
    biometric_enabled: bool,
) -> None:
    if biometric_enabled and kiosk_auth_mode in ("pin", "badge_nfc"):
        raise HTTPException(
            status_code=422,
            detail=(
                f"biometric_enabled cannot be true when kiosk_auth_mode is "
                f"{kiosk_auth_mode!r}"
            ),
        )
    if biometric_enabled or kiosk_auth_mode == "biometric_opt_in":
        if not wage_jurisdiction:
            raise HTTPException(
                status_code=422,
                detail="wage_jurisdiction must be set before enabling biometrics",
            )
        try:
            biometric_rules_for(wage_jurisdiction)
        except (BiometricProhibitedError, UnknownBiometricJurisdiction) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc


def _normalize_country_code(value: Any) -> Any:
    if value is None or not isinstance(value, str):
        return value
    normalized = value.strip().upper()
    if not _COUNTRY_CODE_RE.match(normalized):
        raise ValueError("country_code must be a 2-letter uppercase ISO 3166-1 code")
    return normalized


def _normalize_currency(value: Any) -> Any:
    if value is None or not isinstance(value, str):
        return value
    normalized = value.strip().upper()
    if not _CURRENCY_RE.match(normalized):
        raise ValueError("currency must be a 3-letter uppercase ISO 4217 code")
    return normalized


def _normalize_locale(value: Any) -> Any:
    if value is None or not isinstance(value, str):
        return value
    stripped = value.strip()
    if not stripped or len(stripped) > 16 or not _LOCALE_RE.match(stripped):
        raise ValueError("locale must be a valid BCP 47 tag of at most 16 characters")
    return stripped


def _normalize_timezone(value: Any) -> Any:
    if value is None or not isinstance(value, str):
        return value
    stripped = value.strip()
    if not stripped or len(stripped) > 50:
        raise ValueError("timezone must be a valid IANA timezone name")
    try:
        ZoneInfo(stripped)
    except (ZoneInfoNotFoundError, KeyError, ValueError):
        raise ValueError(f"invalid IANA timezone: {stripped!r}") from None
    return stripped

router = APIRouter(prefix="/api/properties")


def _session(request: Request) -> Session:
    return request_session_factory(request)()


def _fiscal_config(session: Session, property_id: str) -> FiscalConfig | None:
    # Kept as a delegator rather than deleted: portal_api imports this name
    # directly, so removing it is not the local cleanup it looks like.
    return fiscal.config_for(session, property_id)


def _adr_room_basis(session: Session, property_id: str) -> str:
    row = session.get(PropertyStatConfig, property_id)
    return row.adr_room_basis if row is not None else "as_reported"


# ---- read models -----------------------------------------------------------

class InventoryRow(BaseModel):
    inventory_id: int
    effective_date: date
    total_rooms: int


class OooRow(BaseModel):
    ooo_id: int
    start_date: date
    end_date: date
    room_count: int
    reason_code: str
    note: str | None


class FiscalConfigModel(BaseModel):
    calendar_type: str
    fiscal_year_start_month: int
    week_start_weekday: int | None


class BiometricPostureModel(BaseModel):
    status: Literal["allowed", "prohibited", "unknown"]
    requires_written_release: bool
    requires_cai_declaration_days: int
    citation: str | None = None


class ConfigResponse(BaseModel):
    property_id: str
    name: str
    pms_source: str
    country_code: str = "US"
    currency: str = "USD"
    locale: str = "en-US"
    timezone: str = "America/Los_Angeles"
    wage_jurisdiction: str | None = None
    detection_aliases: list[str]
    inventory: list[InventoryRow]
    out_of_order: list[OooRow]
    fiscal_calendar: FiscalConfigModel | None
    adr_room_basis: str
    crm_ref: str | None = None
    kiosk_auth_mode: str = "photo_audit"
    biometric_enabled: bool = False
    biometric_notice_version: str | None = None
    punch_photo_retention_days: int = 90
    biometric_cai_declaration_date: date | None = None
    biometric_posture: BiometricPostureModel


@router.get("/{property_id}/config")
def get_config(
    property_id: str, request: Request,
    principal: Principal = Depends(require_operator),
) -> ConfigResponse:
    with _session(request) as session:
        _require_readable_property(session, resolve_scope(principal, session), property_id)
        prop = session.get_one(Property, property_id)
        aliases = (
            session.execute(
                select(PropertyDetectionAlias.match_phrase)
                .where(PropertyDetectionAlias.property_id == property_id)
                .order_by(PropertyDetectionAlias.alias_id)
            )
            .scalars()
            .all()
        )
        inv = session.execute(
            select(RoomInventory).where(RoomInventory.property_id == property_id)
            .order_by(RoomInventory.effective_date.desc())
        ).scalars().all()
        ooo = session.execute(
            select(OutOfOrderRoom).where(OutOfOrderRoom.property_id == property_id)
            .order_by(OutOfOrderRoom.start_date.desc())
        ).scalars().all()
        cfg = _fiscal_config(session, property_id)
        return ConfigResponse(
            property_id=property_id,
            name=prop.name,
            pms_source=prop.pms_source,
            country_code=prop.country_code,
            currency=prop.currency,
            locale=prop.locale,
            timezone=prop.timezone,
            wage_jurisdiction=prop.wage_jurisdiction,
            detection_aliases=list(aliases),
            inventory=[InventoryRow(inventory_id=r.inventory_id, effective_date=r.effective_date,
                                    total_rooms=r.total_rooms) for r in inv],
            out_of_order=[OooRow(ooo_id=b.ooo_id, start_date=b.start_date, end_date=b.end_date,
                                 room_count=b.room_count, reason_code=b.reason_code, note=b.note)
                          for b in ooo],
            fiscal_calendar=None if cfg is None else FiscalConfigModel(
                calendar_type=cfg.calendar_type,
                fiscal_year_start_month=cfg.fiscal_year_start_month,
                week_start_weekday=cfg.week_start_weekday),
            adr_room_basis=_adr_room_basis(session, property_id),
            crm_ref=prop.crm_ref,
            kiosk_auth_mode=prop.kiosk_auth_mode,
            biometric_enabled=prop.biometric_enabled,
            biometric_notice_version=prop.biometric_notice_version,
            punch_photo_retention_days=prop.punch_photo_retention_days,
            biometric_cai_declaration_date=prop.biometric_cai_declaration_date,
            biometric_posture=BiometricPostureModel(
                **biometric_posture_for(prop.wage_jurisdiction)
            ),
        )


class RoomsAvailableResponse(BaseModel):
    property_id: str
    start: date
    end: date
    room_nights: int


@router.get("/{property_id}/rooms-available")
def get_rooms_available(
    property_id: str, request: Request,
    start: date, end: date,
    principal: Principal = Depends(require_operator),
) -> RoomsAvailableResponse:
    if end < start:
        raise HTTPException(status_code=422, detail="end must not precede start")
    with _session(request) as session:
        _require_readable_property(session, resolve_scope(principal, session), property_id)
        try:
            nights = rooms_available(session, property_id, start, end)
        except (InventoryNotConfigured, InventoryInconsistent) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        return RoomsAvailableResponse(property_id=property_id, start=start, end=end,
                                      room_nights=nights)


class PeriodRow(BaseModel):
    key: str
    start: date
    end: date


@router.get("/{property_id}/fiscal-periods")
def get_fiscal_periods(
    property_id: str, request: Request,
    principal: Principal = Depends(require_operator),
    fiscal_year: int | None = None,
    period: str | None = None,
    on_date: Annotated[date | None, Query(alias="date")] = None,
) -> dict[str, list[dict[str, Any]]]:
    with _session(request) as session:
        _require_readable_property(session, resolve_scope(principal, session), property_id)
        try:
            cfg = require_config(_fiscal_config(session, property_id))
            if period is not None:
                start, end = resolve_period(cfg, period)
                return {"periods": [PeriodRow(key=period, start=start, end=end).model_dump()]}
            if on_date is not None:
                key = period_containing(cfg, on_date)
                start, end = resolve_period(cfg, key)
                return {"periods": [PeriodRow(key=key, start=start, end=end).model_dump()]}
            year = fiscal_year if fiscal_year is not None else date.today().year
            rows = [PeriodRow(key=k, start=s, end=e).model_dump()
                    for k, s, e in periods_in_year(cfg, year)]
            return {"periods": rows}
        except FiscalCalendarNotConfigured as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from None
        except ValueError as exc:  # malformed period key / out-of-range
            raise HTTPException(status_code=422, detail=str(exc)) from None


# ---- write models ------------------------------------------------------


class CreatePropertyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    property_id: str
    name: str
    pms_source: str
    wage_jurisdiction: str = "US-FEDERAL"
    country_code: str = "US"
    currency: str = "USD"
    locale: str = "en-US"
    timezone: str | None = None
    total_rooms: int | None = Field(default=None, ge=1, le=10000)
    calendar_type: Literal["calendar_month", "4-4-5"] | None = None
    fiscal_year_start_month: int = Field(default=1, ge=1, le=12)
    kiosk_auth_mode: KioskAuthMode | None = None
    biometric_enabled: bool = False
    biometric_notice_version: str | None = Field(default=None, max_length=50)
    punch_photo_retention_days: int | None = Field(default=None, ge=0, le=3650)
    biometric_cai_declaration_date: date | None = None

    @field_validator("biometric_notice_version", mode="before")
    @classmethod
    def _validate_biometric_notice_version(cls, value: Any) -> Any:
        return _normalize_biometric_notice_version(value)

    @field_validator("property_id", mode="before")
    @classmethod
    def _validate_property_id(cls, value: Any) -> Any:
        if not isinstance(value, str):
            return value
        normalized = value.strip().upper()
        if not _PROPERTY_ID_RE.match(normalized):
            raise ValueError(
                "property_id must be 2-16 characters of A-Z, 0-9, '_', or '-'"
            )
        return normalized

    @field_validator("name", mode="before")
    @classmethod
    def _validate_name(cls, value: Any) -> Any:
        if not isinstance(value, str):
            return value
        stripped = value.strip()
        if not stripped or len(stripped) > 200:
            raise ValueError("name must be between 1 and 200 characters")
        return stripped

    @field_validator("pms_source", mode="before")
    @classmethod
    def _validate_pms_source(cls, value: Any) -> Any:
        if not isinstance(value, str):
            return value
        normalized = value.strip().upper()
        allowed = {s.upper() for s in detect.supported_pms_sources()}
        if normalized not in allowed:
            raise ValueError(f"pms_source must be one of {sorted(allowed)}")
        return normalized

    @field_validator("wage_jurisdiction", mode="before")
    @classmethod
    def _validate_wage_jurisdiction(cls, value: Any) -> Any:
        if not isinstance(value, str):
            return value
        stripped = value.strip()
        if not stripped or len(stripped) > 20:
            raise ValueError(
                "wage_jurisdiction must be a non-empty string of at most 20 characters"
            )
        return stripped

    @field_validator("country_code", mode="before")
    @classmethod
    def _validate_country_code(cls, value: Any) -> Any:
        return _normalize_country_code(value)

    @field_validator("currency", mode="before")
    @classmethod
    def _validate_currency(cls, value: Any) -> Any:
        return _normalize_currency(value)

    @field_validator("locale", mode="before")
    @classmethod
    def _validate_locale(cls, value: Any) -> Any:
        return _normalize_locale(value)

    @field_validator("timezone", mode="before")
    @classmethod
    def _validate_timezone(cls, value: Any) -> Any:
        return _normalize_timezone(value)


class CreatePropertyResponse(BaseModel):
    property_id: str
    name: str
    pms_source: str
    wage_jurisdiction: str
    country_code: str
    currency: str
    locale: str
    timezone: str
    total_rooms: int | None
    calendar_type: Literal["calendar_month", "4-4-5"] | None
    fiscal_year_start_month: int | None
    kiosk_auth_mode: str
    biometric_enabled: bool
    biometric_notice_version: str | None
    punch_photo_retention_days: int
    biometric_cai_declaration_date: date | None


class UpdatePropertyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    pms_source: str | None = None
    detection_aliases: list[str] | None = None
    country_code: str | None = None
    currency: str | None = None
    locale: str | None = None
    timezone: str | None = None
    kiosk_auth_mode: KioskAuthMode | None = None
    biometric_enabled: bool | None = None
    biometric_notice_version: str | None = Field(default=None, max_length=50)
    punch_photo_retention_days: int | None = Field(default=None, ge=0, le=3650)
    biometric_cai_declaration_date: date | None = None

    @field_validator("biometric_notice_version", mode="before")
    @classmethod
    def _validate_biometric_notice_version(cls, value: Any) -> Any:
        return _normalize_biometric_notice_version(value)

    @field_validator("pms_source", mode="before")
    @classmethod
    def _validate_pms_source(cls, value: Any) -> Any:
        if value is None or not isinstance(value, str):
            return value
        normalized = value.strip().upper()
        allowed = {s.upper() for s in detect.supported_pms_sources()}
        if normalized not in allowed:
            raise ValueError(f"pms_source must be one of {sorted(allowed)}")
        return normalized

    @field_validator("country_code", mode="before")
    @classmethod
    def _validate_country_code(cls, value: Any) -> Any:
        return _normalize_country_code(value)

    @field_validator("currency", mode="before")
    @classmethod
    def _validate_currency(cls, value: Any) -> Any:
        return _normalize_currency(value)

    @field_validator("locale", mode="before")
    @classmethod
    def _validate_locale(cls, value: Any) -> Any:
        return _normalize_locale(value)

    @field_validator("timezone", mode="before")
    @classmethod
    def _validate_timezone(cls, value: Any) -> Any:
        return _normalize_timezone(value)

    @field_validator("detection_aliases")
    @classmethod
    def _validate_detection_aliases(cls, value: list[str] | None) -> list[str] | None:
        if value is None:
            return None
        if len(value) == 0:
            raise ValueError("detection_aliases must contain at least one alias")
        if len(value) > 20:
            raise ValueError("detection_aliases may contain at most 20 entries")
        deduped: list[str] = []
        seen: set[str] = set()
        for raw in value:
            trimmed = raw.strip()
            if not trimmed or len(trimmed) > 200:
                raise ValueError(
                    "each detection alias must be between 1 and 200 characters"
                )
            key = trimmed.casefold()
            if key not in seen:
                seen.add(key)
                deduped.append(trimmed)
        if not deduped:
            raise ValueError("detection_aliases must contain at least one alias")
        return deduped


class UpdatePropertyResponse(BaseModel):
    property_id: str
    name: str
    pms_source: str
    country_code: str
    currency: str
    locale: str
    timezone: str
    detection_aliases: list[str]
    kiosk_auth_mode: str
    biometric_enabled: bool
    biometric_notice_version: str | None
    punch_photo_retention_days: int
    biometric_cai_declaration_date: date | None


def _has_financial_history(session: Session, property_id: str) -> bool:
    for stmt in (
        select(UsaliFinancialFact.fact_id).where(
            UsaliFinancialFact.property_id == property_id
        ),
        select(UsaliStatisticFact.stat_fact_id).where(
            UsaliStatisticFact.property_id == property_id
        ),
        select(UsaliLedgerBalanceFact.ledger_fact_id).where(
            UsaliLedgerBalanceFact.property_id == property_id
        ),
        select(UsaliSegmentFact.segment_fact_id).where(
            UsaliSegmentFact.property_id == property_id
        ),
        select(JournalEntry.entry_id).where(
            JournalEntry.property_id == property_id
        ),
    ):
        if session.execute(stmt.limit(1)).scalar_one_or_none() is not None:
            return True
    return False


def _existing_other_pms_source(
    session: Session, property_id: str, new_pms: str
) -> str | None:
    for stmt in (
        select(UsaliFinancialFact.pms_source).where(
            UsaliFinancialFact.property_id == property_id,
            UsaliFinancialFact.pms_source != new_pms,
        ),
        select(UsaliStatisticFact.pms_source).where(
            UsaliStatisticFact.property_id == property_id,
            UsaliStatisticFact.pms_source != new_pms,
        ),
        select(UsaliSegmentFact.pms_source).where(
            UsaliSegmentFact.property_id == property_id,
            UsaliSegmentFact.pms_source != new_pms,
        ),
        select(UsaliLedgerBalanceFact.pms_source).where(
            UsaliLedgerBalanceFact.property_id == property_id,
            UsaliLedgerBalanceFact.pms_source != new_pms,
        ),
    ):
        found = session.execute(stmt.limit(1)).scalar_one_or_none()
        if found is not None:
            return found
    return None


class InventoryBody(BaseModel):
    effective_date: date
    total_rooms: int = Field(gt=0)


class OooBody(BaseModel):
    start_date: date
    end_date: date
    room_count: int = Field(gt=0)
    reason_code: str
    # Bounded to the column width (String(200)); an over-long note is a clean
    # 422 rather than an unhandled Postgres StringDataRightTruncation 500.
    note: str | None = Field(default=None, max_length=200)


class FiscalBody(BaseModel):
    calendar_type: str
    fiscal_year_start_month: int = Field(ge=1, le=12)
    week_start_weekday: int | None = Field(default=None, ge=0, le=6)


def _audit(session: Session, principal: Principal, action: str, property_id: str) -> None:
    session.add(AuditEvent(actor_subject=principal.subject, action=action,
                           resource_type="property", resource_id=property_id))


@router.post("", status_code=201)
def create_property(
    body: CreatePropertyRequest,
    request: Request,
    principal: Principal = Depends(require_property_creator),
) -> CreatePropertyResponse:
    effective_kiosk_auth_mode = (
        body.kiosk_auth_mode
        if body.kiosk_auth_mode is not None
        else ("photo_audit" if body.country_code == "US" else "pin")
    )
    effective_retention_days = (
        body.punch_photo_retention_days
        if body.punch_photo_retention_days is not None
        else (
            0
            if (
                body.country_code != "US"
                or effective_kiosk_auth_mode in ("pin", "badge_nfc")
            )
            else 90
        )
    )
    _validate_biometric_property_settings(
        body.wage_jurisdiction,
        effective_kiosk_auth_mode,
        body.biometric_enabled,
    )
    with _session(request) as session:
        if session.get(Property, body.property_id) is not None:
            raise HTTPException(
                status_code=409,
                detail=f"Property {body.property_id} already exists",
            )
        prop = Property(
            property_id=body.property_id,
            name=body.name,
            pms_source=body.pms_source,
            wage_jurisdiction=body.wage_jurisdiction,
            country_code=body.country_code,
            currency=body.currency,
            locale=body.locale,
            timezone=body.timezone or "America/Los_Angeles",
            kiosk_auth_mode=effective_kiosk_auth_mode,
            biometric_enabled=body.biometric_enabled,
            biometric_notice_version=body.biometric_notice_version,
            punch_photo_retention_days=effective_retention_days,
            biometric_cai_declaration_date=body.biometric_cai_declaration_date,
        )
        session.add(prop)
        try:
            session.flush()
        except IntegrityError:
            session.rollback()
            raise HTTPException(
                status_code=409,
                detail=f"Property {body.property_id} already exists",
            ) from None
        session.add(
            PropertyDetectionAlias(
                property_id=prop.property_id,
                pms_source=prop.pms_source,
                match_phrase=prop.name,
            )
        )
        if body.total_rooms is not None:
            session.add(
                RoomInventory(
                    property_id=prop.property_id,
                    effective_date=date(date.today().year, 1, 1),
                    total_rooms=body.total_rooms,
                )
            )
        if body.calendar_type is not None:
            db_calendar_type = (
                "445" if body.calendar_type == "4-4-5" else body.calendar_type
            )
            session.add(
                FiscalCalendar(
                    property_id=prop.property_id,
                    calendar_type=db_calendar_type,
                    fiscal_year_start_month=body.fiscal_year_start_month,
                    week_start_weekday=0 if db_calendar_type == "445" else None,
                )
            )
        _audit(session, principal, "property_created", prop.property_id)
        session.commit()

        response = CreatePropertyResponse(
            property_id=prop.property_id,
            name=prop.name,
            pms_source=prop.pms_source,
            wage_jurisdiction=prop.wage_jurisdiction or body.wage_jurisdiction,
            country_code=prop.country_code,
            currency=prop.currency,
            locale=prop.locale,
            timezone=prop.timezone,
            total_rooms=body.total_rooms,
            calendar_type=body.calendar_type,
            fiscal_year_start_month=(
                body.fiscal_year_start_month if body.calendar_type is not None else None
            ),
            kiosk_auth_mode=prop.kiosk_auth_mode,
            biometric_enabled=prop.biometric_enabled,
            biometric_notice_version=prop.biometric_notice_version,
            punch_photo_retention_days=prop.punch_photo_retention_days,
            biometric_cai_declaration_date=prop.biometric_cai_declaration_date,
        )

        # Best-effort per-property seat sync for active/trialing subscriptions
        # (OH-19): runs AFTER property creation has committed so a transient
        # billing provider outage never rolls back a new hotel property.
        billing_provider = getattr(request.app.state, "billing_provider", None)
        if billing_provider is not None and billing_provider.is_configured:
            sub = session.execute(select(OrgSubscription)).scalar_one_or_none()
            if (
                sub is not None
                and sub.stripe_subscription_id
                and sub.status in ("trialing", "active")
            ):
                total_properties = int(
                    session.execute(
                        select(func.count(Property.property_id))
                    ).scalar_one()
                )
                seats = max(1, total_properties)
                try:
                    billing_provider.update_subscription_quantity(
                        subscription_id=sub.stripe_subscription_id,
                        quantity=seats,
                    )
                    sub.property_seats = seats
                    sub.updated_at = datetime.now(UTC)
                    session.commit()
                except BillingError:
                    logger.warning(
                        "Failed to sync billing seat count after property_created "
                        "for org_id=%s",
                        sub.org_id,
                        exc_info=True,
                    )

        return response


@router.patch("/{property_id}")
def update_property(
    property_id: str,
    body: UpdatePropertyRequest,
    request: Request,
    principal: Principal = Depends(require_property_creator),
) -> UpdatePropertyResponse:
    with _session(request) as session:
        prop = session.get(Property, property_id)
        if prop is None:
            raise HTTPException(
                status_code=404, detail=f"Property {property_id} not found"
            )

        if body.pms_source is not None and body.pms_source != prop.pms_source.upper():
            new_pms = body.pms_source
            conflict = _existing_other_pms_source(session, property_id, new_pms)
            if conflict is not None:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"Cannot change pms_source for {property_id} to {new_pms}: "
                        f"promoted facts already exist under {conflict}"
                    ),
                )
            prop.pms_source = new_pms
            if body.detection_aliases is None:
                existing_aliases = (
                    session.execute(
                        select(PropertyDetectionAlias).where(
                            PropertyDetectionAlias.property_id == property_id
                        )
                    )
                    .scalars()
                    .all()
                )
                for alias in existing_aliases:
                    alias.pms_source = new_pms

        if body.currency is not None and body.currency != prop.currency.upper():
            if _has_financial_history(session, property_id):
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"Cannot change currency for {property_id} to {body.currency}: "
                        f"financial facts or journal entries already exist under {prop.currency}"
                    ),
                )
            prop.currency = body.currency

        if "kiosk_auth_mode" in body.model_fields_set and body.kiosk_auth_mode is None:
            raise HTTPException(
                status_code=422, detail="kiosk_auth_mode must not be null"
            )
        if (
            "biometric_enabled" in body.model_fields_set
            and body.biometric_enabled is None
        ):
            raise HTTPException(
                status_code=422, detail="biometric_enabled must be true or false"
            )
        if (
            "punch_photo_retention_days" in body.model_fields_set
            and body.punch_photo_retention_days is None
        ):
            raise HTTPException(
                status_code=422, detail="punch_photo_retention_days must not be null"
            )

        next_kiosk_auth_mode = (
            body.kiosk_auth_mode
            if body.kiosk_auth_mode is not None
            else prop.kiosk_auth_mode
        )
        next_biometric_enabled = (
            body.biometric_enabled
            if body.biometric_enabled is not None
            else prop.biometric_enabled
        )
        _validate_biometric_property_settings(
            prop.wage_jurisdiction,
            next_kiosk_auth_mode,
            next_biometric_enabled,
        )

        if body.country_code is not None:
            prop.country_code = body.country_code
        if body.locale is not None:
            prop.locale = body.locale
        if body.timezone is not None:
            prop.timezone = body.timezone
        if body.kiosk_auth_mode is not None:
            prop.kiosk_auth_mode = body.kiosk_auth_mode
        if body.biometric_enabled is not None:
            prop.biometric_enabled = body.biometric_enabled
        if "biometric_notice_version" in body.model_fields_set:
            prop.biometric_notice_version = body.biometric_notice_version
        if body.punch_photo_retention_days is not None:
            prop.punch_photo_retention_days = body.punch_photo_retention_days
        if "biometric_cai_declaration_date" in body.model_fields_set:
            prop.biometric_cai_declaration_date = body.biometric_cai_declaration_date

        if body.detection_aliases is not None:
            session.execute(
                delete(PropertyDetectionAlias).where(
                    PropertyDetectionAlias.property_id == property_id
                )
            )
            session.flush()
            for phrase in body.detection_aliases:
                session.add(
                    PropertyDetectionAlias(
                        property_id=property_id,
                        pms_source=prop.pms_source,
                        match_phrase=phrase,
                    )
                )

        _audit(session, principal, "property_updated", property_id)
        session.commit()

        aliases = (
            session.execute(
                select(PropertyDetectionAlias.match_phrase)
                .where(PropertyDetectionAlias.property_id == property_id)
                .order_by(PropertyDetectionAlias.alias_id)
            )
            .scalars()
            .all()
        )
        return UpdatePropertyResponse(
            property_id=prop.property_id,
            name=prop.name,
            pms_source=prop.pms_source,
            country_code=prop.country_code,
            currency=prop.currency,
            locale=prop.locale,
            timezone=prop.timezone,
            detection_aliases=list(aliases),
            kiosk_auth_mode=prop.kiosk_auth_mode,
            biometric_enabled=prop.biometric_enabled,
            biometric_notice_version=prop.biometric_notice_version,
            punch_photo_retention_days=prop.punch_photo_retention_days,
            biometric_cai_declaration_date=prop.biometric_cai_declaration_date,
        )


@router.post("/{property_id}/inventory", status_code=201)
def set_inventory(
    property_id: str, body: InventoryBody, request: Request,
    principal: Principal = Depends(require_config_writer),
) -> InventoryRow:
    with _session(request) as session:
        _require_onboardable_property(session, principal, property_id)
        # Upsert on (property_id, effective_date): a re-POST corrects the
        # count. ORM get-or-update (NOT a Core pg_insert) so the org_id
        # stamp applies via the before_flush hook on the INSERT path.
        row = session.execute(
            select(RoomInventory).where(
                RoomInventory.property_id == property_id,
                RoomInventory.effective_date == body.effective_date,
            )
        ).scalar_one_or_none()
        if row is None:
            row = RoomInventory(property_id=property_id, effective_date=body.effective_date,
                                total_rooms=body.total_rooms)
            session.add(row)
        else:
            row.total_rooms = body.total_rooms
        session.flush()  # populate row.inventory_id for the response
        _audit(session, principal, "property_inventory_set", property_id)
        session.commit()
        return InventoryRow(inventory_id=row.inventory_id, effective_date=row.effective_date,
                            total_rooms=row.total_rooms)


@router.post("/{property_id}/out-of-order", status_code=201)
def add_ooo(
    property_id: str, body: OooBody, request: Request,
    principal: Principal = Depends(require_config_writer),
) -> OooRow:
    if body.end_date < body.start_date:
        raise HTTPException(status_code=422, detail="end_date must not precede start_date")
    if body.reason_code not in OOO_REASON_CODES:
        raise HTTPException(status_code=422,
                            detail=f"reason_code must be one of {sorted(OOO_REASON_CODES)}")
    with _session(request) as session:
        _require_onboardable_property(session, principal, property_id)
        block = OutOfOrderRoom(property_id=property_id, start_date=body.start_date,
                               end_date=body.end_date, room_count=body.room_count,
                               reason_code=body.reason_code, note=body.note)
        session.add(block)
        session.flush()
        _audit(session, principal, "ooo_added", property_id)
        session.commit()
        return OooRow(ooo_id=block.ooo_id, start_date=block.start_date, end_date=block.end_date,
                      room_count=block.room_count, reason_code=block.reason_code, note=block.note)


@router.delete("/{property_id}/out-of-order/{ooo_id}", status_code=204)
def remove_ooo(
    property_id: str, ooo_id: int, request: Request,
    principal: Principal = Depends(require_config_writer),
) -> None:
    with _session(request) as session:
        _require_onboardable_property(session, principal, property_id)
        block = session.execute(
            select(OutOfOrderRoom).where(OutOfOrderRoom.ooo_id == ooo_id,
                                         OutOfOrderRoom.property_id == property_id)
        ).scalar_one_or_none()
        if block is None:
            raise HTTPException(status_code=404, detail="out-of-order block not found")
        session.delete(block)
        _audit(session, principal, "ooo_removed", property_id)
        session.commit()


@router.put("/{property_id}/fiscal-calendar")
def set_fiscal_calendar(
    property_id: str, body: FiscalBody, request: Request,
    principal: Principal = Depends(require_config_writer),
) -> FiscalConfigModel:
    if body.calendar_type not in CALENDAR_TYPES:
        raise HTTPException(status_code=422,
                            detail=f"calendar_type must be one of {sorted(CALENDAR_TYPES)}")
    is_445 = body.calendar_type == "445"
    if is_445 and body.week_start_weekday is None:
        raise HTTPException(status_code=422, detail="4-4-5 requires week_start_weekday")
    if not is_445 and body.week_start_weekday is not None:
        raise HTTPException(status_code=422,
                            detail="week_start_weekday only applies to a 4-4-5 calendar")
    with _session(request) as session:
        _require_onboardable_property(session, principal, property_id)
        # Upsert on the property_id PK: ORM get-or-update, same reasoning
        # as set_inventory above — a Core pg_insert bypasses the org_id
        # before_flush stamp.
        row = session.get(FiscalCalendar, property_id)
        if row is None:
            row = FiscalCalendar(property_id=property_id, calendar_type=body.calendar_type,
                                 fiscal_year_start_month=body.fiscal_year_start_month,
                                 week_start_weekday=body.week_start_weekday)
            session.add(row)
        else:
            row.calendar_type = body.calendar_type
            row.fiscal_year_start_month = body.fiscal_year_start_month
            row.week_start_weekday = body.week_start_weekday
        _audit(session, principal, "fiscal_calendar_set", property_id)
        session.commit()
        return FiscalConfigModel(calendar_type=body.calendar_type,
                                 fiscal_year_start_month=body.fiscal_year_start_month,
                                 week_start_weekday=body.week_start_weekday)


class StatConfigBody(BaseModel):
    adr_room_basis: str


@router.put("/{property_id}/stat-config")
def set_stat_config(
    property_id: str, body: StatConfigBody, request: Request,
    principal: Principal = Depends(require_config_writer),
) -> dict[str, str]:
    if body.adr_room_basis not in ADR_ROOM_BASES:
        raise HTTPException(status_code=422,
                            detail=f"adr_room_basis must be one of {sorted(ADR_ROOM_BASES)}")
    with _session(request) as session:
        _require_onboardable_property(session, principal, property_id)
        row = session.get(PropertyStatConfig, property_id)
        if row is None:
            row = PropertyStatConfig(property_id=property_id, adr_room_basis=body.adr_room_basis)
            session.add(row)
        else:
            row.adr_room_basis = body.adr_room_basis
        _audit(session, principal, "stat_config_set", property_id)
        session.commit()
        return {"adr_room_basis": body.adr_room_basis}


class CrmRefBody(BaseModel):
    # Bounded to Property.crm_ref's String(100); whitespace-only clears to None.
    crm_ref: str | None = Field(default=None, max_length=100)

    @field_validator("crm_ref", mode="before")
    @classmethod
    def _strip_or_none(cls, value: Any) -> Any:
        if isinstance(value, str):
            stripped = value.strip()
            return stripped or None
        return value


@router.put("/{property_id}/crm-ref")
def set_crm_ref(
    property_id: str, body: CrmRefBody, request: Request,
    principal: Principal = Depends(require_config_writer),
) -> dict[str, str | None]:
    with _session(request) as session:
        _require_onboardable_property(session, principal, property_id)
        prop = session.get_one(Property, property_id)
        prop.crm_ref = body.crm_ref
        _audit(session, principal, "crm_ref_set", property_id)
        session.commit()
        return {"crm_ref": prop.crm_ref}
