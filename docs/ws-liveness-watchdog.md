# WebSocket Liveness Watchdog — Complete Design

Status: implemented locally, not yet deployed. Default mode is `observe`;
switch `WS_WATCHDOG_MODE=enforce` after one clean session.
Scope: market-data service, Zerodha WS1 (equity/index/futures) and WS2
(options). Later phases can reuse the same policy for other feeds.

Implementation map:
- `lib/zerodha/ws_watchdog.py` — pure policy, config, session state, backoff.
- `lib/zerodha/zerodha_analysis.py` — per-socket timestamps, `_ws_lock`,
  `force_reconnect_ws1/ws2/both`, `restart_tick_processor`, `socket_health`.
- `services/market_data/ws_watchdog.py` — watchdog thread, registry mirror,
  Telegram transitions.
- `services/market_data/main.py` — start/stop and heartbeat fields.
- `scripts/smoke_check.py` — `check_ws_ticks`.
- Tests: `tests/zerodha/test_ws_watchdog_policy.py`,
  `tests/zerodha/test_ws_watchdog_manager.py`,
  `tests/integration/test_ws_watchdog.py`.

## 1. Incident this design fixes

On 2026-12-14 the market was open, `ws1_connected` and `ws2_connected` both
reported `True`, `ws2_subs` was 380, yet:

- `tick_count` stayed at 33,533,599;
- `data:tick:*` and `data:options_agg:*` stopped updating at ~10:22;
- capture froze at 10:49;
- 27 entries were rejected as `stale_options_agg`;
- no `on_close` or `on_error` fired, so KiteTicker's own `reconnect=True`
  never triggered.

The socket was half-open: TCP looked alive, no data arrived. A process
restart at 11:00 restored the feed, but half the session was lost. There is
currently no actuator that turns "feed is stale" into "reconnect the socket".

A second defect found while tracing this: both sockets share `on_ticks`, and
that handler writes `shared.app_ctx.last_equity_tick_time` for WS1 **and**
WS2 ticks. A healthy options socket therefore masks a dead equity socket in
the debug commands and in any age calculation based on that field.

## 2. Goals and non-goals

Goals:

1. Detect a silent stall (connected but no ticks) within ~2 minutes.
2. Reconnect only the affected socket when possible; preserve the other
   socket, Stock objects, open-interest baselines and the tick processor.
3. Never fight the existing enctoken refresh, native KiteTicker reconnect or
   403 re-auth path.
4. Leave an auditable trail: structured logs, registry fields, Telegram
   transitions, smoke check.
5. Survive a full session without false positives on holidays, before open,
   after close, during the 09:00 enctoken refresh, or during the opening
   subscription window.

Non-goals:

- Replacing KiteTicker's native reconnect for real close/error events.
- Minting enctokens or logging in. Market-data must not invalidate the token
  used by the auth service.
- Restarting the whole process. A socket reconnect inside the same process is
  the point: `open_oi` baselines and the chain recorder state survive.
- Guaranteeing data during an exchange halt or a network outage.

## 3. Existing seams (verified in code)

| Seam | Location | Behaviour |
|---|---|---|
| Per-socket connect flags | `lib/zerodha/zerodha_analysis.py` | `_base_connected`, `_options_connected` set in callbacks; can stay true on a half-open socket |
| Tick ingestion | `on_ticks` (~line 647) | Shared by both sockets; writes global `last_equity_tick_time`; enqueues into `tick_queue` (max 5000) |
| Tick processor | `start_tick_processor`, `stop_tick_processor`, `process_ticks` | One thread; `on_connect_base` starts it; `on_close_base`/`on_error_base` signal stop |
| Full reconnect | `update_enctoken` (~line 162) | Stops/joins processor, drains queue, closes both, re-inits both, reconnects |
| Native reconnect | `_init_kite_ticker_*` | `reconnect=True`, `reconnect_max_tries`, `reconnect_max_delay=60`; only reacts to close/error |
| 403 re-auth | `_trigger_reauth` | Uses auth login, guarded by `_reauth_lock` |
| Resubscription | `on_connect_base`, `on_connect_options` | Base resubscribes indices/equities/futures; options resubscribes when `_options_subscribed_once` |
| Registry heartbeat | `services/market_data/main.py` `_update_heartbeat` | Every 30 s; TTL 120 s; already publishes `ws1_connected`, `ws2_connected`, `last_equity_tick`, `tick_count` |
| Session calendar | `common/market_calendar.py` `is_trading_day` | Weekends + NSE holiday master (cached per year) + custom holidays |
| Alerts | `lib.notification.Notification.TELEGRAM_NOTIFICATIONS` | Used by existing WS DEAD alerts |
| Smoke | `scripts/smoke_check.py` | Checks agg age, ws2 subs, errors; no tick-age check |

Bugs to fix as part of this work:

1. Per-socket tick timestamps do not exist.
2. `last_equity_tick_time` is updated by options ticks.
3. `update_enctoken` sets `is_enctoken_updated = True` even if the reconnect
   fails.
4. Registry connect flags can be stale after a half-open socket; they should
   be telemetry, not the detector.

## 4. Architecture

```
                        +-------------------------------+
  Kite WS1 ticks ------>| on_ticks_ws1                  |
                        |  last_tick_mono["ws1"] = now  |---+
  Kite WS2 ticks ------>| on_ticks_ws2                  |   |
                        |  last_tick_mono["ws2"] = now  |   |
                        +-------------------------------+   |
                                        |                  |
                                        v                  |
                        +-------------------------------+   |
                        | tick_queue -> process_ticks   |   |
                        +-------------------------------+   |
                                                           |
  +---------------------+       every 15 s                 |
  | SocketWatchdog      |<----------------------------------+
  | (thread in main)    |  reads health snapshot
  |  - session clock    |
  |  - pure policy      |---- action ----> ZerodhaTickerManager
  |  - backoff/history  |                  - force_reconnect_ws1()
  +---------------------+                  - force_reconnect_ws2()
           |                               - restart_tick_processor()
           v
  registry fields, structured logs, Telegram transitions
```

Manager owns mechanics and timestamps. Watchdog owns the decision and the
state machine. The policy is a pure function so it can be tested with a
frozen clock and fake session.

## 5. Health model

Four independent signals:

1. `ws1_tick_age = now_mono - last_tick_mono["ws1"]`
2. `ws2_tick_age = now_mono - last_tick_mono["ws2"]`
3. `tick_processor_alive` and `tick_queue_depth`
4. `snapshot_publish_age` (secondary; not an actuator in phase 1)

Only #1 and #2 can trigger a socket reconnect. #3 can trigger a processor
restart. #4 raises an alert only.

Expected sockets:

- WS1 is always expected during a session.
- WS2 is expected only when `_needs_options_ws()` is true and
  `ws2_subs > 0`. This avoids false positives before the deferred options
  subscription and in Sensibull-only mode.

Timestamp details:

- Liveness uses `time.monotonic()` to survive NTP jumps.
- Registry exposes wall-clock epochs (`time.time()`-derived) for humans and
  smoke checks; the policy never compares wall-clock values.
- Update the per-socket timestamp in the callback before queueing, so a full
  queue is visible as a processing problem, not as a dead feed.

## 6. Session and grace rules

Timezone: `Asia/Kolkata` explicitly (do not rely on server local time).

A check is eligible only when all of these are true:

- `is_trading_day(today)` (result cached per date; the holiday master is
  already cached per year);
- `09:15:00 <= now < 15:30:00`;
- `now >= 09:15:00 + WS_OPENING_GRACE` (default 120 s);
- no enctoken full reconnect in progress;
- `now >= last_refresh_finished + WS_REFRESH_GRACE` (default 120 s);
- watchdog mode is `enforce` (observe mode only logs).

After 15:30 the state resets to `normal`; counters are kept for the day but
no actions occur. Holidays and weekends take the same path.

## 7. Policy and state machine

States: `disabled`, `normal`, `suspect`, `reconnecting`, `degraded`, `closed`.

```
closed/holiday ---> normal (09:15 + grace)
normal --age > warn_threshold--> suspect        (log once; no action)
suspect --age > stall_threshold--> reconnecting
reconnecting --first tick--> normal             (recovery alert)
reconnecting --connect failed / no tick in 60s--> backoff
backoff --next attempt time--> reconnecting
backoff --max attempts--> degraded               (critical alert, cooldown)
degraded --ticks resume--> normal                (recovery alert)
```

### Decision order (pure policy)

```
evaluate(now, session, sockets, processor, history, config):
    if not config.enabled: return none
    if not session.is_open: return none
    if session.in_opening_grace: return none
    if manager.refresh_in_progress or now < manager.refresh_grace_until:
        return none
    if not processor.alive:
        if sockets.both_connected and processor.dead_for > 30s:
            return restart_processor
        return none
    stale = {}
    for ws in (ws1, ws2):
        if not ws.expected: continue
        if not ws.connected: continue          # native reconnect owns this
        if ws.age > ws.timeout: stale.add(ws)
    if not stale: return none
    if both stale: action = reconnect_both
    else: action = reconnect(stale.single)
    if now < history.next_allowed(action): return none
    if history.attempts(action, last=10m) >= config.max_reconnects:
        return degraded_alert
    return action
```

Defaults and rationale:

| Setting | Default | Rationale |
|---|---|---|
| `WS_CHECK_INTERVAL` | 15 s | Detection granularity without busy work |
| `WS1_STALL_SECONDS` | 90 s | Index ticks normally arrive in seconds; 90 s is an order of magnitude above normal |
| `WS2_STALL_SECONDS` | 180 s | Options ticks can pause; 400 subs are normally active but 180 s avoids noise |
| `WS_OPENING_GRACE` | 120 s | Deferred options subscription starts ~5 s after connect; covers 09:15–09:17 |
| `WS_REFRESH_GRACE` | 120 s | Covers the 09:00 enctoken reconnect and its resubscription |
| `WS_RECONNECT_BACKOFF` | 30, 60, 120 s | Slow down repeated attempts |
| `WS_MAX_RECONNECTS` | 3 / socket / 10 min | Then degraded + critical alert |
| `WS_DEGRADED_COOLDOWN` | 600 s | No reconnect storm during an exchange/network outage |
| `WS_RECOVERY_TICKS` | 1 tick + 5 s | First tick clears state; 5 s avoids flapping |
| `WS_WATCHDOG_MODE` | `observe` initially | Log "would reconnect" for one session before enforcing |

Detection worst case: 90 s age + up to 15 s poll = ~105 s, plus the time to
initiate the reconnect. Target MTTD < 2 min; MTTR < 60 s after detection.

Priority when both sockets are stale: one `reconnect_both` through the
existing full teardown, not two independent socket reconnects. They share an
enctoken and likely a network path.

## 8. Reconnect mechanics

All reconnect paths acquire a new `self._ws_lock` (`RLock`). Existing
`update_enctoken` and `_trigger_reauth` must take the same lock. No Telegram
call while holding it.

### 8.1 WS2-only reconnect (options)

```
with _ws_lock:
    if not _options_connected and not _kt_options: return False
    close _kt_options
    _options_connected = False
    _init_kite_ticker_options()
    _kt_options.connect(threaded=True)
    wait up to 15 s for _options_connected
```

Do not touch `tick_queue`, the processor or WS1. `on_connect_options`
resubscribes when `_options_subscribed_once` is true. This is the safest
reconnect and should be the common case.

### 8.2 WS1-only reconnect (base)

```
with _ws_lock:
    stop_tick_processor()          # join; on_close may also signal stop
    close _kt_base only
    _base_connected = False
    _init_kite_ticker_base()
    _kt_base.connect(threaded=True)
    wait up to 15 s for _base_connected
```

Do **not** drain the queue (unlike a token change): queued WS2 ticks are
still valid Stock updates. `on_connect_base` starts the processor and
resubscribes indices/equities/futures. If the queue depth was already high,
log it; the processor restarts on connect.

This deliberately stops the shared processor for a few seconds. Queue
capacity is 5,000 ticks; a short reconnect should not overflow it. If depth
exceeds 4,000 at reconnect start, log a warning.

### 8.3 Both sockets

Extract the body of `update_enctoken` into:

```
_reconnect_both(new_token: str | None, *, drain: bool, reason: str)
```

- `update_enctoken(token)` calls it with a new token and `drain=True`.
- Watchdog calls it with `new_token=None` (keep the current token) and
  `drain=False` (queued WS2 ticks remain valid) or `drain=True` if both
  processors are suspect.
- Set `is_enctoken_updated = True` only after both sockets report connected
  (fixes the current premature flag).
- Refuse to run while `_is_reauthing` or `refresh_in_progress` is set.

### 8.4 Backoff and escalation

Per socket, keep:

- `attempts_in_window`
- `last_attempt_at`
- `next_allowed_at`
- `last_success_at`
- `last_reason`

On failure: increment, schedule the next backoff slot, alert once. On the
third failure in 10 minutes: `degraded`, critical alert, no action for the
cooldown. Ticks resuming at any point clear the state and send a recovery
alert.

Do not call `refresh_enctoken`/login from market-data. If repeated reconnects
fail and the error is auth-like (403/1008), escalate with a critical alert;
the existing auth-service refresh path remains the only token source.

## 9. Observability

Registry fields on `service:registry:market-data` (keep TTL 120 s):

| Field | Meaning |
|---|---|
| `ws1_last_tick` / `ws2_last_tick` | Wall-clock epoch of last tick per socket |
| `ws1_tick_age` / `ws2_tick_age` | Seconds at heartbeat time |
| `ws1_ticks` / `ws2_ticks` | Totals for rate inspection |
| `ws1_connected` / `ws2_connected` | Manager flags (telemetry, not the detector) |
| `ws_watchdog_state` | `normal`, `suspect`, `reconnecting`, `degraded`, `disabled` |
| `ws_watchdog_last_reason` | `ws1_stall`, `ws2_stall`, `both_stall`, `processor_dead`, ... |
| `ws_watchdog_last_action_at` | Epoch of last action |
| `ws1_watchdog_reconnects` / `ws2_watchdog_reconnects` | Watchdog-triggered counts (separate from native `ws2_reconnects`) |
| `tick_processor_alive` | `True`/`False` |
| `tick_queue_depth` | Queue size at heartbeat |
| `last_equity_tick` | Keep for compatibility; set from WS1 only |
| `last_options_tick` | WS2 wall-clock timestamp |
| `ws_watchdog_mode` | `observe` or `enforce` |

Keep `shared.app_ctx.last_equity_tick_time` as WS1-only for the debug
commands. Add `last_options_tick_time` for WS2. If any external consumer
needs "any tick", add `last_any_tick_time` rather than overloading the equity
field.

Structured log events:

```
ws_watchdog state=suspect socket=ws1 age_s=67 connected=true subs=380
ws_watchdog action=reconnect socket=ws1 reason=silent_stall attempt=1
ws_watchdog action=reconnect socket=ws2 reason=silent_stall attempt=1
ws_watchdog state=recovered socket=ws1 gap_s=112
ws_watchdog state=degraded socket=ws1 attempts=3 window_s=600
```

Alerts (reuse `TELEGRAM_NOTIFICATIONS`, throttle by state transition):

- warning: `WS1 SILENT STALL: no ticks for 112s (connected, 404 subs). Reconnecting (attempt 1/3).`
- info: `WS1 RECOVERED: ticks resumed after 8s; gap 120s.`
- critical: `WS1 RECONNECT FAILED 3x in 10 min; feed degraded. Manual intervention.`

Smoke (`scripts/smoke_check.py`):

- New `check_ws_ticks()`: during a session, read `ws1_last_tick`; fail if age
  > `WS1_STALL_SECONDS + 60`; warn at > `WS1_STALL_SECONDS`.
- If `ws2_subs > 0`, check `ws2_last_tick` with the options threshold.
- Fail if `ws_watchdog_state == degraded` or `tick_processor_alive == False`.
- Skip outside session/holiday; if fields are absent (older deploy), skip with
  a note rather than fail.

Debug command: show per-socket ages, last watchdog action and reconnect
counts in `debug_inspect`/`system` output.

## 10. Failure modes and handling

| Scenario | Detection | Action |
|---|---|---|
| Half-open WS1 (today) | ws1 age > 90 s, connected true | WS1-only reconnect; processor restarts; queue preserved |
| Half-open WS2 only | ws2 age > 180 s, subs > 0 | WS2-only reconnect; WS1 untouched |
| Both silent | both ages > thresholds | `_reconnect_both` with current token |
| Market closed / holiday | session clock | none; state closed |
| Opening subscription window | opening grace | none |
| 09:00 enctoken refresh | refresh grace | none; watchdog defers |
| 403 / expired token | error callback → reauth | watchdog defers while reauth runs; critical if it fails |
| Exchange halt / circuit | both stale; reconnects fail | retry 3x, degraded + critical, cool down; do not loop |
| Network outage | connect raises/timeouts | backoff; degraded; recovery when network returns |
| Tick processor died | processor not alive, both connected >30 s | restart processor once; then reassess |
| Queue full | depth > 4,000 | alert; do not reconnect by itself |
| Clock jump | monotonic liveness | no false trigger |
| Watchdog thread wedged | heartbeat/registry stale | outside scope; systemd `WatchdogSec` is the next layer |
| Two reconnects at once | `_ws_lock`, refresh flag | serialized; second becomes a no-op |

## 11. Test plan

Pure policy tests (`tests/lib/test_ws_watchdog_policy.py`):

1. before open, after close, weekend, holiday → no action;
2. opening grace 119 s → none; 120 s + stale → action;
3. fresh ticks → none;
4. ws1 stale only → ws1 reconnect; ws2 must not be touched;
5. ws2 stale only, subs > 0 → ws2 reconnect; ws1 untouched;
6. ws2 stale but subs == 0 or not expected → none;
7. both stale → one reconnect_both;
8. refresh in progress / within refresh grace → none;
9. backoff: second action inside 30 s is suppressed; 30/60/120 sequence;
10. max 3 attempts in 10 min → degraded, no action during cooldown;
11. ticks resume → normal + recovery transition;
12. processor dead with both connected >30 s → restart processor, not socket;
13. monotonic clock survives a wall-clock jump.

Manager tests (`tests/lib/test_zerodha_ws_reconnect.py`) with fake tickers:

1. `force_reconnect_ws2` does not stop the tick processor;
2. `force_reconnect_ws1` stops/joins it and the next connect restarts it;
3. reconnect failure increments attempts and does not raise;
4. `update_enctoken` and watchdog reconnect serialize under `_ws_lock`;
5. per-socket callbacks update only their own timestamp and preserve
   `last_equity_tick_time` semantics;
6. `is_enctoken_updated` is set only after a successful reconnect.

Watchdog integration (`tests/integration/test_ws_watchdog.py`):

- fake manager + frozen clock: stale ws2 triggers exactly one forced
  reconnect; next check during backoff does nothing; tick clears state;
- no action on a frozen clock outside session;
- notifications are emitted only on transitions (no per-check spam).

Smoke test: mock Redis fields; fail/skip paths for open/closed market and
missing fields.

Chaos/manual (staging only): a fault hook `WS_WATCHDOG_FAULT=ws1` that stops
updating the ws1 timestamp while leaving the socket connected. Verify detection,
reconnect, resubscribe and recovery, then remove the hook from production or
gate it behind `WS_WATCHDOG_FAULT_ENABLED` (staging only).

Calendar note: `is_trading_day` can fetch the NSE holiday master. Tests must
inject a session predicate (or monkeypatch `is_trading_day`); the watchdog
caches the per-date result so production does not fetch every 15 s.

## 12. Rollout and acceptance

Phase A — observe (one session):

- `WS_WATCHDOG_ENABLED=true`, `WS_WATCHDOG_MODE=observe`.
- Logs and registry show would-be actions; no socket changes.
- Verify no false positives through 09:00 refresh, 09:15 open, 15:30 close.

Phase B — enforce:

- Switch to `enforce` after a clean observe session.
- Deploy after market close; restart market-data once; smoke.
- Next morning verify: ws1/ws2 tick ages in registry, capture continuity,
  no watchdog action logs, no duplicate reconnects at 09:00.

Acceptance:

1. A simulated 120 s silent ws1 stall triggers exactly one WS1 reconnect;
   ticks resume and subscriptions are restored within 60 s; open positions and
   `open_oi` baselines are preserved.
2. A ws2-only stall reconnects ws2 without interrupting ws1 ticks or the
   processor.
3. No watchdog action on a holiday, outside session, during opening grace, or
   during an enctoken refresh.
4. Three consecutive normal sessions with zero false positives.
5. Smoke fails within ~2 minutes of a stalled feed instead of missing it.
6. Degraded state is visible in registry/smoke and alerts once, not per poll.

Rollback: set `WS_WATCHDOG_ENABLED=false` (unit override or `.env`) and
restart market-data. No schema migration; extra registry fields are ignored by
old consumers.

## 13. Files and rough change size

| File | Change |
|---|---|
| `lib/zerodha/ws_watchdog.py` (new) | Pure policy, session wrapper, state/backoff; ~150 lines |
| `lib/zerodha/zerodha_analysis.py` | Per-socket callbacks, monotonic timestamps, health snapshot, `force_reconnect_ws1/ws2`, `restart_tick_processor`, `_ws_lock`, `_reconnect_both` refactor; ~150 lines |
| `services/market_data/ws_watchdog.py` (new) | Watchdog thread, registry mirror, transition alerts; ~90 lines |
| `services/market_data/main.py` | Start/stop watchdog; new heartbeat fields; ~40 lines |
| `scripts/smoke_check.py` | `check_ws_ticks`; ~35 lines |
| `common/shared.py` | `last_options_tick_time`; keep `last_equity_tick_time` WS1-only |
| `docs/ws-liveness-watchdog.md` | This document |
| `tests/lib/test_ws_watchdog_policy.py`, `tests/lib/test_zerodha_ws_reconnect.py`, `tests/integration/test_ws_watchdog.py` | ~250 lines |

Optional later: systemd `WatchdogSec=120` with `Type=notify` as a second layer
for a wedged process; this needs a notify implementation and is not part of
phase 1.

## 14. Decisions taken in the implementation

1. Thresholds: 90 s WS1, 180 s WS2, 15 s poll.
2. Rollout: default `observe`; flip to `enforce` after one clean session.
3. WS2 liveness is enforced only when `ws2_subs > 0`.
4. Alerts use direct Telegram for consistency with the existing WS DEAD
   alerts; alerts are suppressed in observe mode.
5. Feed-gap events for the backtester are not part of phase 1 (log only).

## 15. Implementation notes

- Per-socket callbacks (`on_ticks_ws1`, `on_ticks_ws2`) replace the shared
  handler; `on_ticks` remains a WS1 alias for existing tests/hooks.
- Liveness uses monotonic timestamps; the registry exposes wall-clock epochs.
- The processor restart path has its own 10-minute cooldown.
- A `ws1` reconnect stops and joins the shared processor, then lets
  `on_connect_base` restart it and resubscribe. A `ws2` reconnect touches
  neither. Queued ticks are not drained on watchdog reconnects.
- `update_enctoken` now takes `_ws_lock`, never claims success on a failed
  connect, and records `refresh_finished_mono` so the watchdog respects the
  refresh grace window.
- The watchdog thread is a daemon started after `tm.connect()`; it is stopped
  before socket shutdown in the market-data process.
