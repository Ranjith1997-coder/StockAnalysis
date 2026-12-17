# Versioned config store + weights editor (UI-2)

## Redis layout (domain `weights`)

| Key | Purpose |
|---|---|
| `config:weights:active` | active record JSON `{version, doc, updated_at, updated_by, reason, parent_version}` |
| `config:weights:version:<n>` | immutable version record |
| `config:weights:versions` | hash `n -> summary` |
| `config:weights:drafts` | hash `draft_id -> draft JSON` (`base_version`, `doc`, `reason`, timestamps) |
| `config:weights:shadow` | shadow document `{doc, source_version, source_draft, created_at, created_by}` |
| `config:weights:ack` | hash `service -> last acked version` (analysis-engine acks on load/score) |

Document schema (validated by `lib/config_store.validate_weights_doc`):
`weights` = every key of `ANALYSIS_WEIGHTS` (ints 0–40; `RANGE_BOUND_SETUP`,
`SKEW_FADE_SETUP`, `GAMMA_TRAP`, `GEX_REGIME` reserved 0); `thresholds` =
`NOTIFICATION_PRIORITY` (strictly LOW<MEDIUM<HIGH<CRITICAL), `MIN_NOTIFICATION_SCORE`,
`MIN_NOTIFICATION_SCORE_POSITIONAL`, `SIGNAL_ALIGNMENT_BONUS` (0.5–3.0).

No active record → code defaults (v0). Activated versions mirror to
`configs/runtime/weights.yaml` (git-ignored) and every mutation is audited
(`data/config_audit.jsonl` + `config:audit`).

## Scoring integration

`common/scoring.py` reads the active/shadow records via `lib.config_store`
(5 s cache, falls back to defaults on Redis failure):
`calculate_score()` applies active weights/thresholds, stamps `weights_version`,
and evaluates the shadow doc into `ScoreResult.shadow`; `should_notify` uses the
active `MIN_NOTIFICATION_SCORE`. The analysis worker serializes score fields
(`base_score`, `alignment_bonus`, `signal_alignment`, `dominant_sentiment`,
`confidence_pct`, `breakdown`, `weights_version`, `shadow`) into
`score_result_json` and acks the version as `analysis-engine`. Paper trade
decision traces stamp `config_versions.weights`.

## Workflow (Weights tab)

Draft from active → edit weights/thresholds → **Save** → **Preview** (re-scores
the last 3 captured sessions of `analysis_history`: active vs draft alerts,
mean scores, changed signals, top deltas) → optional **Activate shadow** (live
scores computed alongside active, recorded as `shadow`, never decides) →
**Activate** (requires reason + typed `ACTIVATE`, or `ACTIVATE NOW` during
09:15–15:30 IST) → new immutable version → workers ack within ≤ 5 s.
**Rollback** to any version creates a new version from it. Drafts can be
discarded.

## API

`GET /api/v1/config/weights` (active, defaults, drafts, shadow, versions, acks,
schema/groups) · `POST /drafts` · `GET/PUT/DELETE /drafts/{id}` ·
`POST /drafts/{id}/preview` · `POST /drafts/{id}/activate` ·
`POST /rollback` · `POST/DELETE /shadow` · `GET /versions/{n}`.

## Later domains

`paper`/`risk`/`strategy`/`ops` follow the same record shape; the strategy
registry becomes meaningful with the Phase 4 decision engine.
