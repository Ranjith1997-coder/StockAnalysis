"""Decision trace (DD-1): the structured "why" behind one paper-trading decision.

Every entry or rejection gets an ordered pipeline of stages; each stage holds
checks with observed values vs thresholds. ``to_dict()`` returns the versioned
document stored in ``paper_decisions.detail_json`` and rendered by the UI.

The trace is purely additive: decision outcomes, reason codes and counters are
unchanged; callers pass ``trace=None`` to disable capture.
"""
from __future__ import annotations

import secrets
from datetime import datetime
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

STAGES: tuple[tuple[str, str], ...] = (
    ("signal", "Signal & setup"),
    ("gate", "Entry gate"),
    ("filters", "Portfolio filters"),
    ("pinn", "PINN confirmation"),
    ("structure", "Structure & expiry"),
    ("quotes", "Quote quality & greeks"),
    ("sizing", "Sizing & risk (R)"),
    ("execution", "Execution & costs"),
)
_STAGE_LABELS = dict(STAGES)
_VALID_STATUS = {"pass", "fail", "skip", "info"}


def new_decision_id(now: datetime | None = None) -> str:
    dt = now or datetime.now(IST)
    return f"{dt:%Y%m%d-%H%M%S}-{secrets.token_hex(4)}"


def _fmt(value) -> str:
    if isinstance(value, float):
        return f"{value:g}"
    if isinstance(value, dict):
        return ", ".join(f"{k}={_fmt(v)}" for k, v in value.items())
    if isinstance(value, list):
        return "[" + ", ".join(_fmt(v) for v in value) + "]"
    return str(value)


class Trace:
    def __init__(self, pipeline: str, *, decision_id: str | None = None,
                 now: datetime | None = None,
                 config_versions: dict | None = None):
        self._now = now or datetime.now(IST)
        self.decision_id = decision_id or new_decision_id(self._now)
        self.pipeline = pipeline
        self.ts = self._now.isoformat(timespec="seconds") if isinstance(self._now, datetime) else str(self._now)
        self.outcome: str | None = None
        self.reason = ""
        self.summary = ""
        self.context: dict = {}
        self.config_versions = config_versions or {"weights": None, "paper": None}
        self._stages: dict[str, dict] = {
            sid: {"checks": [], "note": "", "skip": False} for sid, _ in STAGES
        }

    # ── recording ──────────────────────────────────────────────────────

    def check(self, stage_id: str, check_id: str, status: str = "pass", *,
              label: str | None = None, observed=None, threshold=None,
              unit: str | None = None, note: str | None = None,
              reason: str | None = None, summary: str | None = None,
              detail=None) -> dict:
        if stage_id not in self._stages:
            raise KeyError(f"unknown trace stage {stage_id!r}")
        if status not in _VALID_STATUS:
            raise ValueError(f"invalid check status {status!r}")
        row: dict = {"id": check_id, "status": status}
        if label:
            row["label"] = label
        if observed is not None:
            row["observed"] = observed
        if threshold is not None:
            row["threshold"] = threshold
        if unit:
            row["unit"] = unit
        if note:
            row["note"] = note
        if reason:
            row["reason"] = reason
        if detail is not None:
            row["detail"] = detail
        self._stages[stage_id]["checks"].append(row)
        if status == "fail":
            self.outcome = "rejected"
            self.reason = reason or check_id
            row["reason"] = self.reason
            self.summary = summary or self._auto_summary(stage_id, row)
        return row

    def info(self, stage_id: str, check_id: str, *, label=None, observed=None,
             note=None, detail=None) -> dict:
        return self.check(stage_id, check_id, "info", label=label,
                          observed=observed, note=note, detail=detail)

    def skip(self, stage_id: str, check_id: str, *, label=None, note=None) -> dict:
        return self.check(stage_id, check_id, "skip", label=label, note=note)

    def fail(self, stage_id: str, check_id: str, reason: str | None = None, *,
             label=None, observed=None, threshold=None, unit=None, note=None,
             summary=None, detail=None) -> dict:
        return self.check(stage_id, check_id, "fail", label=label,
                          observed=observed, threshold=threshold, unit=unit,
                          note=note, reason=reason or check_id, summary=summary,
                          detail=detail)

    def skip_stage(self, stage_id: str, note: str = "") -> None:
        stage = self._stages[stage_id]
        stage["skip"] = True
        stage["note"] = note

    def set_stage_note(self, stage_id: str, note: str) -> None:
        self._stages[stage_id]["note"] = note

    @staticmethod
    def _auto_summary(stage_id: str, check: dict) -> str:
        label = check.get("label") or check.get("id")
        parts = [f"Rejected at {_STAGE_LABELS.get(stage_id, stage_id)}: {label}"]
        if "observed" in check:
            parts.append(f"observed {_fmt(check['observed'])}")
        if "threshold" in check:
            parts.append(f"vs threshold {_fmt(check['threshold'])}")
        if check.get("note"):
            parts.append(str(check["note"]))
        text = " · ".join(parts)
        if check.get("reason") and check["reason"] != check.get("id"):
            text += f" ({check['reason']})"
        return text

    # ── serialisation ──────────────────────────────────────────────────

    def to_dict(self) -> dict:
        stage_list: list[dict] = []
        fail_idx = None
        for idx, (sid, _label) in enumerate(STAGES):
            if any(c["status"] == "fail" for c in self._stages[sid]["checks"]):
                fail_idx = idx
                break
        if fail_idx is not None:
            outcome = "rejected"
            reason = self.reason
            fail_label = _STAGE_LABELS[STAGES[fail_idx][0]]
        else:
            outcome = self.outcome or ""
            reason = self.reason
            fail_label = ""

        for idx, (sid, label) in enumerate(STAGES):
            data = self._stages[sid]
            checks = data["checks"]
            note = data["note"]
            if any(c["status"] == "fail" for c in checks):
                status = "fail"
            elif data["skip"]:
                status = "skip"
            elif fail_idx is not None and idx > fail_idx:
                status = "skipped"
                note = note or f"not evaluated — stopped at {fail_label}: {reason}"
            elif any(c["status"] in ("pass", "info") for c in checks):
                status = "pass"
            else:
                status = "skip"
                note = note or "not evaluated"
            entry = {"id": sid, "label": label, "status": status, "checks": checks}
            if note:
                entry["note"] = note
            stage_list.append(entry)

        doc = {
            "trace_version": 1,
            "decision_id": self.decision_id,
            "outcome": outcome,
            "reason": reason,
            "summary": self.summary,
            "pipeline": self.pipeline,
            "ts": self.ts,
            "config_versions": self.config_versions,
            "stages": stage_list,
        }
        if self.context:
            doc["context"] = self.context
        return doc
