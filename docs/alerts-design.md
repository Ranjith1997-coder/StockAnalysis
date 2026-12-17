# Dashboard alerts (Telegram stays as the phone notification channel)

Status: **design for review** · 2026-12-17 · Goal: every alert (intraday,
positional, live-options, paper, system) is stored and readable in the
dashboard; **Telegram remains the push channel to the phone** for alerts
(especially crashes / immediate-attention items) and its existing bot
commands.

**Web Push is not used.** It is a separate browser mechanism (service worker +
VAPID keys + HTTPS PWA) that would replace Telegram for phone notifications.
Not needed while Telegram is kept; nothing in this design depends on it.

---

## 1. What changes vs today

Today all producers call `TELEGRAM_NOTIFICATIONS.send_notification(...)` /
`send_live_options_notification(...)`, which write to Redis stream
`notification:jobs` (`chat_type` intraday | positional | live_options, HTML
message, `message_type`, `symbol`, `timestamp`, `maxlen=1000`).
`notification-service` consumes it (group `notifier`) and sends to Telegram.
Nothing is persisted — the dashboard has no alert history.

Target: **keep that pipeline exactly as is** (Telegram delivery unchanged), and
make `notification-service` also act as the **alert store/writer**:

```
 producers ──► notification:jobs ──► notification-service (= alert hub)
                                        ├─ classify kind + priority
                                        ├─ HTML → plain text + sanitised html
                                        ├─ dedupe hash, persist data/alerts.db
                                        └─ send Telegram (existing behaviour, unchanged)
                                                │ shared SQLite (WAL), read-only
                                                ▼
                                      stockanalysis-ui
                                        ├─ GET /api/v1/alerts (+ summary, read/ack)
                                        ├─ SSE unread counts + instant `alerts:new` event
                                        └─ UI: bell badge, Alerts tab, in-app toast
```

No new services, no HTTPS/VAPID/PWA, no changes to producers required (an
optional `priority`/`kind`/`link` field can be added incrementally).

---

## 2. Data model (`data/alerts.db`, SQLite WAL)

```sql
CREATE TABLE alerts (
  id           INTEGER PRIMARY KEY AUTOINCREMENT,
  ts           TEXT NOT NULL,             -- IST ISO timestamp
  kind         TEXT NOT NULL,             -- intraday|positional|live_options|paper|system
  priority     TEXT NOT NULL,             -- CRITICAL|HIGH|MEDIUM|LOW|INFO
  source       TEXT,                      -- message_type
  symbol       TEXT,
  title        TEXT NOT NULL,             -- first line (plain text)
  body_text    TEXT NOT NULL,             -- HTML stripped/unescaped, newlines kept
  body_html    TEXT,                      -- sanitised HTML (optional rich render)
  payload_json TEXT,                      -- structured fields if supplied
  link_json    TEXT,                      -- optional {page, symbol, position_id}
  dedupe_hash  TEXT,
  dup_count    INTEGER NOT NULL DEFAULT 1,
  read         INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX idx_alerts_ts ON alerts(ts DESC);
CREATE INDEX idx_alerts_kind_read ON alerts(kind, read, ts DESC);
```

- Retention: 365 days (monthly prune; `data/*.db` already in the backup
  script).
- **XSS safety:** the UI renders `body_text` with `white-space: pre-wrap`
  (no `dangerouslySetInnerHTML`). `body_html` stays for optional future rich
  rendering.
- Dedupe: `dedupe_hash = sha256(kind|symbol|source|normalised first 120 chars)`;
  same hash inside 10 minutes increments `dup_count` on the newest row
  (Telegram still receives every message as today — dedupe affects the
  dashboard inbox only).
- `read` is global (single operator).

---

## 3. Classification and priority

Derived from existing stream fields; optional producer overrides (`kind`,
`priority`, `title`, `dedupe_key`, `link`) added first at: paper trading
(entry/exit, with `{page: "positions"}` link), watchdog, orchestrator crash
handler, resource monitor, Sensibull auth, premarket report.

| Source / chat_type | kind | Default priority | Telegram |
|---|---|---|---|
| `message_type=crash`, `shutdown`, service down/restart | system | CRITICAL | unchanged |
| watchdog reconnect/degraded, feed stalled | system | CRITICAL | unchanged |
| DQ HALT / stale options agg / expired chain / capture failure | system | HIGH–CRITICAL | unchanged |
| disk/memory/battery, LLM budget, Sensibull auth expiry | system | HIGH | unchanged |
| paper entry / exit | paper | MEDIUM / HIGH | unchanged |
| `chat_type=live_options` | live_options | MEDIUM | unchanged |
| `chat_type=positional`, report / premarket / daily | positional | MEDIUM | unchanged |
| `chat_type=intraday`, general analysis results | intraday | LOW/MEDIUM | unchanged |

Telegram keeps firing for every message exactly as today — nothing is muted.
When the hub sends to Telegram it forwards the **original HTML message**
unchanged (existing sanitiser/retry/dead-letter untouched).

---

## 4. API (all under `/api/v1`, session-authenticated; writes CSRF)

| Method | Path | Purpose |
|---|---|---|
| GET | `/alerts?kind=&priority=&unread=1&symbol=&q=&before_id=&limit=50` | inbox page, newest first, keyset pagination |
| GET | `/alerts/summary` | unread total, unread per kind, highest unread priority, latest id |
| POST | `/alerts/{id}/read` | mark one read |
| POST | `/alerts/read-all` (`{kind?}`) | mark all / one kind read |
| POST | `/alerts/ack` (`{ids:[...]}`) | batch |
| (SSE) | existing `/api/v1/stream` | snapshot gains `alerts_unread` + `latest_alert_id`; hub publishes Redis `alerts:new`, UI emits `event: alert` for instant badge/toast |

---

## 5. Dashboard UI

- **Top bar**: bell icon with unread count (red dot if CRITICAL unread). Click
  opens the Alerts tab. New alert while the dashboard is open → in-app toast
  (6 s, category colour, title, symbol) + optional sound toggle.
- **Alerts tab** (nav: Overview · Positions · Market · Decisions · **Alerts** ·
  Research · Config · Audit · Logs):
  - Header: unread count, **Mark all read**; filter chips All · System · Paper ·
    Intraday · Positional · Live options · Unread only; symbol search; date
    grouped list (same style as trade history).
  - Alert card: priority pill (CRITICAL red, HIGH amber, MEDIUM sky, LOW/INFO
    slate), kind pill, time `HH:MM:SS`, date group header, symbol chip (opens
    Market tab for that index), bold title, body text (multi-line, collapsed
    after 6 lines), `×N duplicates` badge, **Mark read**, **Open** deep link
    (Positions / Market / Decisions expanded row).
  - Unread accent bar on cards; URL-hash filters (`#alerts?kind=system`).
  - Refresh every 10 s + instant SSE `alert` event.
- **Optional later**: Settings section for sound on/off; no push settings
  needed.

---

## 6. Implementation slices

| Slice | Work | Effort | Acceptance |
|---|---|---|---|
| **AL-1** | Hub in `notification-service`: classify/convert HTML→text, persist `alerts.db`, dedupe/dup_count, keep Telegram path identical; add `alerts_unread`/`latest_alert_id` to SSE snapshot; Redis `alerts:new` publish; UI service read models + API (`/alerts`, `/alerts/summary`, read/read-all); Alerts tab + bell + toast; optional producer priority/link fields at high-value call sites | 1.5–2 d | Every alert type from a live session appears in the Alerts tab, survives restart, filters/read work; Telegram messages identical to before; dedupe collapses repeats (`×N`) |

Everything in the earlier Web Push / PWA / Telegram-retirement design is
**dropped** (Telegram stays; `/enctoken` unused as noted).

---

## 7. Tests and ops

- Hub: HTML→text conversion (entities, `<br>`, `<b>`, code), classification
  table cases, dedupe window + `dup_count`, Telegram send path unchanged
  (mocked), SQLite WAL read/write.
- API/UI: list filters/pagination, summary counts, read/read-all, 401/403/422,
  SSE unread counts, toast/bell.
- Smoke: `alerts.db` readable, `GET /api/v1/alerts/summary` 200.
- Backup: `data/*.db` covers `alerts.db`; monthly prune older than 365 days.
- No new dependencies (uses sqlite3 + existing redis/requests); no HTTPS or
  VAPID changes.
