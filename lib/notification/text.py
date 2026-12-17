"""Shared notification text helpers (Telegram HTML sanitising, Discord markdown)."""
from __future__ import annotations

import re

TELEGRAM_SAFE_TAGS = {"b", "strong", "i", "em", "u", "ins", "s", "strike",
                      "del", "code", "pre", "a", "tg-spoiler", "blockquote"}


def sanitize_html(text: str) -> str:
    """Sanitise HTML for Telegram's strict parser (strip empty/unsupported tags)."""
    text = re.sub(r"<(\w+)>\s*</\1>", "", text)
    text = re.sub(r"&(?!(amp|lt|gt|quot|apos|#\d+);)", "&amp;", text)

    def _replace_tag(m):
        return m.group(0) if m.group(1).lower() in TELEGRAM_SAFE_TAGS else ""

    text = re.sub(r"</?([a-zA-Z][a-zA-Z0-9-]*)(?:\s[^>]*)?>", _replace_tag, text)
    text = re.sub(r"<(\w+)>\s*</\1>", "", text)
    return text


def html_to_discord(text: str) -> str:
    text = re.sub(r"<b>(.*?)</b>", r"**\1**", text, flags=re.DOTALL)
    text = re.sub(r"<i>(.*?)</i>", r"*\1*", text, flags=re.DOTALL)
    text = re.sub(r"<code>(.*?)</code>", r"`\1`", text, flags=re.DOTALL)
    text = re.sub(r"<pre>(.*?)</pre>", r"```\1```", text, flags=re.DOTALL)
    text = re.sub(r"<[^>]+>", "", text)
    return text
