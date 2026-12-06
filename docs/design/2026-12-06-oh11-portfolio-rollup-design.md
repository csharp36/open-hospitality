# OH-11 Design — Portfolio Roll-Up Across Properties

**Date:** 2026-12-06  
**Roadmap ID:** `OH-11` (Issue #13)  
**Branch:** `feat/oh11-portfolio-rollup`

## 1. Goal

Deliver consolidated multi-property reporting across any in-scope subset of an organization's hotels:

1. **Consolidated USALI Operating Statement** summed across selected properties on a common `(major, sub_category, line_item)` structure.
2. **Rooms-weighted portfolio KPIs** (Occupancy, ADR, RevPAR, TRevPAR, plus GOPPAR & Non-Labor CPOR when complete and disclosable) derived from summed primitives — never unweighted property averages.
3. **Side-by-side ranked per-property breakdown** with direct drill-through to `/sos`, `/performance`, and `/gl`.
4. **Explicit fiscal-calendar mismatch handling** so combining properties on differing calendars (e.g., calendar-month vs. 4-4-5, or different fiscal start months) is always transparent and never silently misaligns periods.

## 2. Invariants & Guardrails

- **Zero schema migrations:** Pure read-side service over existing org-scoped tables under RLS + `resolve_scope(principal, session)`.
- **Rooms-weighted math (exact `Decimal`):** `occupancy = Σsold ÷ Σavail`, `adr = Σroom_rev ÷ Σadr_sold`, `revpar = Σroom_rev ÷ Σavail`, `trevpar = Σtotal_rev ÷ Σavail`.
- **ADR-010 honesty:** Portfolio `gop`, `goppar`, and `gop_margin` are published only when every stats-included property has posted operating expenses and none are disclosure-suppressed; otherwise portfolio GOPPAR is withheld (`None`) with an explicit reason while per-property rows still show what each property has.
- **Cross-property disclosure safety:** If ANY selected property has `gop_suppressed == True`, portfolio-level `gop`, `goppar`, `total_operating_expenses`, and `total_cpor` are withheld so comparing an N-property roll-up to an (N-1)-property roll-up can never act as a differencing oracle for a solo employee's pay rate.
- **Fiscal calendar mismatch transparency:** In explicit date-range mode (`from`+`to`), mismatched fiscal calendars surface an explicit warning banner while aligning on the shared calendar dates. In fiscal-period mode (`period=YYYY-Pnn`), each property resolves its own fiscal calendar dates, records `window_start`/`window_end`, flags `fiscal_calendars_aligned = False` if windows differ, and marks unconfigured properties cleanly without crashing or inventing zeros.

## 3. API & UI

- `GET /api/portfolio/rollup` (`from`+`to` XOR `period`, optional `properties=P1,P2` comma-separated or repeated query param).
- `/portfolio` page in the Accounting sidebar with property selector, date-range / fiscal-period switcher, mismatch warnings, rooms-weighted KPI bar, ranked per-property table with drill-through links, and Consolidated Operating Statement.
