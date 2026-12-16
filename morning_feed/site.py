"""Builds the page: the template with the day's data embedded as JSON."""

from __future__ import annotations

import html
import json
from pathlib import Path

TEMPLATE = Path(__file__).with_name("template.html")

_ESCAPES = (("&", "\\u0026"), ("<", "\\u003c"), (">", "\\u003e"), (" ", "\\u2028"), (" ", "\\u2029"))


def embed_json(data) -> str:
    """JSON that is safe inside a <script> element: no character that HTML could act on."""
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    for char, escaped in _ESCAPES:
        text = text.replace(char, escaped)
    return text


def render_page(page_data: dict) -> str:
    template = TEMPLATE.read_text(encoding="utf-8")
    title = html.escape(str(page_data.get("title") or "Morning feed"), quote=True)
    return template.replace("__PAGE_TITLE__", title).replace("__FEED_DATA__", embed_json(page_data))
