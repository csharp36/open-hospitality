# OH-28 — Implementation Plan

Design: [`../design/2026-12-06-oh28-bank-reconciliation-design.md`](../design/2026-12-06-oh28-bank-reconciliation-design.md)
ADR: [`../adr/adr-012-bank-aggregator-tokens.md`](../adr/adr-012-bank-aggregator-tokens.md)

## Tasks

1. **Schema & RLS (`q1a0bankrec`):** Add `BankConnection`, `BankAccount`, `BankTransaction`, and `BankMatch` to `models.py`, create migration `q1a0bankrec_bank_feeds_and_reconciliation.py`, register all 4 tables in all 5 RLS inventory suites, and add Plaid deployment settings to `config.py`.
2. **Port, Plaid adapter, and local mock:** Build `bank_provider.py`, `plaid_adapter.py`, `plaid_mock.py`, and `usali plaid-mock` CLI command.
3. **Sync, matching, and reconciliation engine:** Build `bank_reconciliation.py` (connect, revoke+disconnect, link account to property/GL, audited sync, deterministic auto-matcher, manual match/unmatch/exclude, candidate suggestions, derived period reconciliation).
4. **API & tests:** Build `bank_api.py` (`/api/bank`), mount in `server.py` (with injectable `bank_provider` seam), and test Plaid contract, product-scope pin, revocation-before-delete, auto/manual matching, period reconciliation, and 2-org FORCE RLS isolation.
5. **Frontend:** Add bank API types/client, build `BankPage.tsx` (`/bank`), add nav link in `Layout.tsx`, add bank-connections section/link on `IntegrationsPage.tsx`, and add unit tests.
6. **Roadmap & verification:** Update `docs/ROADMAP.md` and `.github/roadmap.yml` (OH-28 offline-complete / shipped in code with live Plaid preconditions noted), and run all verification gates.
