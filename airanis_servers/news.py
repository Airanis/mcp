"""News: recent articles on a subject or a period, from the news engines of a SearXNG instance and from RSS/Atom
feeds you choose, merged, without duplicates, sorted; and the full text of an article.
`python -m airanis_servers.news` (NEWS_MCP_PORT, default 8419).

SEARXNG_URL: SearXNG instance (JSON format enabled). NEWS_FEEDS: RSS/Atom feed addresses, comma-separated or one per
line in a file (NEWS_FEEDS=/path/feeds.txt); they are read when asked (a few minutes of cache), nothing is collected.
NEWS_TIMEZONE: for "today", "yesterday"… (default UTC).
"""
from __future__ import annotations

import html
import math
import os
import re
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from zoneinfo import ZoneInfo

from defusedxml import ElementTree

from airanis_mcp import McpService, tool

from .common import LANG, client, get_public

SEARXNG_URL = os.environ.get("SEARXNG_URL", "").rstrip("/")
TZ = ZoneInfo(os.environ.get("NEWS_TIMEZONE", "UTC"))
UTC = timezone.utc
MAX_LIMIT, RRF_K, FEED_CACHE = 50, 61, 600


def feeds() -> list[str]:
    raw = os.environ.get("NEWS_FEEDS", "").strip()
    if raw and "://" not in raw and Path(raw).is_file():
        raw = Path(raw).read_text()
    return [u.strip() for u in re.split(r"[,\n]", raw) if u.strip() and not u.strip().startswith("#")]


def normalize(value: str) -> str:
    value = unicodedata.normalize("NFKD", value or "").encode("ascii", "ignore").decode("ascii").lower()
    return " ".join(re.findall(r"[^\W_]+", value))


def strip_html(value: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", value or "")).split())


_TRACKING = re.compile(r"^(utm_|fbclid|gclid|ocid|cmpid|at_|xtor|ns_|mc_)", re.I)


def canonical_url(url: str) -> str:
    """Duplicate key: host without www, path without its last /, no tracking parameters."""
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return url.strip()
    query = urlencode([(k, v) for k, v in parse_qsl(parts.query) if not _TRACKING.match(k)])
    return urlunsplit(("https", parts.netloc.lower().removeprefix("www."), parts.path.rstrip("/"), query, ""))


def host_name(url: str) -> str:
    return urlsplit(url).netloc.lower().removeprefix("www.")


def parse_date(value) -> datetime | None:
    if not value or value == "None":
        return None
    text = str(value).strip()
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        try:
            moment = parsedate_to_datetime(text)
        except (TypeError, ValueError):
            return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    now = datetime.now(UTC)
    # Some feeds label local time as UTC: "in two hours" means just published; beyond a day, the date is wrong.
    if moment.year < 1990 or moment > now + timedelta(days=1):
        return None
    return min(moment, now)


def show(moment: datetime | None) -> str | None:
    return moment.astimezone(TZ).strftime("%Y-%m-%d %H:%M") if moment else None


# Periods ------------------------------------------------------------------------------------------------------------

_UNITS = [(r"min(?:ute)?s?|mn", timedelta(minutes=1)), (r"h|hr?s?|heures?|hours?", timedelta(hours=1)),
          (r"j|jours?|days?|d", timedelta(days=1)), (r"sem(?:aine)?s?|weeks?|w", timedelta(weeks=1)),
          (r"mois|months?", timedelta(days=30)), (r"ans?|annees?|years?|y", timedelta(days=365))]
_MONTHS = {"janvier": 1, "fevrier": 2, "mars": 3, "avril": 4, "mai": 5, "juin": 6, "juillet": 7, "aout": 8,
           "septembre": 9, "octobre": 10, "novembre": 11, "decembre": 12, "january": 1, "february": 2, "march": 3,
           "april": 4, "may": 5, "june": 6, "july": 7, "august": 8, "september": 9, "october": 10, "november": 11,
           "december": 12}


def _day(d: date) -> datetime:
    return datetime(d.year, d.month, d.day, tzinfo=TZ)


def parse_period(period: str = "", date_from: str = "", date_to: str = "") -> tuple[datetime | None, datetime | None, str]:
    """(start, end exclusive, label); None = open. Understands English and French ("2h", "today", "hier"…)."""
    now = datetime.now(TZ)
    today = now.date()
    if date_from or date_to:
        start = _day(date.fromisoformat(date_from.strip())) if date_from else None
        end = _day(date.fromisoformat(date_to.strip()) + timedelta(days=1)) if date_to else None
        return start, end, f"{date_from or '…'} → {date_to or '…'}"
    text = normalize(period)
    if not text or text in {"tout", "all", "toutes", "any"}:
        return None, None, "any date"
    if re.fullmatch(r"\d{4} \d{2} \d{2}", text):
        d = date.fromisoformat(text.replace(" ", "-"))
        return _day(d), _day(d + timedelta(days=1)), d.isoformat()
    number = re.search(r"(\d+)\s*(" + "|".join(u for u, _ in _UNITS) + r")\b", text)
    if number:
        for pattern, unit in _UNITS:
            if re.fullmatch(pattern, number.group(2)):
                return now - unit * int(number.group(1)), None, f"last {number.group(1)} {number.group(2)}"
    if re.search(r"derniere heure|last hour", text):
        return now - timedelta(hours=1), None, "last hour"
    if re.search(r"avant hier|day before yesterday", text):
        d = today - timedelta(days=2)
        return _day(d), _day(d + timedelta(days=1)), d.isoformat()
    if re.search(r"\bhier\b|yesterday", text):
        d = today - timedelta(days=1)
        return _day(d), _day(today), d.isoformat()
    if re.search(r"aujourd ?hui|today|ce jour|du jour", text):
        return _day(today), None, today.isoformat()
    monday = today - timedelta(days=today.weekday())
    if re.search(r"semaine (derniere|passee|precedente)|last week|previous week", text):
        return _day(monday - timedelta(days=7)), _day(monday), "last week"
    if re.search(r"(cette|la) semaine|this week|semaine en cours", text):
        return _day(monday), None, "this week (since Monday)"
    if re.search(r"week ?end", text):
        saturday = today - timedelta(days=(today.weekday() - 5) % 7)
        return _day(saturday), _day(saturday + timedelta(days=2)), f"weekend of {saturday}"
    first = datetime(today.year, today.month, 1, tzinfo=TZ)
    if re.search(r"mois (dernier|passe|precedent)|last month|previous month", text):
        previous = (first - timedelta(days=1)).replace(day=1)
        return previous, first, f"{previous:%Y-%m}"
    if re.search(r"ce mois|this month|mois en cours", text):
        return first, None, f"{first:%Y-%m}"
    if re.search(r"annee (derniere|passee|precedente)|last year", text):
        return datetime(today.year - 1, 1, 1, tzinfo=TZ), datetime(today.year, 1, 1, tzinfo=TZ), str(today.year - 1)
    if re.search(r"cette annee|this year", text):
        return datetime(today.year, 1, 1, tzinfo=TZ), None, str(today.year)
    for name, month in _MONTHS.items():
        if re.search(rf"\b{name}\b", text):
            y = re.search(r"\b(19|20)\d{2}\b", text)
            year = int(y.group(0)) if y else (today.year if month <= today.month else today.year - 1)
            start = datetime(year, month, 1, tzinfo=TZ)
            end = datetime(year + (month == 12), month % 12 + 1, 1, tzinfo=TZ)
            return start, end, f"{year}-{month:02d}"
    raise ValueError(f"period not understood: {period!r}. Examples: 2h, 24h, today, yesterday, this week, last week, "
                     "7 days, this month, last month, september 2026, or date_from/date_to (YYYY-MM-DD).")


def in_period(moment, start, end) -> bool:
    return moment is not None and (start is None or moment >= start) and (end is None or moment < end)


# Sources ------------------------------------------------------------------------------------------------------------

def search_web(query: str, start, end, language: str, source: str) -> list[dict]:
    """SearXNG news engines. Not every engine dates its results and time_range drops some engines: the dates are
    filtered here; an undated result is kept only from a call the engine filtered itself."""
    if not (SEARXNG_URL and query.strip()):
        return []
    calls = [("", 1), ("", 2)]
    if start:
        span = (end or datetime.now(TZ)) - start
        calls.append(("day" if span <= timedelta(days=1, hours=1) else "week" if span <= timedelta(days=8)
                      else "month" if span <= timedelta(days=32) else "year", 1))
    items = []
    with client(30) as http:
        for time_range, page in calls:
            params = {"q": query, "categories": "news", "format": "json", "language": language or "all", "pageno": page}
            if time_range:
                params["time_range"] = time_range
            try:
                r = http.get(f"{SEARXNG_URL}/search", params=params)
                r.raise_for_status()
                results = r.json().get("results") or []
            except Exception:
                continue
            for res in results:
                url = res.get("url") or ""
                if not url.startswith("http"):
                    continue
                moment = parse_date(res.get("publishedDate"))
                if (start or end) and ((moment is None and not time_range) or (moment and not in_period(moment, start, end))):
                    continue
                if source and source.lower() not in host_name(url):
                    continue
                items.append({"title": strip_html(res.get("title") or url), "url": url, "source": host_name(url),
                              "summary": strip_html(res.get("content") or ""), "date": moment, "origin": "web"})
    return items


_feed_cache: dict[str, tuple[float, list[dict]]] = {}
_feed_lock = threading.Lock()


def _tag(el) -> str:
    return el.tag.rsplit("}", 1)[-1].lower()


def _child(el, *names):
    for c in el:
        if _tag(c) in names:
            return c
    return None


def parse_feed(body: bytes, url: str) -> list[dict]:
    root = ElementTree.fromstring(body)
    channel = _child(root, "channel")
    title_el = _child(root if channel is None else channel, "title")
    feed_name = (title_el.text or "").strip() if title_el is not None and title_el.text else host_name(url)
    items = []
    for el in root.iter():
        if _tag(el) not in ("item", "entry"):
            continue
        link_el = _child(el, "link")
        link = ""
        if link_el is not None:
            link = (link_el.get("href") or link_el.text or "").strip()
        t, s = _child(el, "title"), _child(el, "description", "summary", "content")
        d = _child(el, "pubdate", "published", "updated", "date")
        if link.startswith("http"):
            items.append({"title": strip_html(t.text if t is not None else link), "url": link, "source": feed_name,
                          "summary": strip_html(s.text if s is not None else ""),
                          "date": parse_date(d.text if d is not None else None), "origin": "feeds"})
    return items


def feed_items(url: str) -> list[dict]:
    with _feed_lock:
        cached = _feed_cache.get(url)
    if cached and time.time() - cached[0] < FEED_CACHE:
        return cached[1]
    page = get_public(url, max_bytes=5_000_000)
    items = parse_feed(page.body, url) if page.status < 400 else []
    with _feed_lock:
        _feed_cache[url] = (time.time(), items)
    return items


def search_feeds(query: str, start, end, source: str) -> list[dict]:
    urls = feeds()
    if not urls:
        return []
    with ThreadPoolExecutor(8) as pool:
        lists = list(pool.map(lambda u: _safe(feed_items, u), urls))
    words = [w for w in normalize(query).split() if len(w) > 2]
    found = []
    for item in (i for lst in lists for i in lst):
        if (start or end) and not in_period(item["date"], start, end):
            continue
        if source and source.lower() not in f"{item['source']} {host_name(item['url'])}".lower():
            continue
        text = normalize(f"{item['title']} {item['summary']}")
        hits = sum(w in text for w in words)
        if words and not hits:
            continue
        found.append({**item, "hits": hits})
    found.sort(key=lambda i: (-i["hits"], -(i["date"].timestamp() if i["date"] else 0)))
    return found


def _safe(fn, *args):
    try:
        return fn(*args)
    except Exception:
        return []


def merge(groups: dict[str, list[dict]], sort: str) -> list[dict]:
    """Reciprocal rank fusion: the sources' rankings are not comparable; an article several sources carry goes up."""
    merged, by_title, now = {}, {}, datetime.now(UTC)
    for items in groups.values():
        for rank, item in enumerate(items, 1):
            key = canonical_url(item["url"])
            tkey = normalize(item["title"])[:90]
            key = by_title.get(tkey, key) if len(tkey) > 25 else key
            score = 1.0 / (RRF_K + rank)
            cur = merged.get(key)
            if cur is None:
                merged[key] = {**item, "score": score, "seen_in": [item["source"]]}
                if len(tkey) > 25:
                    by_title[tkey] = key
                continue
            cur["score"] += score
            if item["source"] not in cur["seen_in"]:
                cur["seen_in"].append(item["source"])
            cur["date"] = cur["date"] or item["date"]
            if len(item.get("summary") or "") > len(cur.get("summary") or ""):
                cur["summary"] = item["summary"]
    articles = list(merged.values())
    if sort == "date":
        articles.sort(key=lambda a: a["date"] or datetime(1970, 1, 1, tzinfo=UTC), reverse=True)
    else:
        def relevance(a):   # a little freshness bonus: at equal relevance, today's article first
            age = (now - a["date"]).total_seconds() / 3600 if a["date"] else 24 * 30
            return a["score"] * (1 + 0.25 * math.exp(-max(age, 0) / 72))
        articles.sort(key=relevance, reverse=True)
    return articles


_pages: dict[str, tuple[str, str]] = {}


class News(McpService):
    name = "news"
    instructions = ("News: search_news finds and sorts the articles of a period; read_article reads one whole. "
                    "Always cite the outlet, the date and a direct link for each piece of news.")
    port = 8419

    @tool(readonly=True)
    def search_news(self, query: Annotated[str, "Subject (\"exact phrase\", -excluded word, OR). Empty: latest news of your feeds"] = "",
                    period: Annotated[str, "2h, 24h, today, yesterday, this week, last week, 7 days, this month, last month, september 2026…"] = "",
                    date_from: Annotated[str, "Or a first day, YYYY-MM-DD"] = "",
                    date_to: Annotated[str, "And a last day, YYYY-MM-DD"] = "",
                    scope: Annotated[Literal["all", "feeds", "web"], "all, feeds (your feeds only) or web (news engines only)"] = "all",
                    sort: Literal["relevance", "date"] = "relevance",
                    language: Annotated[str, "Language code for the web (fr, en, de…); default the server's"] = "",
                    source: Annotated[str, "Only one outlet (e.g. bbc, lemonde)"] = "",
                    limit: Annotated[int, "At most 50"] = 15, offset: int = 0) -> dict:
        """Finds, merges and sorts the news of a period, with the count by outlet and by day."""
        scope = scope if scope in ("all", "feeds", "web") else "all"
        sort = "date" if sort == "date" or not query.strip() else "relevance"
        try:
            start, end, label = parse_period(period, date_from, date_to)
        except ValueError as exc:
            return {"error": str(exc)}
        limit = max(1, min(limit, MAX_LIMIT))
        calls = {"feeds": lambda: search_feeds(query, start, end, source),
                 "web": lambda: search_web(query, start, end, language or LANG, source)}
        selected = list(calls) if scope == "all" else [scope]
        with ThreadPoolExecutor(2) as pool:
            groups = dict(zip(selected, pool.map(lambda k: _safe(calls[k]), selected)))
        articles = merge(groups, sort)
        by_source, by_day = {}, {}
        for a in articles:
            by_source[a["source"]] = by_source.get(a["source"], 0) + 1
            if a["date"]:
                day = a["date"].astimezone(TZ).date().isoformat()
                by_day[day] = by_day.get(day, 0) + 1
        result = {
            "query": query or None, "period": {"label": label, "start": show(start), "end": show(end)},
            "scope": scope, "sort": sort, "found": len(articles),
            "by_origin": {k: len(groups.get(k, [])) for k in selected},
            "by_source": dict(sorted(by_source.items(), key=lambda kv: -kv[1])[:12]),
            "by_day": dict(sorted(by_day.items(), reverse=True)[:14]),
            "articles": [{"title": a["title"], "date": show(a["date"]) or "unknown date", "source": a["source"],
                          "url": a["url"], "summary": (a.get("summary") or "")[:320] or None,
                          **({"also_in": a["seen_in"][1:]} if len(a["seen_in"]) > 1 else {})}
                         for a in articles[offset:offset + limit]],
        }
        if offset + limit < len(articles):
            result["more"] = f"Call search_news again with the same parameters and offset={offset + limit}."
        if not articles:
            result["advice"] = ("No article: widen the period, drop words or try in English."
                                if SEARXNG_URL or feeds() else "No news source is configured (SEARXNG_URL, NEWS_FEEDS).")
        return result

    @tool(readonly=True)
    def read_article(self, url: Annotated[str, "Address of the article"], max_chars: int = 12000) -> dict:
        """Full text of an article (extracted here; a paywalled article may be partial)."""
        import trafilatura
        url, max_chars = url.strip(), max(500, min(max_chars, 50000))
        if url in _pages:
            title, text = _pages[url]
        else:
            try:
                page = get_public(url, max_bytes=5_000_000)
                if page.status >= 400:
                    return {"error": f"HTTP {page.status}", "url": url}
            except Exception as exc:
                return {"error": f"page unreachable: {exc}", "url": url}
            text = trafilatura.extract(page.text, url=page.url, include_comments=False, include_tables=False,
                                       favor_precision=True) or ""
            meta = trafilatura.extract_metadata(page.text)
            title = (meta.title if meta else None) or ""
            if text:
                if len(_pages) > 200:
                    _pages.pop(next(iter(_pages)))
                _pages[url] = (title, text)
        if not text:
            return {"error": "no usable text (dynamic, paywalled or anti-robot page)", "url": url}
        return {"title": title or None, "source": host_name(url), "url": url, "text": text[:max_chars],
                "cut": len(text) > max_chars}

    @tool(readonly=True)
    def list_news_sources(self) -> dict:
        """The sources: your RSS/Atom feeds and the web news engines."""
        return {"feeds": feeds(), "web": "SearXNG news engines" if SEARXNG_URL else "not configured"}


if __name__ == "__main__":
    News().run()
