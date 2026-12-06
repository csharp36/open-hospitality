# OH-10 Design — GOP-to-Net-Income Bridge & Debt Service Coverage (DSCR)

**Date:** 2026-12-06  
**Roadmap ID:** `OH-10` (Issue #12)  
**Branch:** `feat/oh10-gop-bridge-dscr`

## 1. Goal

Extend the operating statement below Gross Operating Profit (GOP) per USALI 12th ed.:

1. **Below-GOP Waterfall:** GOP → Management Fees (Schedule 10) → Non-Operating Fixed Charges (Property Taxes, Insurance, Rent / Schedule 11) → **EBITDA** → FF&E Reserve → **NOI (EBITDA Less Replacement Reserve)** → Interest Expense → Depreciation & Amortization → **Net Income (Pre-Tax)**.
2. **Per-Property Debt Schedule & DSCR:** Track active loan tranches (`property_debt_tranche`) with lender, balance, interest rate, monthly principal/interest, maturity, and optional lender DSCR covenant (`min_dscr_covenant`). Derive **DSCR = NOI ÷ Total Debt Service** with explicit covenant compliance status.
3. **Explicit Definitions & Provenance:** Every derived subtotal states its USALI formula verbatim, and every below-GOP line tags its provenance (`gl`, `policy`, `debt_schedule`, or `none`).

## 2. Schema (`u1a0bridge`, `FORCE RLS`, `OrgScoped`)

- `property_bridge_config` (PK `property_id`, composite FK `(org_id, property_id)`): below-GOP policy rates (`base_mgmt_fee_pct`, `incentive_mgmt_fee_pct`, `ffe_reserve_pct`), monthly fixed charges (`monthly_property_tax`, `monthly_insurance`, `monthly_rent_fixed`, `monthly_depreciation`), and `min_dscr_covenant`.
- `property_debt_tranche` (PK `tranche_id`, composite FK `(org_id, property_id)`): per-property debt facilities with principal, balance, annual interest rate, monthly principal/interest, start/maturity dates, and active flag.
- Extended `mapping/gl_accounts_usali.yaml` with standard below-GOP USALI accounts (`6100` Management Fees [Sched 10], `6200` Property Taxes & Insurance, `6300` Rent & Fixed Charges, `6400` FF&E Reserve, `6500` Interest Expense, `6600` Depreciation & Amortization [Sched 11]).

## 3. Invariants

- **GOP Parity & Disclosure Safety:** Starting GOP delegates strictly to `performance.operating_profitability`. If `gop_suppressed` is `True` (single-employee disclosure guard) or `gop` is `None` (ADR-010: no posted operating expenses), EBITDA, NOI, Net Income, and DSCR are withheld (`None`) — never inventing zeros or leaking a solo employee's pay rate.
- **GL-First Derivation:** Posted GL balances on `6100`–`6600` (and Schedule 10/11 accounts) always take precedence (`source = "gl"`); policy rates and debt-schedule amounts fill in transparently when GL entries have not yet been booked (`source = "policy"` / `"debt_schedule"`).
- **Exact Month Proration:** Fixed monthly amounts prorate by summing `1 / days_in_month(d)` over every day in `[from_date, to_date]`, yielding exact `1.0` for any full calendar month (28, 29, 30, or 31 days).
- **Zero-Denominator Safety:** `dscr` is `None` when `noi is None` or `total_debt_service <= 0`.
