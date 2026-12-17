# Dashboard alerts + Web Push — complete design

Status: **design for review** · 2026-12-17 · Goal: every alert (intraday,
positional, live-options, paper, system) lands in the dashboard inbox; Web Push
to the phone only for crashes / items requiring immediate attention; then
retire Telegram (including its bot).

Owner decisions accepted: `/enctoken` is no longer used (no UI replacement
needed); push is reserved for crash/immediate-attention events; everything
else is dashboard-only.

---

## 1. Verdict

Feasible with the existing pipeline and no producer rewrites:

- All outbound alerts already converge on Redis stream **`notification:jobs`**
  (`chat_type` intraday | positional | live_options; `message_type`; HTML
  `message`; `symbol`; `timestamp`).
- `notification-service` already consumes that stream with retry + dead-letter
  logic. We **repurpose it into the alert hub**: persist every alert, keep
  sending Telegram during the dual-run, and send **Web Push** for critical
  events.
- The UI service reads the alert database (SQLite WAL) for the inbox/API and
  shows new alerts live. Web Push has an origin/HTTPS prerequisite: publish
  the UI over HTTPS with `tailscale serve` (one-time sudo) and switch
  `UI_HOST=127.0.0.1`, `UI_COOKIE_SECURE=1`.
- The 27 Telegram bot commands are either already in the UI (paper commands,
  market views, config/actions) or debug-only; with `/enctoken` out of use,
  nothing blocks retiring the bot.

---

## 2. Current pipeline (facts)

| Piece | Behaviour today |
|---|---|
| Producers | 30+ call sites call `TELEGRAM_NOTIFICATIONS.send_notification(message, parse_mode, symbol)` or `send_live_options_notification(...)`: orchestrator (startup/shutdown/crash/reports/intraday results), premarket report, paper trading (entry/exit/errors), live options engine, watchdog, volatility engine, narrator, premask, pinn trainer, signal intelligence, resource monitor (LLM budget) |
| `Notification.py` | writes to `notification:jobs` (`chat_type`, `message` HTML, `parse_mode`, `message_type`, `symbol`, `timestamp`, `maxlen=1000`); direct HTTP fallback if Redis down |
| `notification-service` | consumer group `notifier`; sanitises HTML, retries, dead-letter `notification:dead`; routes by `chat_type` to Telegram intraday/positional/live-options bots (or Discord) |
| Storage | **none** — only a 1,000-entry stream; nothing is readable later |
| Telegram bot | polling commands: paper_*, ltp/gainers/losers/watchlist/holidays/straddle/walls, status/version/sysstats/debug*, enctoken |

Consequences: alerts vanish after 1,000 messages; the dashboard cannot show
history; priority/source are not structured; `chat_type` alone cannot tell
"paper exit" from "intraday analysis result".

---

## 3. Target architecture

```
 producers ──► notification:jobs (unchanged stream)
                      │ consumer group `notifier`
                      ▼
            notification-service  =  ALERT HUB
            ├─ classify: kind, priority, title, body_text (HTML → text)
            ├─ dedupe (window hash) + rate limits (push only)
            ├─ persist  ──► data/alerts.db (SQLite WAL)
            │                  alerts, push_subscriptions, alert_preferences, push_log
            ├─ Web Push (pywebpush + VAPID) ──► push services ──► phone/browser
            └─ Telegram forwarder (dual-run only; disable flag)
                       │ shared SQLite (WAL)
                       ▼
            stockanalysis-ui (read-only on alerts tables; writes subscriptions/prefs)
            ├─ GET /api/v1/alerts..., /alerts/summary, POST read/ack
            ├─ GET/PUT /api/v1/alerts/preferences, /api/v1/push/subscribe|test
            ├─ SSE: alert event (Redis pub/sub `alerts:new`) + unread counts in snapshot
            └─ UI: bell badge, Alerts tab, toasts, Settings → Notifications
```

Why the hub lives in `notification-service` (not the UI): ingestion and push
must keep working even if the dashboard service restarts; the existing
consumer group, retries and dead-letter logic stay in one place. `pywebpush`
is added to `requirements.txt`. SQLite WAL allows the UI to read while the hub
writes; the UI only writes `push_subscriptions` / `alert_preferences` (low
rate, `busy_timeout`).

---

## 4. Data model (`data/alerts.db`, SQLite WAL)

```sql
CREATE TABLE alerts (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  ts           TEXT NOT NULL,             -- IST ISO timestamp
  kind         TEXT NOT NULL,             -- intraday|positional|live_options|paper|system
  priority     TEXT NOT NULL,             -- CRITICAL|HIGH|MEDIUM|LOW|INFO
  source       TEXT,                      -- message_type (general/crash/report/stale_data/...)
  symbol       TEXT,
  title        TEXT NOT NULL,             -- first line, plain text
  body_text    TEXT NOT NULL,             -- HTML stripped/unescaped, line breaks kept
  body_html    TEXT,                      -- original (sanitised) HTML for optional rich render
  payload_json TEXT,                      -- structured fields if producer supplied them
  link_json    TEXT,                      -- optional deep link {page, symbol, position_id}
  dedupe_hash  TEXT,
  read         INTEGER NOT NULL DEFAULT 0,
  pushed       INTEGER NOT NULL DEFAULT 0,
  push_error   TEXT
);
CREATE INDEX idx_alerts_ts ON alerts(ts DESC);
CREATE INDEX idx_alerts_kind_read ON alerts(kind, read, ts DESC);

CREATE TABLE push_subscriptions (
  id           TEXT PRIMARY KEY,          -- sha256(endpoint) truncated
  endpoint     TEXT NOT NULL UNIQUE,
  p256dh       TEXT NOT NULL,
  auth         TEXT NOT NULL,
  user_agent   TEXT,
  created_at   TEXT NOT NULL,
  last_ok_at   TEXT,
  last_fail_at TEXT,
  active       INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE alert_preferences (
  key          TEXT PRIMARY KEY,          -- e.g. "push.kind.system", "push.kind.paper", "quiet_hours"
  value        TEXT NOT NULL
);

CREATE TABLE push_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts TEXT, alert_id INTEGER, subscription_id TEXT, ok INTEGER, status_code INTEGER, error TEXT
);
```

Retention: alerts 365 days (monthly prune; old days can be archived with the
existing archiver); `push_log` 30 days; subscriptions until 404/410 from the
push service or manual removal.

**HTML → storage**: the hub converts the Telegram HTML to plain text for
`body_text` (`<br>`/`<p>` → newlines, `<b>` stripped, entities unescaped) and
keeps a sanitised `body_html` (`b, strong, i, em, u, code, pre, a, br`). The
UI renders `body_text` with `white-space: pre-wrap` — **no
`dangerouslySetInnerHTML`**, so arbitrary HTML in alerts can never execute
(XSS-safe). Optional rich mode later can render the allowlisted HTML.

---

## 5. Classification and priority

The hub derives `kind` and `priority` from existing fields, then optional
producer-supplied overrides (`kind`, `priority`, `title`, `dedupe_key`,
`link` fields added to `notification:jobs`; producers updated incrementally,
highest-value ones first):

| Source / chat_type | kind | Default priority |
|---|---|---|
| `message_type=crash`, `shutdown`, service-down / restart | system | **CRITICAL** |
| Watchdog reconnect / degraded / would-reconnect (enforce), feed stalled | system | **CRITICAL** |
| Data quality: stale options agg, expired chain, capture failure | system | HIGH (CRITICAL for HALT) |
| Resource monitor: disk/memory/battery, LLM budget exhausted | system | HIGH / CRITICAL |
| Sensibull auth expiry warning, enctoken refresh failure | system | HIGH |
| Startup / shutdown / daily report / positional premarket report | system / positional | INFO / MEDIUM |
| Paper trading entry / exit (STOP_LOSS, TARGET, SQUARE_OFF, EXPIRY_SETTLEMENT, manual close, kill-switch) | **paper** (new) | HIGH (exit) / MEDIUM (entry) |
| `chat_type=live_options` | live_options | MEDIUM |
| `chat_type=positional`, `message_type=report` | positional | MEDIUM |
| `chat_type=intraday`, `message_type=general` (analysis score alerts) | intraday | LOW/MEDIUM (per score/level text) |
| `stale_data` | system | HIGH |

Explicit tagging recommended at these call sites (small edits):
`services/paper_trading/main.py` (entry/exit with position id → `link_json`
`{page: "positions"}`), `ws_watchdog` + `market_data` (watchdog events),
`orchestrator` crash handler, `resource_monitor`, Sensibull auth alert,
premarket report. Everything else falls back to inference so no producer is
blocked.

**Dedupe / storms**: `dedupe_hash = sha256(kind|symbol|source|normalised
first 120 chars)`; within 10 minutes the alert is still stored (marked
duplicate) but **not pushed**; per-kind push ceiling (1/min, 10/hour) with
CRITICAL bypass; identical consecutive alerts within 60 s collapsed in the UI
(`×N` badge, count stored in `payload_json.duplicates`).

**Push policy (defaults, editable in UI preferences):**

| Category | Push default |
|---|---|
| system + CRITICAL (crash, watchdog reconnect/degraded, server/service down, feed stalled, DQ HALT, battery/disk critical) | **ON** |
| system + HIGH (stale feed, Sensibull auth, LLM budget, capture failure) | **ON** |
| paper exits (per position) | OFF (toggle available) |
| paper entries | OFF |
| positional report / daily report | OFF |
| intraday analysis alerts | OFF |
| live_options | OFF |

This matches the stated preference: Web Push for crashes / immediate-attention
items only; all other alerts live in the dashboard inbox. Quiet hours option
(e.g. 15:45–08:45) suppresses non-CRITICAL pushes.

---

## 6. Web Push (PWA) design

Prerequisites and components:

1. **HTTPS origin**: `sudo tailscale serve --bg 8787` (or `--bg https /`) →
   `https://<host>.<tailnet>.ts.net` with a valid cert. UI env becomes
   `UI_HOST=127.0.0.1`, `UI_COOKIE_SECURE=1`. (No public exposure; only
   tailnet devices can open the app, but push services deliver regardless of
   whether the phone is on the tailnet at the moment of delivery.)
2. **PWA assets** served by FastAPI from the static bundle: `manifest.webmanifest`
   (name, icons 192/512, `display: standalone`, `start_url: "/"`, theme),
   `sw.js` at root scope (`/sw.js`, `Service-Worker-Allowed: /`):
   - `push` event: `event.data.json()` → `showNotification(title, {body, tag: dedupe key, data:{url}})`; click → `clients.openWindow(url)`.
   - `notificationclick` → focus existing tab or open `/` (deep link
     `/#alerts` or `#decision=...`).
   - `pushsubscriptionchange` → re-subscribe and POST to `/api/v1/push/subscribe`.
3. **VAPID**: generate once (`npx web-push generate-vapid-keys` or
   `pywebpush` helper). Server env: `VAPID_PUBLIC_KEY`, `VAPID_PRIVATE_KEY`,
   `VAPID_SUBJECT=mailto:...`. Public key is returned by
   `GET /api/v1/push/key`.
4. **Subscription flow**: user opens Settings → Notifications → "Enable push on
   this device" → browser asks permission → `registration.pushManager.subscribe({userVisibleOnly:true, applicationServerKey})` → `POST /api/v1/push/subscribe` stores endpoint/p256dh/auth → `POST /api/v1/push/test` sends a test push.
   - Android Chrome: works from the browser; iOS Safari ≥ 16.4: user must
     "Add to Home Screen" and enable from the installed PWA.
5. **Sending** (hub, after DB commit): for each active subscription matching
   policy → `pywebpush.webpush(subscription_info, json.dumps(payload),
   vapid_private_key=..., vapid_claims={"sub": ...}, ttl=600)` where payload =
   `{id, kind, priority, title, body_text (first 240 chars), symbol, url:/#alerts}`.
   - 201/200 → `last_ok_at`; 404/410 → mark subscription inactive; other errors
     → `push_log`, retry 1× after 30 s; never block alert ingestion.
   - Cap payload; no secrets; CRITICAL messages sent with `urgency: high` and
     `tag` so the notification replaces duplicates.
6. **Server-down caveat**: Web Push is sent by the hub on the home box; if the
   box loses power/network it cannot push. Keep the external **healthchecks.io**
   dead-man heartbeat (existing `HEALTHCHECK_PING_URL` + phone/email alert) as
   the out-of-band alarm for "server itself is down". This replaces Telegram's
   only real advantage for outage alerts.

---

## 7. API (all under `/api/v1`, session-authenticated; writes also CSRF)

| Method | Path | Purpose |
|---|---|---|
| GET | `/alerts?kind=&priority=&unread=1&symbol=&q=&before_id=&limit=50` | inbox page (newest first, keyset pagination via `before_id`) |
| GET | `/alerts/summary` | counts: unread total, per-kind unread, highest unread priority |
| POST | `/alerts/{id}/read` | mark one read (idempotent) |
| POST | `/alerts/read-all` (body `{kind?}`) | mark all (or one kind) read |
| POST | `/alerts/ack` (`{ids:[...]}`) | batch ack |
| GET | `/push/key` | VAPID public key (for subscribe) |
| GET | `/push/status` | this session's subscriptions count, last delivery, test availability |
| POST | `/push/subscribe` (`{subscription}`) | store/refresh a device subscription |
| DELETE | `/push/subscribe` (`{endpoint}`) | remove device |
| POST | `/push/test` | send a test notification to current device |
| GET | `/alerts/preferences` / PUT | per-kind push toggles, quiet hours |
| (SSE) | existing `/api/v1/stream` | adds `alerts_unread` + latest alert id to every snapshot; hub publishes `alerts:new` on Redis, UI opens a lightweight pub/sub listener and emits `event: alert` for instant badge/toast |

Rules: single operator → `read` is global (one user). `alerts` reads come from
SQLite read-only connection (same pattern as trades); pagination by `id <
before_id`; `limit` 1–200; errors 422 invalid filter, 404 unknown id, 503 db
unavailable.

---

## 8. Dashboard UI

### 8.1 Top bar
- **Bell icon** with unread count badge (red dot for CRITICAL unread); click →
  Alerts tab (or drawer). The existing SSE snapshot includes `alerts_unread`;
  a pub/sub `alert` event triggers an in-app **toast** (top-right, 6 s,
  category colour, title, symbol) and — if the tab is open and permission
  granted — a browser `Notification` (avoid duplicate with a Web Push when the
  app is focused: hub sets `push` payload `tag=alert-<id>`; UI's in-app toast
  is sufficient while open).
- Optional subtle sound toggle in Settings (off by default).

### 8.2 Alerts tab (new nav item between Research and Config)
- Header: unread count, **Mark all read**, filter chips: All · System ·
  Paper · Intraday · Positional · Live options · Unread only; symbol search;
  date-grouped list (same visual language as trade history).
- Alert card: priority pill (`CRITICAL` red, `HIGH` amber, `MEDIUM` sky,
  `LOW/INFO` slate), kind pill, time `HH:MM:SS`, date group header, symbol
  chip (opens Market tab for that symbol), title (bold first line), body
  text (`whitespace-pre-wrap`, collapsed after 6 lines with "show more"),
  `×N duplicates` badge, actions: **Mark read**, **Open** → deep link
  (`{page: "positions"}` → Positions; `{page: "market", symbol}` → Market;
  `{page: "decision", id}` → Decisions expanded row).
- Read/unread styling: unread card has a left accent bar + brighter title;
  clicking a card marks it read; filters persist in URL hash
  (`#alerts?kind=system&unread=1`).
- Empty state, loading skeleton, auto-refresh every 10 s + instant via SSE.

### 8.3 Settings → Notifications (inside Config tab or new section)
- **This device**: status (subscribed/not), Enable push, Disable, Send test.
- **Push categories** toggles (defaults from §5): System & crashes (locked ON),
  Paper exits, Paper entries, Positional report, Intraday alerts, Live options.
- **Quiet hours** (start/end + CRITICAL override), duplicate collapse window.
- **Telegram dual-run indicator** (on/off) and when Telegram forwarding is
  disabled.

### 8.4 Mobile
Bell/badge and Alerts tab usable at 390 px; toast in-app; Web Push works when
installed as PWA (iOS: Add to Home Screen).

---

## 9. What replaces Telegram — checklist

| Telegram capability | Replacement |
|---|---|
| Intraday/positional/live-options message channels | Dashboard Alerts inbox + Web Push for critical subset |
| Paper commands (`/paper_positions`, `/paper_pnl`, `/paper_trades`, `/paper_export`, `/paper_close`, `/paper_config`, `/paper_reset`) | Positions tab (open + trade history + CSV), Config tab, Actions (close/flatten/pause/resume), Reset (later if needed) |
| Market commands (`/ltp`, `/gainers`, `/losers`, `/watchlist`, `/straddle`, `/walls`, `/holidays`) | Market tab (chain ladder/snapshot); gainers/losers/watchlist not needed for index-only paper |
| `/status`, `/version`, `/sysstats` | Overview (services, version/commit), Logs tab, Ops card |
| `/debug*` | Logs tab / remove (diagnostic only) |
| `/enctoken` | Not used — drop |
| Bot polling (`telegram.ext`) | Remove `bot_listener` / `init_telegram_bot` from orchestrator start-up when retiring |

Retirement mechanics: env flag `NOTIFY_TELEGRAM_ENABLED=0` in
`notification-service` (hub keeps persisting + push, skips Telegram send);
`ENABLE_TELEGRAM_BOT=0` stops the orchestrator bot; after two clean weeks
remove Telegram tokens from `.env`, delete the bot listener start-up call, and
eventually rename/retire Discord paths. Keep `notification:jobs` stream
contract unchanged throughout.

---

## 10. Phasing and effort

| Slice | Scope | Effort | Exit criteria |
|---|---|---|---|
| **AL-1 hub + storage** | Hub inside notification-service: parse HTML→text, classify kind/priority, persist `alerts.db`, dedupe/rate-limit, keep Telegram; UI read models + API (list/summary/read) + Alerts tab + bell + SSE unread/toast | 1–1.5 d | Every alert type from a live session appears in inbox and survives restart; Telegram still working (dual-run) |
| **AL-2 Web Push + PWA** | `tailscale serve` HTTPS, manifest + service worker, VAPID + `pywebpush`, subscriptions table, subscribe/test endpoints, hub push worker with policy/dedupe/retry, Settings UI, notification preferences | 1.5–2 d | Test push arrives on phone with app closed (Android + iOS PWA); CRITICAL watchdog/crash events push; routine alerts do not |
| **AL-3 Telegram retirement** | Env flags to disable Telegram forwarding/bot, dual-run comparison (2 weeks: counts per kind inbox vs Telegram, missed alerts = 0), external healthchecks phone alert for server-down, docs/runbook, remove tokens/bot start-up | 1 d + 2 weeks observation | One full week with Telegram off and zero missed actionable alerts; push delivery verified for critical rows |

---

## 11. Tests and operations

- **Hub tests**: HTML→text + XSS-safe conversion; classification table cases
  (crash, watchdog, paper exit, intraday, positional, live_options);
  dedupe hash & window; push policy toggles; rate limit; retry/404 handling
  (mock pywebpush); SQLite write/read concurrency.
- **API/UI tests**: alerts list pagination/filters/read/read-all; 401/403/422;
  summary counts; push subscribe/test (mock hub); SSE unread; component-level
  fallback states.
- **Ops**: `alerts.db` is included in the existing `data/*.db` backup script;
  add a monthly size/prune check to `research-archive` or the hub;
  smoke adds `alerts` table readable + `GET /api/v1/alerts/summary` 200.
- **Security**: VAPID private key only in `.env`; subscriptions treated as
  secrets; no arbitrary HTML rendering in the UI (plain text body only);
  push endpoint auth = session + CSRF; audit not required for mark-read but
  config/preferences changes are logged in audit.
- **Noise guard**: before enabling push, record 1 full session of alert volume
  by kind from the hub log; adjust thresholds/dedupe if > 10 pushes/day.

---

## 12. Open items / assumptions

1. HTTPS via `tailscale serve` on the server (needs one sudo command); UI then
   binds `127.0.0.1` with secure cookies. Push services allow delivery even
   when the phone is not on Tailscale; opening the alert link still requires
   Tailscale.
2. External healthchecks.io remains the alarm for server-down (Web Push cannot
   fire from a dead box).
3. `notification-service` is kept as the hub under its existing unit name
   (`stockanalysis-notification`); Telegram/Discord sending becomes a toggle
   and is removed after the dual-run.
4. Alert HTML from producers stays for Telegram during the transition; the
   dashboard stores derived plain text (primary) and sanitised HTML (optional
   future rich rendering).
