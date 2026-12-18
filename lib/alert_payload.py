"""Turn a rendered alert message into the structured v2 alert payload.

This is the single conversion point for producers that still send formatted
text. Structured data is persisted in alerts.payload_json; the rendered
Telegram text is never stored by the alert store.
"""
from __future__ import annotations

import re
from typing import Any

HEADER_RE = re.compile(
    r"\[(CRITICAL|HIGH|MEDIUM|LOW|INFO)\]\s*([A-Z0-9&._-]+):\s*"
    r"([\d,]+(?:\.\d+)?)\s*(?:🟢|🔴|⚪)?\s*\(([+-]?\d+(?:\.\d+)?)%\)",
    re.IGNORECASE,
)
SCORE_RE = re.compile(
    r"^Score:\s*([+-]?\d+(?:\.\d+)?)\s*\|\s*(BULLISH|BEARISH|NEUTRAL)\s*\(([\d.]+)%\)",
    re.IGNORECASE,
)
ALIGN_RE = re.compile(r"^Alignment:\s*(.+)$", re.IGNORECASE)
SECTION_RE = re.compile(r"^(BULLISH|BEARISH|NEUTRAL):?$", re.IGNORECASE)
LEVEL_RANGE_RE = re.compile(r"Range\s*=\s*([0-9]+(?:\.[0-9]+)?)\s*[-–]\s*([0-9]+(?:\.[0-9]+)?)", re.IGNORECASE)
LEVEL_S_RE = re.compile(r"\bS\s*=\s*([0-9]+(?:\.[0-9]+)?)", re.IGNORECASE)
LEVEL_R_RE = re.compile(r"\bR\s*=\s*([0-9]+(?:\.[0-9]+)?)", re.IGNORECASE)
SETUP_TITLE_RE = re.compile(
    r"^(RANGE PREMIUM|GAMMA TRAP|SKEW FADE)\s*[—–-]+\s*(.+?)\s*\[(\d+)\s*/\s*(\d+)\]",
    re.IGNORECASE,
)
MAX_PAIN_DEV_RE = re.compile(
    r"([0-9]+(?:\.[0-9]+)?)%\s+(above|below)\s+max pain\s+([0-9,]+(?:\.[0-9]+)?)",
    re.IGNORECASE,
)
NUM_RE = re.compile(r"[0-9][0-9,]*(?:\.[0-9]+)?")


def _norm(value: str) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def strip_leading_decor(value: str) -> str:
    clean = re.sub(r"^[^\w\[\(]+", "", str(value or "").strip(), flags=re.UNICODE)
    clean = re.sub(r"^[-–—•*]+\s*", "", clean)
    return clean.strip()


def _to_number(raw: str | None) -> float | None:
    if not raw:
        return None
    try:
        return float(str(raw).replace(",", ""))
    except (TypeError, ValueError):
        return None


def _fmt_level(num: float) -> str:
    if float(num).is_integer():
        return f"{int(num):,}"
    return f"{num:,.2f}"


def _parse_levels(value: str) -> dict | None:
    rng = LEVEL_RANGE_RE.search(value)
    sup = LEVEL_S_RE.search(value)
    res = LEVEL_R_RE.search(value)
    if not (rng or sup or res):
        return None
    out: dict[str, str] = {}
    if rng:
        out["range"] = f"{_fmt_level(float(rng.group(1)))}–{_fmt_level(float(rng.group(2)))}"
    if sup:
        out["support"] = _fmt_level(float(sup.group(1)))
    if res:
        out["resistance"] = _fmt_level(float(res.group(1)))
    return out


def _make_factor(label_raw: str, value_raw: str) -> dict | None:
    label = _norm(strip_leading_decor(label_raw))
    if not label:
        return None
    value = _norm(value_raw)
    badge = None
    bracket = re.match(r"^(.*?)\s*\[([^\]]+)\]\s*$", value)
    if bracket:
        value = bracket.group(1).strip()
        badge = _norm(bracket.group(2))
    paren = re.match(r"^(.*?)\s*\(([A-Z][A-Z0-9_ /-]{1,29})\)\s*$", value)
    if not badge and paren and not re.search(r"[0-9%]", paren.group(2)):
        value = paren.group(1).strip()
        badge = _norm(paren.group(2))
    detail = None
    split = re.match(r"^(.+?)\s+[-–—]\s+(.+)$", value)
    if split:
        value = split.group(1).strip()
        detail = split.group(2).strip()
    return {"label": label, "value": value, "badge": badge, "detail": detail}


def _append_detail(factor: dict | None, text: str) -> None:
    if not factor:
        return
    clean = _norm(strip_leading_decor(text))
    if not clean:
        return
    factor["detail"] = f"{factor['detail']} · {clean}" if factor.get("detail") else clean


def _finalize_factor(factor: dict) -> dict:
    out = {
        "label": factor["label"],
        "value": _norm(factor.get("value", ""))[:120],
    }
    if factor.get("badge"):
        out["badge"] = factor["badge"]
    detail = _norm(factor.get("detail", "")) if factor.get("detail") else None
    if detail:
        out["detail"] = detail[:260] + "…" if len(detail) > 260 else detail
    return out


def _factors_out(items: list[dict]) -> list[dict]:
    out = []
    for item in items:
        final = _finalize_factor(item)
        if final.get("value") or final.get("detail"):
            out.append(final)
    return out


def _parse_setup(lines: list[str], raw_text: str, header: re.Match | None) -> dict | None:
    kind_label = setup_title = None
    conditions_met = conditions_total = None
    for line in lines:
        clean = strip_leading_decor(line)
        if not clean:
            continue
        match = SETUP_TITLE_RE.match(clean)
        if match:
            kind_label = match.group(1).upper()
            setup_title = _norm(match.group(2))
            conditions_met = int(match.group(3))
            conditions_total = int(match.group(4))
            break
    if not kind_label:
        return None

    setup_type = {
        "RANGE PREMIUM": "RANGE_BOUND_SETUP",
        "GAMMA TRAP": "GAMMA_TRAP",
        "SKEW FADE": "SKEW_FADE_SETUP",
    }[kind_label]

    conditions: list[dict] = []
    floor = ceiling = width_pct = None
    direction = trade_line = mode = None
    for raw_line in lines:
        trimmed = raw_line.strip()
        if not trimmed:
            continue
        mark = True if trimmed.startswith("✅") else False if trimmed.startswith("❌") else None
        if mark is not None:
            body = re.sub(r"^(✅|❌)\s*", "", trimmed)
            split = re.match(r"^(.+?)\s+[—–-]\s+(.+)$", body)
            label = _norm(strip_leading_decor(split.group(1) if split else body))
            metric = _norm(strip_leading_decor(split.group(2))) if split else None
            if label:
                cond = {"label": label, "passed": mark}
                if metric:
                    cond["metric"] = metric
                conditions.append(cond)
            continue
        clean = strip_leading_decor(trimmed)
        if re.match(r"^Box:", clean, re.I):
            nums = [n for n in (_to_number(m.group(0)) for m in NUM_RE.finditer(clean)) if n is not None]
            if len(nums) >= 2:
                floor, ceiling = nums[0], nums[1]
            elif nums:
                floor = nums[0]
            w = re.search(r"\(([\d.]+)%\s*wide\)", clean, re.I)
            if w:
                width_pct = float(w.group(1))
            continue
        if re.match(r"^(?:Put\s+)?Floor:", clean, re.I):
            nums = [n for n in (_to_number(m.group(0)) for m in NUM_RE.finditer(clean)) if n is not None]
            if nums:
                floor = nums[0]
            continue
        if re.match(r"^(?:Call\s+)?Ceiling:", clean, re.I):
            nums = [n for n in (_to_number(m.group(0)) for m in NUM_RE.finditer(clean)) if n is not None]
            if nums:
                ceiling = nums[0]
            continue
        dm = re.match(r"^Direction:\s*(.+)$", clean, re.I)
        if dm:
            found = re.search(r"\b(BULLISH|BEARISH)\b", strip_leading_decor(dm.group(1)), re.I)
            if found:
                direction = found.group(1).upper()
            continue
        tm = re.match(r"^Trade:\s*(.+)$", clean, re.I)
        if tm:
            trade_line = _norm(strip_leading_decor(tm.group(1)))
            continue
        mm = re.match(r"^Mode:\s*(.+)$", clean, re.I)
        if mm:
            mode = _norm(mm.group(1))
            continue

    if not direction and setup_type == "SKEW_FADE_SETUP":
        found = re.search(r"\b(BULLISH|BEARISH)\b", setup_title or "", re.I) or \
            re.search(r"\b(BULLISH|BEARISH)\b", trade_line or "", re.I)
        if found:
            direction = found.group(1).upper()

    header_spot = _to_number(header.group(3)) if header else None
    max_pain = max_pain_dev_pct = None
    mp = MAX_PAIN_DEV_RE.search(raw_text)
    if mp:
        max_pain = _to_number(mp.group(3))
        dev = float(mp.group(1))
        max_pain_dev_pct = -dev if mp.group(2).lower() == "below" else dev

    box = None
    if setup_type == "RANGE_BOUND_SETUP":
        box = {
            "floor": int(floor) if floor is not None and float(floor).is_integer() else floor,
            "ceiling": int(ceiling) if ceiling is not None and float(ceiling).is_integer() else ceiling,
            "width_pct": width_pct,
            "spot": header_spot,
            "max_pain": int(max_pain) if max_pain is not None and float(max_pain).is_integer() else max_pain,
            "max_pain_dev_pct": max_pain_dev_pct,
        }

    range_setup_type = ("STRANGLE" if (setup_title or "").upper() == "STRANGLE" else "IRON_CONDOR")
    total = conditions_total if conditions_total is not None else len(conditions)
    met = conditions_met if conditions_met is not None else sum(1 for c in conditions if c["passed"])
    return {
        "type": setup_type,
        "setup_type": range_setup_type if setup_type == "RANGE_BOUND_SETUP" else None,
        "title": f"{kind_label} — {setup_title or ''}".strip(),
        "conditions_met": met,
        "conditions_total": total,
        "conditions": conditions,
        "box": box,
        "direction": direction,
        "trade_line": trade_line,
        "mode": mode,
    }


def build_structured(text: str, *, symbol: str | None = None, price: str | None = None,
                     change_pct: float | None = None, priority: str | None = None,
                     meta: dict | None = None) -> dict[str, Any]:
    """Build the structured v2 alert record from plain-text alert content."""
    meta = meta if isinstance(meta, dict) else {}
    raw = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    lines = raw.split("\n")
    first_line = next((line.strip() for line in lines if line.strip()), "")
    header = HEADER_RE.search(first_line)
    title_priority = header.group(1).upper() if header else None
    parsed_symbol = (symbol or (header.group(2) if header else "") or "").strip().upper()
    header_price_num = _to_number(header.group(3)) if header else None
    if price is None and header_price_num is not None:
        price = f"{header_price_num:,.2f}"
    if change_pct is None and header is not None:
        change_pct = _to_number(header.group(4))

    score = direction = conviction_pct = alignment = None
    saw_score_line = False
    saw_section = False
    current: str | None = None
    last_factor: dict | None = None
    buckets: dict[str, list[dict]] = {"BULLISH": [], "BEARISH": [], "NEUTRAL": []}
    levels = None
    cleaned: list[str] = []
    title_norm = _norm(strip_leading_decor(first_line))

    for raw_line in lines:
        indent = len(raw_line) - len(raw_line.lstrip())
        trimmed = raw_line.strip()
        if not trimmed:
            continue
        stripped = strip_leading_decor(trimmed)
        if not stripped:
            continue
        header_match = HEADER_RE.search(trimmed)
        if header_match:
            continue
        if title_norm and (stripped == title_norm or trimmed == first_line):
            continue
        sm = SCORE_RE.match(stripped)
        if sm:
            score = float(sm.group(1))
            direction = sm.group(2).upper()
            conviction_pct = float(sm.group(3))
            saw_score_line = True
            last_factor = None
            continue
        am = ALIGN_RE.match(stripped)
        if am:
            alignment = _norm(am.group(1))
            last_factor = None
            continue
        sec = SECTION_RE.match(stripped)
        if sec:
            current = sec.group(1).upper()
            saw_section = True
            last_factor = None
            continue
        if current:
            if indent >= 4 and last_factor is not None:
                _append_detail(last_factor, trimmed)
                continue
            fm = re.match(r"^([^:]+):\s*(.*)$", stripped)
            if fm:
                label, value = fm.group(1), fm.group(2)
                if re.match(r"^OI\s*S/R$", _norm(label), re.I):
                    parsed_levels = _parse_levels(value)
                    if parsed_levels:
                        levels = parsed_levels
                        last_factor = None
                        continue
                factor = _make_factor(label, value)
                if factor:
                    buckets[current].append(factor)
                    last_factor = factor
                continue
            if indent <= 3:
                with_badge = re.match(r"^(.+?)\s*\[([^\]]+)\]\s*(.*)$", stripped)
                if with_badge:
                    rest = _norm(with_badge.group(3))
                    split = re.match(r"^(.+?)\s+[-–—]\s+(.+)$", rest)
                    factor = {
                        "label": _norm(with_badge.group(1)),
                        "value": split.group(1).strip() if split else rest,
                        "badge": _norm(with_badge.group(2)),
                        "detail": split.group(2).strip() if split else None,
                    }
                    if factor["label"]:
                        buckets[current].append(factor)
                        last_factor = factor
                        continue
                metric = re.match(r"^(.+?)\s+([A-Za-z_][\w\s/-]*=.*)$", stripped)
                if metric:
                    factor = _make_factor(metric.group(1), metric.group(2))
                    if factor:
                        buckets[current].append(factor)
                        last_factor = factor
                        continue
            if last_factor is not None:
                _append_detail(last_factor, trimmed)
                continue
        if not saw_section:
            cleaned.append(strip_leading_decor(trimmed))

    bullish = _factors_out(buckets["BULLISH"])
    bearish = _factors_out(buckets["BEARISH"])
    neutral = _factors_out(buckets["NEUTRAL"])
    is_analysis = saw_section and (bool(bullish or bearish or neutral) or levels is not None)
    setup_card = _parse_setup(lines, raw, header)

    if not is_analysis and setup_card is None:
        cleaned = []
        for line in lines:
            trimmed = line.strip()
            if not trimmed:
                continue
            if title_norm and strip_leading_decor(trimmed) == title_norm:
                continue
            if re.match(r"^[➖—=_*~-]{3,}$", trimmed):
                continue
            if HEADER_RE.search(trimmed):
                continue
            clean = strip_leading_decor(trimmed)
            if clean:
                cleaned.append(clean)

    if not saw_score_line:
        if meta.get("score") is not None:
            score = _to_number(str(meta.get("score")))
        if meta.get("direction"):
            direction = str(meta.get("direction")).upper()
    if conviction_pct is None and meta.get("conviction_pct") is not None:
        conviction_pct = _to_number(str(meta.get("conviction_pct")))
    if alignment is None and meta.get("alignment"):
        alignment = str(meta.get("alignment"))
    if score is None and meta.get("score") is not None:
        score = _to_number(str(meta.get("score")))

    if setup_card is not None and setup_card["type"] == "RANGE_BOUND_SETUP":
        direction = None
    if setup_card is not None and setup_card.get("direction") and not direction:
        direction = setup_card["direction"]

    return {
        "symbol": parsed_symbol,
        "price": price,
        "spot": header_price_num,
        "change_pct": change_pct,
        "priority": (priority or title_priority or "").upper() or None,
        "title_priority": title_priority,
        "score": score,
        "direction": direction,
        "conviction_pct": conviction_pct,
        "alignment": alignment,
        "is_analysis": bool(is_analysis),
        "factors": {"BULLISH": bullish, "BEARISH": bearish, "NEUTRAL": neutral},
        "levels": levels,
        "setup_data": setup_card,
        "text_lines": cleaned,
    }
