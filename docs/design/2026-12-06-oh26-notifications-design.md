# OH-26 Design — Notification Delivery (Slack, Email, SMS)

**Date:** 2026-12-06  
**Roadmap ID:** `OH-26`  
**Branch:** `feat/oh26-notifications`

## 1. Goal

Provide per-property and org-wide notification routing and delivery across Email, Slack, and SMS for operational digests, alerts, and approvals — strictly honoring the same disclosure suppression rules (`reporting._discloses`) as the API, behind a clean transport port with a zero-credential local mock adapter.

## 2. Schema (`v1a0notify`, `FORCE RLS`, `OrgScoped`)

- `notification_route`: per-property (`property_id` set) or org-wide (`property_id IS NULL`) channel subscription (`channel IN ('email', 'slack', 'sms')`, `event_type IN ('daily_digest', 'night_audit_flagged', 'ap_bill_approval', 'dscr_breach', 'mapping_exception')`, `recipient`, `recipient_name`, `is_active`).
- `notification_delivery_log`: **append-only** delivery audit trail (`REVOKE UPDATE, DELETE ON notification_delivery_log FROM usali_app`), recording every attempt with `status`, `provider`, `provider_message_id`, `disclosure_redacted`, and a strictly sanitized `body_preview`.

## 3. Transport Port & Disclosure Invariants

- `NotificationTransport` Protocol: `send(channel, recipient, subject, body) -> DeliveryOutcome`.
- `LocalMockTransport` (default when no external credentials are configured): deterministic, zero-network delivery (`provider="mock"`, `status="mock_sent"`).
- `SlackWebhookTransport`: real Slack incoming-webhook adapter (`httpx`) for live Slack channels when a webhook URL is explicitly provided.
- **Disclosure Safety:** `build_daily_digest_message` delegates to `performance.core_metrics`, `performance.labor_productivity`, and `performance.operating_profitability`. Whenever `labor.cost_suppressed` or `prof.gop_suppressed` is `True`, all labor-cost and labor-inclusive GOP/GOPPAR figures are replaced with `"Withheld (disclosure guard)"` and `disclosure_redacted=True` is persisted on the delivery log. No employee names or pay rates ever enter a notification payload or log.

## 4. API & UI

- `GET /api/notifications/routes`, `POST /api/notifications/routes`, `DELETE /api/notifications/routes/{route_id}`
- `GET /api/notifications/deliveries`
- `POST /api/notifications/dispatch/digest`, `POST /api/notifications/dispatch/test`
- `/notifications` UI workspace in the Accounting sidebar.
