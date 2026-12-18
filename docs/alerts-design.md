# Dashboard alerts with selective Telegram escalation — complete design

> **Status 2026-12-18 — superseded in part.** Alerts persist **structured `payload_json` v2 only** (`lib/alert_payload.py`); `alerts.db` no longer stores rendered `body_text`/`body_html` (legacy values cleared; columns scheduled for drop). Telegram is **ops-only** (`system` CRITICAL/HIGH + ops action_required) to the single **Stock Notification Channel** via `TELEGRAM_OPS_TOKEN/CHAT_ID`; trading/signal/positional/paper/session alerts are dashboard-only. Dashboard Intraday/Positional tabs remain active. Sections below describing text storage, `ALERT_TELEGRAM_MODE=critical`, per-alert Telegram pills/preferences, and legacy intraday/positional/live-options bots are historical context — see `docs/operations-runbook.md`.

Status (historical): **AL-1 + AL-2: dashboard inbox for all alerts; Telegram escalation for system CRITICAL/HIGH + action_required only (`ALERT_TELEGRAM_MODE=critical`)** · 2026-12-17 · Goal: every alert (intraday,
positional, live-options, paper) is stored and presented in the dashboard;
**Telegram is reserved for outages and action-required events** (crash,
service down, watchdog/feed failure, data-quality HALT, resource/auth failures,
etc.). Routine alerts must stop going to Telegram.

Web Push / PWA is **not** part of this design. Telegram bot **commands**
(`/paper_*`, `/ltp`, …) are out of scope here and stay as they are; `/enctoken`
is unused.

---

## 1. What exists today

- 30+ producers call `TELEGRAM_NOTIFICATIONS.send_notification(...)` /
  `send_live_options_notification(...)`. These write to Redis stream
  `notification:jobs` (`chat_type`: intraday | positional | live_options;
  `message` HTML; `message_type`: general | live_options | startup | shutdown |
  report | crash | stale_data; `symbol`; `timestamp`; `maxlen=1000`), with a
  direct-HTTP Telegram fallback when Redis is unreachable.
- `notification-service` consumes the stream (group `notifier`) and **sends
  every message to Telegram/Discord**, with HTML sanitising, retries and
  dead-letter `notification:dead`.
- Nothing is persisted; the dashboard cannot show alerts; every alert — noisy
  intraday score notifications included — currently pings Telegram.

---

## 2. Target architecture

```
 producers ──► notification:jobs (stream, unchanged contract)
                      │ consumer group `notifier`
                      ▼
        notification-service = ALERT HUB
          ├─ build alert: kind, priority, title, body_text, routing
          ├─ dedupe/dup_count
          ├─ persist ──► data/alerts.db (SQLite WAL)
          │                alerts (incl. telegram_forward, telegram_sent, error)
          ├─ Redis publish `alerts:new` (UI SSE)
          └─ IF routing says escalate ──► Telegram (critical/action alerts only)
                     (existing sanitise/retry/dead-letter reused)
                      │ shared SQLite read-only
                      ▼
        stockanalysis-ui
          ├─ GET /api/v1/alerts, /alerts/summary; POST read / read-all / ack
          ├─ SSE: unread counts + instant `event: alert`
          └─ UI: bell badge, Alerts tab, in-app toast
```

Single hub inside `notification-service` (same unit): ingestion and Telegram
escalation keep working if the dashboard restarts; the stream consumer,
retries and dead-letter logic already live there. The UI only reads
`alerts.db` and reads Redis for the live event.

### 2.1 Routing decision (the core change)

Every alert gets `kind` and `priority`; the hub computes **`telegram_forward`**:

1. **Explicit producer tag wins.** Producers may pass optional fields through
   `notification:jobs`: `alert_kind`, `priority`, `action_required` (bool),
   `alert_title`, `link_json`. Action-required tags are applied at the few
   call sites that matter (see §3.3).
2. **Fallback classifier** by `message_type` / `chat_type` / text patterns for
   untagged producers.
3. **Routing policy** (configurable; default below):

| Kind / priority | Dashboard inbox | Telegram | Rationale |
|---|---|---|---|
| `system` CRITICAL (crash, shutdown, service down/restart, watchdog reconnect/degraded, feed stalled, DQ HALT, battery/disk critical, kill-switch failure) | yes | **YES** | outage / immediate attention |
| `system` HIGH (stale options agg, expired chain, capture failure, Sensibull auth expiry, LLM budget exhausted, margin-breach warning) | yes | **YES** | action likely required |
| `system` INFO/MEDIUM (startup, shutdown, daily summary) | yes | no | routine |
| `paper` HIGH (STOP_LOSS, kill-switch/exit, EXPIRY/SQUARE_OFF failures) | yes | **configurable, default OFF** (one toggle in Settings) | trade event; dashboard default |
| `paper` MEDIUM (entry, TARGET, SQUARE_OFF, EXPIRY_SETTLEMENT, manual close) | yes | no | routine trade log |
| `live_options` (all) | yes | no | dashboard |
| `positional` (reports, premarket, daily) | yes | no | dashboard |
| `intraday` (analysis score alerts) | yes | no | dashboard (the noisiest channel) |

4. `ALERT_TELEGRAM_MODE` env (safe rollout, §6):
   `all` (current behaviour; used during AL-1 validation) → **`critical`**
   (target: only rows with `telegram_forward=true`) → `off`.
5. **Direct-HTTP fallback in `Notification.py`** currently bypasses the hub
   and sends any alert straight to Telegram when Redis is down. Change: the
   fallback may send only `message_type in ("crash", "stale_data")`; all other
   messages are dropped with a log (they would have gone to the dashboard
   anyway; no routine leakage to Telegram).
6. **Dedicated Telegram target for critical alerts**: new
   `TELEGRAM_ALERTS_TOKEN` / `TELEGRAM_ALERTS_CHAT_ID` (fallback to the
   positional bot token/chat during transition). When the intraday/positional
   bots are retired, the ops/critical channel remains. Format: original
   message unchanged (HTML), prefixed `🚨` when CRITICAL.

### 2.2 Delivery guarantees

- Telegram escalation is **only** for forwarded alerts; dead-letter
  `notification:dead` now means "a critical alert Telegram delivery failed"
  and is visibly counted in `/alerts/summary`.
- Alert row is committed **before** Telegram is attempted; `telegram_sent` /
  `telegram_error` recorded after so the dashboard shows delivery status and
  a failed critical escalation is obvious (red badge on the alert).
- If the Telegram send fails after retries, the alert stays in the inbox and
  a single fallback attempt via direct HTTP is allowed for CRITICAL only.
- No producer is blocked by push failure; failures logged to `push_log`…
  (name in schema: `telegram_log`).

---

## 3. Classification, tagging and data model

### 3.1 Alert kinds and priority inference

`kind`: `system | paper | live_options | positional | intraday`.
Priority: `CRITICAL | HIGH | MEDIUM | LOW | INFO`.

Inference for untagged messages:

- `message_type=crash` → system/CRITICAL; `stale_data` → system/HIGH;
  `shutdown`/`startup` → system/INFO; `report` → positional/MEDIUM.
- `chat_type=live_options` → live_options/MEDIUM.
- Text keywords (case-insensitive) upgrade system alerts: `watchdog`,
  `reconnect`, `degraded`, `stalled`, `traceback`, `crashed`, `down` →
  CRITICAL; `stale`, `expired`, `auth`, `battery`, `disk`, `budget` → HIGH.
- `chat_type=positional` → positional/MEDIUM; `chat_type=intraday` →
  intraday/LOW–MEDIUM.
- Paper trading messages are tagged explicitly (they share `chat_type` with
  intraday/positional today); untagged fallback: text prefix `"Paper"`/
  `"POSITION"`/`"EXIT"` → paper.

### 3.2 Explicit tagging (new lightweight API)

Add to `lib/notification/Notification.py`:

```python
def notify_alert(message, *, kind="intraday", priority="MEDIUM",
                 symbol=None, action_required=False, title=None,
                 link=None, message_type="general") -> bool:
    # writes notification:jobs with alert_kind, priority, action_required,
    # alert_title, link_json (keeps message/parse_mode/chat_type compatible)
```

`send_notification` / `send_live_options_notification` keep working
(back-compat; the hub classifies them). New fields are additive on the stream.

### 3.3 Producers to tag first (all are small edits)

| File | Events | kind / priority / action_required |
|---|---|---|
| `services/market_data/ws_watchdog.py` (via notifier callback) | reconnect, degraded, recovered, would-reconnect | system / CRITICAL / true |
| `services/market_data/main.py` + watchdog | feed stalls, startup failure | system / CRITICAL / true |
| `services/orchestrator/main.py` | crash handlers, unexpected exceptions, stale data | system / CRITICAL or HIGH / true |
| `services/resource_monitor/*` | disk/memory/battery, LLM budget | system / CRITICAL–HIGH / true |
| Sensibull auth / enctoken expiry alerts | expiry warning/failure | system / HIGH–CRITICAL / true |
| DQ/kill-switch/risk alerts (paper) | DQ HALT, daily loss limit hit, margin breach, flatten failure | system or paper / CRITICAL–HIGH / true |
| `services/paper_trading/main.py` | entry, exit (STOP_LOSS/TARGET/SQUARE_OFF/EXPIRY/MANUAL/RESET) | paper / MEDIUM–HIGH / false (link `{page:"positions"}`) |
| `lib/zerodha/live_options_engine.py` | live options alerts | live_options / MEDIUM / false |
| orchestrator intraday analysis notifications | score/priority alerts | intraday / LOW–MEDIUM / false |
| premarket / positional / daily report | reports | positional / MEDIUM / false |
| `services/volatility_engine`, `signal_intelligence`, `narrator`, `pinn_trainer` | info and reports | their kind / LOW–MEDIUM / false |

Untagged producers at launch remain safe: they are dashboard-only unless the
fallback classifier flags them system CRITICAL/HIGH.

### 3.4 Database (`data/alerts.db`, SQLite WAL, owned by the hub)

```sql
CREATE TABLE alerts (
  id                INTEGER PRIMARY KEY AUTOINCREMENT,
  ts                TEXT NOT NULL,           -- IST ISO
  kind              TEXT NOT NULL,           -- system|paper|live_options|positional|intraday
  priority          TEXT NOT NULL,
  source            TEXT,                    -- message_type
  symbol            TEXT,
  title             TEXT NOT NULL,
  body_text         TEXT NOT NULL,           -- HTML stripped/unescaped, newlines
  body_html         TEXT,                    -- sanitised original
  payload_json      TEXT,
  link_json         TEXT,                    -- {page, symbol, position_id}
  action_required   INTEGER NOT NULL DEFAULT 0,
  telegram_forward  INTEGER NOT NULL DEFAULT 0,  -- routing decision at ingest
  telegram_sent     INTEGER NOT NULL DEFAULT 0,
  telegram_error    TEXT,
  dedupe_hash       TEXT,
  dup_count         INTEGER NOT NULL DEFAULT 1,
  read              INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX idx_alerts_ts ON alerts(ts DESC);
CREATE INDEX idx_alerts_kind_read ON alerts(kind, read, ts DESC);
CREATE INDEX idx_alerts_escalation ON alerts(telegram_forward, telegram_sent);

CREATE TABLE alert_preferences (key TEXT PRIMARY KEY, value TEXT NOT NULL);
-- e.g. telegram.paper_exits = "off" | "on"; sound = "off"; dup_window_min = "10"

CREATE TABLE telegram_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, alert_id INTEGER,
  chat_type TEXT, ok INTEGER, status_code INTEGER, error TEXT
);
```

- Retention: alerts 365 d (monthly prune; `data/*.db` already in backups);
  `telegram_log` 30 d. `read` global (single operator).
- **XSS**: the UI renders `body_text` with `white-space: pre-wrap`; never
  renders raw HTML.
- Dedupe: `sha256(kind|symbol|source|normalised first 120 chars)`; same hash
  within 10 min increments `dup_count` on the newest row **for dashboard
  grouping only** — Telegram escalation is decided per message before dedupe
  so a repeat CRITICAL still escalates when appropriate (CRITICAL bypasses
  dedupe suppression).
- `link_json` examples: paper exit → `{page:"positions"}`; market alert →
  `{page:"market", symbol}`; decision alerts → `{page:"decision", id}`.

---

## 4. API (under `/api/v1`, session auth; writes CSRF)

| Method | Path | Purpose |
|---|---|---|
| GET | `/alerts?kind=&priority=&unread=1&escalated=1&symbol=&q=&before_id=&limit=50` | inbox list, newest first, keyset pagination (`escalated=1` = Telegram-forwarded) |
| GET | `/alerts/summary` | unread total, per-kind unread, highest unread priority, latest id, `escalation_pending`/`escalation_failed` counts |
| POST | `/alerts/{id}/read` | mark one read (idempotent) |
| POST | `/alerts/read-all` (`{kind?}`) | mark all / one kind read |
| POST | `/alerts/ack` (`{ids:[...]}`) | batch mark read |
| GET / PUT | `/alerts/preferences` | `telegram.paper_exits` on/off, in-app sound on/off (defaults off), dup window |
| POST | `/alerts/test-escalation` | sends a synthetic test alert marked action-required (verifies Telegram critical path) |

Existing SSE `/api/v1/stream`: snapshot gains `alerts_unread`,
`alerts_escalation_failed`, `latest_alert_id`; the hub publishes Redis
`alerts:new`, and the UI opens a lightweight subscriber to emit
`event: alert` for instant bell/toast.

---

## 5. Dashboard UI

- **Top bar**: bell icon + unread count; red dot if unread CRITICAL or a
  failed Telegram escalation. Click → Alerts tab. New alert while open → in-app
  toast (6 s, category colour, title, symbol) + subtle bell bounce; sound
  optional (Settings, default off).
- **Alerts tab** (nav: Overview · Positions · Market · Decisions · **Alerts** ·
  Research · Config · Audit · Logs):
  - Header: unread count, **Mark all read**, filter chips **All · System ·
    Paper · Intraday · Positional · Live options · Escalated · Unread**, symbol
    search, date-grouped list.
  - Card: priority pill (`CRITICAL` red, `HIGH` amber, `MEDIUM` sky,
    `LOW/INFO` slate), kind pill, `Telegram sent` / `Telegram failed` / no
    pill (dashboard-only), time, symbol chip (→ Market), bold title, body text
    (`white-space: pre-wrap`, collapsed after 6 lines), `×N duplicates`,
    **Mark read**, **Open** deep link (Positions / Market / Decisions row).
  - System CRITICAL/HIGH cards visually stand out (red/amber left border) so
    escalation-worthy items are obvious even in the inbox.
  - URL-hash filter state (`#alerts?kind=system&unread=1`); 10 s refresh +
    instant SSE `alert` event.
- **Settings → Alerts** (inside Config tab or Alerts header): toggle
  "Telegram also for paper exits" (default OFF), in-app sound (OFF), dup
  window, **Send test escalation** button (sends a synthetic system/CRITICAL
  alert through the hub → Telegram; shows that the critical path works).
- **Telegram bot commands** remain unchanged (separate from alerts); the
  Alerts tab is the place for history/context.

---

## 6. Rollout

| Slice | Work | Effort | Acceptance |
|---|---|---|---|
| **AL-1 — hub + inbox, Telegram unchanged** | Hub in `notification-service`: build alert record (kind/priority/title/body_text), explicit `notify_alert` tagging at critical producers, persist `alerts.db`, dedupe/dup_count, Redis `alerts:new`; `Notification.py` fallback tightened (direct HTTP only crash/stale_data); alerts API + read models; Alerts tab + bell + toast; SSE counts; preferences + test-escalation endpoint | ~2 d | One full session: every alert (intraday, positional, live-options, paper, system) visible in Alerts tab, survives restart, filters/read/dup work; Telegram still receives everything (`ALERT_TELEGRAM_MODE=all`) so inbox completeness can be cross-checked against Telegram; escalation flags correctly computed on each row (`telegram_forward` matches policy) while mode=all overrides sending |
| **AL-2 — selective Telegram** | Set `ALERT_TELEGRAM_MODE=critical`; hub forwards only `telegram_forward` rows (system CRITICAL/HIGH + action_required tags; paper exits per toggle) to the dedicated alerts chat; routine intraday/positional/live-options/paper alerts **no longer sent to Telegram**; dashboard shows `telegram_sent`/`failed` per alert; `TEST escalation` verifies critical path | ~0.5 d + 1 week observation | 1 week: Telegram receives **only** critical/action alerts; zero routine alerts in Telegram; inbox has all alerts; simulated/watchdog/crash test alert reaches Telegram; dashboard counts escalation failures = 0 |
| **AL-3 — cleanup** | Retire intraday/positional Telegram bot tokens (keep alerts bot/token for critical); update `.env.template`; docs/runbook; optionally drop dead Telegram paths for non-critical chat types | ~0.5 d | Telegram used solely for critical escalations; env keys pruned; runbook updated |

`ALERT_TELEGRAM_MODE` values: `all` (AL-1 validation, current behaviour),
`critical` (target), `off` (escalation disabled for maintenance).

---

## 7. Tests and operations

- Hub unit tests: HTML→text conversion (entities, `<br>`, `<b>`, `<code>`);
  classifier table (system crash/watchdog/stale/capture/auth, paper entry/exit,
  live_options, positional, intraday); `telegram_forward` policy matrix
  including paper-exit toggle and `ALERT_TELEGRAM_MODE`; dedupe window and
  `dup_count`; CRITICAL bypass; Telegram send mocked with route assertions
  (routine alerts do **not** call Telegram when mode=critical).
- API/UI tests: alerts list/filter/pagination, summary counts, read/read-all,
  401/403/422, SSE unread fields, test-escalation audit.
- `Notification.py` fallback test: Redis down → only crash/stale_data sent
  directly; routine dropped and logged.
- Smoke: `alerts.db` readable, `GET /api/v1/alerts/summary` 200, hub active.
- Ops: `data/alerts.db` covered by `data/*.db` backup; monthly prune via hub
  timer (or `scripts.archive_data`); alert-volume print per kind in hub log at
  session end to tune noise.
- Security: `body_text` only in UI (no raw HTML); `link_json` validated against
  allowlisted pages; Telegram tokens unchanged; preferences/actions audited.

---

## 8. Out of scope / decisions

- Web Push / PWA: explicitly not used (Telegram remains the phone channel for
  critical escalation only).
- Telegram bot **commands** stay as-is; retiring them (and `/enctoken`) is a
  separate decision — nothing in this design depends on Telegram for
  commands.
- In-app sound default OFF; paper-exit escalation default OFF (toggle in
  Settings).
