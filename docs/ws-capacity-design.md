# WebSocket capacity and the third connection — design

Status: proposal · 2026-12-17 · Owner: Ranjith

## 1. The constraints (measured, not assumed)

- The web ticker used by market-data (enctoken) accepts **at most 500
  instruments per connection**. Asking for more fails with
  `Can't subscribe to more than 500 instruments` and the excess batch is
  rejected (2026-12-17 09:46: WS1 tried 630 tokens after a reconnect).
- The code keeps a **480-token budget per socket** (`WS_MAX_OPTION_SUBSCRIPTIONS`)
  so re-centring bursts and the connect + subscribe window never touch 500.
- Two sockets exist today: **WS1 base** (indices, stocks, futures) and
  **WS2 options** (nearest expiry). Kite Connect documents up to **3
  simultaneous WebSocket connections per API key**; that applies to API keys,
  and the enctoken web socket is expected to share the same user-level limit —
  **not yet verified for this login**, see §5.
- The official Kite Connect API (decision D8) raises the per-connection limit
  to 3,000 instruments (3 connections), which would remove the cap entirely.

## 2. What is actually used today (2026-12-17, live)

| Socket | Contents | Tokens | Budget | Use |
|---|---|---|---|---|
| WS1 base | 211 stocks + 6 indices + 209 futures (206 stock current + 3 index current/next) | **427** | 480 (89 %) | spread/breadth/OI/futures basis |
| WS2 options | nearest-expiry chain, CORE (±1 %) and ACTIVE (1–3 %) full, PERIPHERAL (3–5 %) quote | **394** (peak 428 intraday) | 480 (82–89 %) | the live options chain, GEX/OI/PCR/IV, all paper pricing |
| **Total** | | **821** | 960 | |

Measured demand (instrument dump, 2026-12-17 spots):

| Index | Spot | Near ±3 % | Near ±5 % | Next ±3 % | Next ±5 % |
|---|---|---|---|---|---|
| NIFTY | 25,660 | 62 | 102 | 62 | 102 |
| BANKNIFTY | 63,580 | 76 | 126 | 76 | 126 |
| SENSEX | 83,587 | 100 | 166 | 100 | 166 |
| **All three** | | **238** | **394** | **238** | **394** |

So the existing two sockets are **already using ~85 % of their budget and the
near-expiry ±5 % chain (394) fits in one socket**. The 480 budget is the
right operating point: on the session's re-centring peaks WS2 reached 428;
pushing to 500 would risk the same rejected-subscribe error we hit on WS1.

## 3. Is a third WS required?

**Yes, for the next phase; not for Phase 0.**

- Nothing in today's live path needs more than WS2. WS1 (427) + WS2 (394)
  cover everything the composite and Phase 0 risk/pricing use.
- The next expiry cannot fit beside the near chain: near 394 + next ±3 % 238 =
  632 > 480 (even ±3 % alone exceeds the 86 free slots). Term structure,
  forward vol, event variance, calendars/diagonals (VOL-3/5, STR S-G) and a
  25Δ/10Δ surface across tenors all need **the next-expiry chain live**.
- Deep wings beyond ±5 % (10Δ on the BANKNIFTY monthly is roughly ±6.5–8 %)
  also need tokens that WS2 does not have.
- A third socket gives **480 more tokens**: enough for the next-expiry chain at
  ±5 % (394) plus ~86 reserve for re-centring and deep wings. If the
  enctoken login turns out to allow only two connections, the fallback is to
  wait for the official API (D8, 3,000/connection) or to drop WS1's stock
  futures into REST snapshots — not attractive.

## 4. Target topology (3 sockets, 480 budget each)

| Socket | Role | Contents | Budget |
|---|---|---|---|
| **WS1 base** | prices that are not options | 211 stocks + 6 indices + 206 current stock futures + 6 index current/next futures = 429; reserve 51 (do not grow stock futures again) | 480 |
| **WS2 options-near** | live trading chain | nearest expiry, CORE/ACTIVE full + PERIPHERAL quote, ±5 % (394) + re-centring reserve (≈50) | 480 |
| **WS3 options-next** | research / term structure | next expiry, same zone rules at ±5 % (394) + reserve ~86 for deep wings (10Δ) or the second-next NIFTY/SENSEX weeklies | 480 |

Total ≈ 1,214–1,280 of 1,500 hard capacity (~85 %), identical utilisation per
socket. No socket is filled to 500 on purpose.

### Allocation rules (one token budget, not per-call guesses)

1. **Single allocator**: every registry entry declares `socket` (from its
   instrument class and expiry: options → near socket or next socket; futures
   → base) and every subscribe passes through `cap_subscription(tokens, 480,
   label)` (already added for WS1 in `common/token_registry.py`).
2. **Priority order inside a socket**: indices > equities > futures for WS1;
   for options nearest strike to ATM first, CORE never evicted
   (`TokenRegistry.evict_to_cap`). Re-centring stays limit-order based on
   distance from spot; the farthest PERIPHERAL legs are dropped first.
3. **Zones per expiry**: run the existing zone logic independently per
   expiry/socket; WS2 pivots on the near expiry, WS3 on the next. When the
   contract roller rolls an expiry (08:30 pre-open / 15:36 expiry day) the
   sockets swap roles — WS2 takes what was WS3's expiry, WS3 loads the new
   next expiry.
4. **Modes**: CORE/ACTIVE `MODE_FULL` (depth, OI, volume); PERIPHERAL
   `MODE_QUOTE` on both option sockets; WS3 starts QUOTE-only for non-core to
   keep packet volume down (raw tick load matters more than the token count).
5. **Failure isolation**: WS3 is research/context; if it disconnects or is
   rejected, WS2 trading continues and the watchdog does not restart WS1/WS2.
   It gets its own liveness state (`ws3_last_tick`, `ws3_subs`, watchdog slot).
6. **Observability**: registry `ws1_subs/ws2_subs/ws3_subs`; smoke checks
   each ≤ 480 (WS1 and WS2 exist; add WS3); the watchdog `would_reconnect`
   already covers per-socket silence — extend the policy to a third socket
   with the same thresholds as WS2.

## 5. Verification before enabling WS3

1. **Connection-count probe** (feature-flagged, no production token
   subscription): open a third `KiteTicker` with the same enctoken on a Sunday
   or after close and confirm it reaches `on_connect` without a 4xx/limit
   close. If it is refused, stop here: WS3 only after D8 (official API).
2. **Capacity probe in paper**: with `WS3_OPTIONS_ENABLED=1`, subscribe a
   small slice (e.g. 20 next-expiry tokens), confirm `ws3_subs` and tick age
   in the watchdog, no WS1/WS2 impact for a full session.
3. Only then wire DAT-2: register next-expiry option tokens (currently only the
   nearest expiry is registered) and expand to the full ±5 % next chain.

## 6. Implementation slices

| ID | Task | Effort |
|---|---|---|
| WS-1 | `cap_subscription` on every socket subscribe path (WS1 done; add WS2/WS3) + smoke `ws1/ws2/ws3_subs ≤ 480` (WS1/WS2 done) | S |
| WS-2 | Third `KiteTicker` slot in `ZerodhaAnalysis` (connect/on_ticks/on_close/watchdog state), feature flag, no tokens by default | M |
| WS-3 | Connection-count probe + paper capacity probe | S |
| WS-4 | DAT-2: register next expiry; per-expiry zone registry; socket assignment; roller swaps WS2/WS3 on roll | L |
| WS-5 | Extend watchdog policy/smoke/telemetry to `ws3` | M |

## 7. Answer in one paragraph

Two sockets are **already used close to their safe limit** (427/480 and
394–428/480; 85 % of the budget, 18 % of Kite's 1,500 theoretical capacity).
A third socket is **not needed today** but is the only way to run the
next-expiry chain (394 tokens at ±5 %) alongside the near chain once Phase 2
needs term structure and calendars; it adds a symmetric 480-token budget and
takes total use to ~85 % of 3 × 480 with 20-token safety margins everywhere.
Before building it, verify the enctoken login actually allows three
simultaneous tickers; if not, make D8 (official Kite Connect, 3,000 tokens per
connection) the blocker for multi-expiry instead.
