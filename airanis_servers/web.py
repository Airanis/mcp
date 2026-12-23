"""The web: search (a SearXNG instance) and reading a page (public addresses only).
`python -m airanis_servers.web` (WEB_MCP_PORT, default 8413).

SEARXNG_URL: the SearXNG instance (JSON format enabled), e.g. http://searxng:8080; without it only read_page works.
SEARXNG_SAFESEARCH: 0, 1 or 2 (strict), for an instance of the server given to children.
SEARXNG_LANGUAGE: language of the results (default AIRANIS_LANG).
"""
from __future__ import annotations

import html.parser
import os
import re
from urllib.parse import urlsplit
from typing import Annotated, Literal

from airanis_mcp import McpService, tool

from .common import LANG, client, get_public

SEARXNG_URL = os.environ.get("SEARXNG_URL", "").rstrip("/")
SAFESEARCH = max(0, min(2, int(os.environ.get("SEARXNG_SAFESEARCH", "0") or 0)))
LANGUAGE = os.environ.get("SEARXNG_LANGUAGE", LANG)
MAX_CHARS = 20_000
WIKIMEDIA_ORIGINAL = re.compile(r"^https://upload\.wikimedia\.org/wikipedia/commons/(?!thumb/)([0-9a-f]/[0-9a-f]{2}/)([^?]+)", re.I)


class _Text(html.parser.HTMLParser):
    """Readable text of a page: no scripts, styles, menus or footers; a line per block."""
    SKIP = {"script", "style", "noscript", "svg", "head", "nav", "footer", "aside"}
    BLOCK = {"br", "p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "section", "article"}

    def __init__(self):
        super().__init__()
        self.hidden, self.parts = 0, []

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.hidden += 1
        if tag in self.BLOCK:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.hidden:
            self.hidden -= 1

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)

    def text(self) -> str:
        lines = [" ".join(line.split()) for line in "".join(self.parts).splitlines()]
        return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def page_text(body: str) -> str:
    p = _Text()
    p.feed(body)
    return p.text()


def image_url(result: dict) -> str:
    """An image the phone can load: the source first (a SearXNG thumbnail path is only valid behind its proxy);
    Wikimedia originals of several MB replaced by their 960 px rendering."""
    for candidate in (result.get("img_src"), result.get("thumbnail")):
        value = str(candidate or "").strip()
        if value.startswith("//"):
            value = "https:" + value
        if value.startswith(("https://", "http://")):
            m = WIKIMEDIA_ORIGINAL.match(value)
            if m:
                path, name = m.groups()
                return f"https://upload.wikimedia.org/wikipedia/commons/thumb/{path}{name}/960px-{name + '.png' if name.lower().endswith('.svg') else name}"
            return value
    return ""


class Web(McpService):
    name = "web"
    instructions = "Search the web and read pages. Cite the addresses you used."
    port = 8413

    @tool(readonly=True)
    def search_web(self, query: Annotated[str, "What to search for"],
                   categories: Annotated[Literal["general", "news", "images", "science", "videos", "it", "map"], "Kind of results"] = "general",
                   num_results: Annotated[int, "How many results (at most 20)"] = 8) -> str:
        """Searches the web: title, address and extract of the best results (images: their pictures too)."""
        if not SEARXNG_URL:
            return "No search engine is configured (SEARXNG_URL)."
        params = {"q": query, "categories": categories, "format": "json", "language": LANGUAGE}
        if SAFESEARCH:
            params["safesearch"] = SAFESEARCH
        with client(15) as http:
            r = http.get(f"{SEARXNG_URL}/search", params=params)
        if r.status_code != 200:
            return f"Search failed (HTTP {r.status_code})."
        # Some engines give relative addresses (/go/v1/…, their own redirects): useless outside them.
        results = [x for x in r.json().get("results") or [] if urlsplit(str(x.get("url") or "")).netloc
                   and str(x.get("url")).startswith(("http://", "https://"))][:max(1, min(num_results, 20))]
        if not results:
            return "No result."
        lines = [f"Results for “{query}”:"]
        for i, res in enumerate(results, 1):
            lines.append(f"{i}. {res.get('title') or '?'}\n   {res.get('url', '')}")
            if categories == "images" and image_url(res):
                alt = re.sub(r"[\[\]\r\n]", " ", res.get("title") or "")
                lines.append(f"   ![{alt}]({image_url(res)})")
            if (res.get("content") or "").strip():
                lines.append(f"   {res['content'].strip()[:400]}")
        return "\n".join(lines)

    @tool(readonly=True)
    def read_page(self, url: Annotated[str, "Address of the page (http or https)"],
                  max_chars: Annotated[int, "How much text at most"] = 12000) -> str:
        """Reads a web page (or a text file) and returns its readable text."""
        try:
            page = get_public(url)
        except Exception as exc:
            return f"Cannot read {url}: {exc}"
        if page.status >= 400:
            return f"Cannot read {url}: HTTP {page.status}"
        text = page_text(page.text) if page.content_type == "text/html" else page.text
        limit = max(500, min(max_chars, MAX_CHARS))
        if len(text) > limit:
            text = text[:limit] + f"\n[… cut at {limit} characters]"
        return f"Source: {page.url}\n\n{text}"


if __name__ == "__main__":
    Web().run()
