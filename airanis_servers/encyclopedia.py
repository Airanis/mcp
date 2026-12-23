"""Encyclopedia: a short summary of an article, from Wikipedia or Vikidia (the encyclopedia for 8-13 year olds),
with its source. `python -m airanis_servers.encyclopedia` (ENCYCLOPEDIA_MCP_PORT, default 8414).

ENCYCLOPEDIA_LANG: the wikis' language (default AIRANIS_LANG). Only the wikis' own APIs are called.
"""
from __future__ import annotations

import os
import re
from typing import Annotated, Literal
from urllib.parse import quote

from airanis_mcp import McpService, tool

from .common import LANG, client

WIKI_LANG = os.environ.get("ENCYCLOPEDIA_LANG", LANG)
SOURCES = {"wikipedia": ("Wikipedia", f"https://{WIKI_LANG}.wikipedia.org"),
           "vikidia": ("Vikidia", f"https://{WIKI_LANG}.vikidia.org")}


def short(text: str, sentences: int = 4) -> str:
    text = " ".join((text or "").split())
    return " ".join(re.split(r"(?<=[.!?])\s+", text)[:sentences]).strip()


def _api(http, base: str, params: dict) -> dict:
    r = http.get(f"{base}/w/api.php", params={**params, "format": "json"})
    r.raise_for_status()
    return r.json()


def lookup(http, base: str, query: str) -> dict | None:
    """{title, extract, url} of the best article for [query], or None."""
    rows = _api(http, base, {"action": "query", "list": "search", "srsearch": query, "srlimit": 1}).get("query", {}).get("search") or []
    if not rows:
        return None
    pages = _api(http, base, {"action": "query", "prop": "extracts|info", "exintro": 1, "explaintext": 1, "redirects": 1,
                              "inprop": "url", "titles": rows[0]["title"]}).get("query", {}).get("pages") or {}
    for page in pages.values():
        if not page.get("missing") and (page.get("extract") or "").strip():
            title = page.get("title") or rows[0]["title"]
            return {"title": title, "extract": page["extract"].strip(),
                    "url": page.get("fullurl") or f"{base}/wiki/{quote(title.replace(' ', '_'))}"}
    return None


class Encyclopedia(McpService):
    name = "encyclopedia"
    instructions = "Facts and general knowledge, from Wikipedia or Vikidia (for children). Give the source."
    port = 8414

    @tool(readonly=True)
    def search_encyclopedia(self, query: Annotated[str, "Subject to look for"],
                            source: Annotated[Literal["vikidia", "wikipedia"], "vikidia (for children) or wikipedia"] = "wikipedia",
                            sentences: Annotated[int, "Length of the summary, in sentences"] = 4) -> str:
        """Short summary of an encyclopedia article (Wikipedia, or Vikidia for children), with its source."""
        query = (query or "").strip()
        if not query:
            return "Nothing to look for."
        order = [source, "wikipedia"] if source == "vikidia" else ["wikipedia"]
        with client(12, follow_redirects=True) as http:
            for key in order:
                label, base = SOURCES[key]
                try:
                    found = lookup(http, base, query)
                except Exception as exc:
                    found, error = None, exc
                    if key == order[-1]:
                        return f"{label} cannot be reached for now ({type(error).__name__})."
                if found:
                    note = f"{SOURCES[source][0]} has nothing clear; from {label}: " if key != source else ""
                    return f"{note}{label} — {found['title']}: {short(found['extract'], max(1, min(sentences, 12)))} Source: {found['url']}"
        return f"No clear article for “{query}”."


if __name__ == "__main__":
    Encyclopedia().run()
