"""Long documents (novels, reports, big PDFs): split into sections (chapters), searched by keywords and by meaning,
read section by section, with a reading note per section prepared in the background by the model, and analysed as
a whole. `python -m airanis_servers.reading` (READING_MCP_PORT, default 8421).

The documents come from the client: a long text it extracted from a file is sent whole in the request's files
(the harness fills the hidden "files" parameter); it is indexed here the first time it is seen, once per person
(the harness gives a key of the caller in "airanis_user", never their id). The conversation's documents come first
when the model names none.

READING_DB: SQLite file (default data/reading.db). READING_LLM_URL / READING_LLM_MODEL: an Ollama-compatible
server for the notes and analyses (/api/chat). READING_EMBED_URL / READING_EMBED_MODEL: embeddings (/api/embed,
default bge-m3; without it, search by keywords only). READING_ACTIVITY_URL: the harness's /activity, to prepare the
notes only when no conversation is being answered. READING_KEEP_DAYS: documents unused for that long are forgotten
(default 90).
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sqlite3
import threading
import time
import unicodedata
import uuid
from pathlib import Path
from typing import Annotated

import httpx
import numpy as np

from airanis_mcp import McpService, tool

from .common import LANG

log = logging.getLogger("airanis.reading")
DB = Path(os.environ.get("READING_DB", "data/reading.db"))
LLM_URL = os.environ.get("READING_LLM_URL", "").rstrip("/")
LLM_MODEL = os.environ.get("READING_LLM_MODEL", "")
EMBED_URL = os.environ.get("READING_EMBED_URL", LLM_URL).rstrip("/")
EMBED_MODEL = os.environ.get("READING_EMBED_MODEL", "bge-m3")
ACTIVITY_URL = os.environ.get("READING_ACTIVITY_URL", "")
KEEP_DAYS = float(os.environ.get("READING_KEEP_DAYS", "90"))
MIN_CHARS = 200
MAX_CHARS = 12_000_000          # ~5 000 pages
SECTION_MAX = 60_000            # longer sections are cut on a paragraph
NOTE_INPUT = 45_000             # text given to the model per note call
READ_MAX = 12_000               # text returned by read_document at once
CALM = 120                      # seconds without conversation before preparing notes
PAGE_RE = re.compile(r"<!-- page (\d+) -->\n?")
HEADING_RE = re.compile(r"^(#{1,3}) +(.+?)\s*#*\s*$", re.M)
CHAPTER_RE = re.compile(
    r"(?:(?:^|(?<=[.!?»”:)…] ))(?:\*\*)?(?P<word>chapitre|chapter|prologue|épilogue|epilogue)"
    r"|(?<=\s)(?P<word2>(?-i:CHAPITRE|CHAPTER)))"
    r"(?P<num>\s+(?:[IVXLCDM]{1,7}|\d{1,3}|premier|première|first|[a-zé]+i[eè]me))?\b\.?(?:\*\*)?", re.I | re.M)
LINE_CHAPTER_RE = re.compile(r"^(?:[IVXLC]{1,7}|\d{1,3})\.?$", re.M)
ROMAN = {"I": 1, "V": 5, "X": 10, "L": 50, "C": 100, "D": 500, "M": 1000}
STOP = set("le la les un une des de du d l a au aux et ou en on y est sont que qui quoi quand comment pourquoi peut "
           "il elle ils elles je tu nous vous ce cet cette ces se sa son ses mon ma mes ne pas plus dans pour par sur "
           "avec sans quel quelle quels quelles tout tous the of to is and in it a an what who when where how why on"
           .split())
TEXT_TYPES = ("text/plain", "text/markdown")

PROMPTS = {
    "en": {
        "note": ("You write the reading note of ONE section of a long document (novel, story, essay, report). Answer in "
                 "concise Markdown, no introduction or conclusion, with exactly these headings:\n**Summary**: 4 to 8 "
                 "sentences, in the order of the text.\n**People**: one per line, \"Name — role; what they do, say or learn "
                 "here\" (or \"none\"). For a non-narrative document: actors, organisations, cited authors.\n**Places and "
                 "times**: places, dates, days, hours, seasons, durations, ages, as written.\n**To remember**: facts, "
                 "objects, promises, secrets, revelations, figures, details that matter later.\nInvent nothing."),
        "analyse": ("You analyse a long document from its reading notes per section (or its full text when given). "
                    "Answer the instruction precisely, without filler. Cite the section (§n) and the page when known. "
                    "Invent nothing: if the notes are not enough to decide, say so and name the sections to read again."),
        "partial": "Partial notes (part of the document only): note everything useful for the instruction, without concluding.",
        "answer": "Answer the instruction.",
        "summary_head": "**Summary**",
    },
    "fr": {
        "note": ("Tu prépares la fiche de lecture d'UNE section d'un long document (roman, récit, essai, rapport). "
                 "Réponds en français, en Markdown concis, sans introduction ni conclusion, avec exactement ces "
                 "rubriques :\n**Résumé** : 4 à 8 phrases, dans l'ordre du texte.\n**Personnages** : un par ligne, « Nom "
                 "— rôle ; ce qu'il fait, dit ou apprend ici » (ou « aucun »). Pour un document non narratif : acteurs, "
                 "organisations, auteurs cités.\n**Lieux et moments** : lieux, dates, jours, heures, saisons, durées, "
                 "âges, tels qu'écrits.\n**À retenir** : faits, objets, promesses, secrets, révélations, chiffres, détails "
                 "qui comptent pour la suite.\nN'invente rien : seulement ce que dit le texte."),
        "analyse": ("Tu analyses un long document à partir de ses fiches de lecture par section (ou de son texte intégral "
                    "quand il est fourni). Réponds à la consigne en français, précisément et sans remplissage. Cite la "
                    "section (§n) et la page quand elles sont connues. N'invente rien : si les fiches ne suffisent pas "
                    "pour trancher, dis-le et indique quelles sections relire."),
        "partial": "Notes partielles (une partie du document seulement) : relève tout ce qui sert la consigne, sans conclure.",
        "answer": "Réponds à la consigne.",
        "summary_head": "**Résumé**",
    },
}
P = PROMPTS.get(LANG, PROMPTS["en"])

SCHEMA = """
CREATE TABLE IF NOT EXISTS docs (
  id TEXT PRIMARY KEY, owner TEXT NOT NULL, name TEXT NOT NULL, digest TEXT NOT NULL, pages INTEGER, words INTEGER,
  page_map TEXT, state TEXT NOT NULL DEFAULT 'indexing', created REAL, used REAL);
CREATE UNIQUE INDEX IF NOT EXISTS docs_owner_digest ON docs(owner, digest);
CREATE TABLE IF NOT EXISTS doc_conversations (doc_id TEXT, conversation TEXT, seen REAL, PRIMARY KEY (doc_id, conversation));
CREATE TABLE IF NOT EXISTS sections (
  doc_id TEXT, num INTEGER, title TEXT, start INTEGER, end_ INTEGER, page_start INTEGER, page_end INTEGER,
  words INTEGER, note TEXT, PRIMARY KEY (doc_id, num));
CREATE TABLE IF NOT EXISTS texts (doc_id TEXT PRIMARY KEY, content TEXT);
CREATE VIRTUAL TABLE IF NOT EXISTS passages USING fts5(
  text, doc_id UNINDEXED, section UNINDEXED, page UNINDEXED, start UNINDEXED,
  tokenize = 'unicode61 remove_diacritics 2');
CREATE TABLE IF NOT EXISTS vectors (passage INTEGER PRIMARY KEY, doc_id TEXT, vec BLOB);
CREATE INDEX IF NOT EXISTS vectors_doc ON vectors(doc_id);
"""


class Unavailable(Exception):
    """The model server is down or busy: try again later."""


def connect() -> sqlite3.Connection:
    DB.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB, timeout=30, check_same_thread=False)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.executescript(SCHEMA)
    return con


def norm(s: str) -> str:
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()


# Splitting -----------------------------------------------------------------------------------------------------------

def strip_pages(markdown: str) -> tuple[str, list[tuple[int, int]]]:
    """The text without its page marks (<!-- page N -->), and [(position, page)]."""
    out, marks, pos, length = [], [], 0, 0
    for m in PAGE_RE.finditer(markdown):
        out.append(markdown[pos:m.start()])
        length += m.start() - pos
        marks.append((length, int(m.group(1))))
        pos = m.end()
    out.append(markdown[pos:])
    return "".join(out), marks


def page_at(marks: list, offset: int) -> int | None:
    page = None
    for pos, p in marks:
        if pos > offset:
            break
        page = p
    return page


def number(num: str) -> int | None:
    num = (num or "").strip().upper()
    if num.isdigit():
        return int(num)
    if num in ("PREMIER", "PREMIÈRE", "FIRST"):
        return 1
    if num and all(c in ROMAN for c in num):
        return sum(-ROMAN[c] if k + 1 < len(num) and ROMAN[num[k + 1]] > ROMAN[c] else ROMAN[c] for k, c in enumerate(num))
    return None


def chapters(text: str) -> list[tuple[int, str]]:
    """"Chapter …" cuts (with a short subtitle from the next line), else numbers alone on their line. A table of
    contents (marks close together) is ignored; when numbering restarts at 1, chapters get their part."""
    found = []
    for m in CHAPTER_RE.finditer(text):
        word = m.group("word") or m.group("word2")
        if word.lower().startswith("chap") and not m.group("num"):
            continue
        num = (m.group("num") or "").strip()
        title = f"{word.capitalize()}{(' ' + num) if num else ''}"
        rest = text[m.end():m.end() + 200].lstrip(" .")
        line = rest.split("\n", 1)[0].strip(" .*")
        if not line:
            nxt = rest.lstrip("\n").split("\n", 1)[0].strip(" .*")
            line = nxt if 0 < len(nxt) <= 80 and not nxt.endswith(("»", ",")) else ""
        if 0 < len(line) <= 80:
            title += f". {line.replace('*', '')}"
        found.append((m.start(), title, number(num)))
    if len(found) < 3:
        found = [(m.start(), f"Chapter {m.group(0).strip(' .')}", number(m.group(0).strip(" ."))) for m in
                 LINE_CHAPTER_RE.finditer(text) if text[max(0, m.start() - 2):m.start()] in ("\n\n", "")]
    found = [t for k, t in enumerate(found) if k + 1 == len(found) or found[k + 1][0] - t[0] >= 1500]
    part, previous, out = 1, None, []
    for pos, title, n in found:
        if n is not None and previous is not None and n <= previous and n == 1:
            part += 1
        previous = n if n is not None else previous
        out.append((pos, title, part))
    if part > 1:
        return [(pos, f"Part {p} — {t}") for pos, t, p in out]
    return [(pos, t) for pos, t, _ in out]


def sections(text: str) -> list[dict]:
    """Markdown headings (the level giving at least 3 sections), else chapter marks, else ~20 000-character slices;
    tiny sections merged with the next, long ones cut on a paragraph."""
    heads = [(m.start(), len(m.group(1)), m.group(2).strip(" *_")) for m in HEADING_RE.finditer(text)]
    cuts: list[tuple[int, str]] = []
    for level in (1, 2, 3):
        cand = [(pos, t) for pos, lv, t in heads if lv <= level]
        if len(cand) >= 3:
            cuts = cand
            break
    if not cuts:
        cand = chapters(text)
        if len(cand) >= 3:
            cuts = cand
    secs: list[dict] = []
    if cuts:
        if cuts[0][0] > 200:
            cuts = [(0, "Start")] + cuts
        for i, (pos, title) in enumerate(cuts):
            secs.append({"title": title[:120], "start": pos, "end": cuts[i + 1][0] if i + 1 < len(cuts) else len(text)})
        merged: list[dict] = []
        for s in secs:
            if merged and merged[-1]["end"] - merged[-1]["start"] < 400:
                merged[-1] = {"title": f"{merged[-1]['title']} — {s['title']}"[:160], "start": merged[-1]["start"], "end": s["end"]}
            else:
                merged.append(s)
        secs = merged
    else:
        pos = 0
        while pos < len(text):
            end = min(len(text), pos + 20_000)
            if end < len(text):
                cut = text.rfind("\n\n", pos + 10_000, end)
                end = cut if cut > 0 else end
            secs.append({"title": f"Part {len(secs) + 1}", "start": pos, "end": end})
            pos = end
    out: list[dict] = []
    for s in secs:
        if s["end"] - s["start"] <= SECTION_MAX:
            out.append(s)
            continue
        pos, k = s["start"], 1
        while pos < s["end"]:
            end = min(s["end"], pos + SECTION_MAX // 2)
            if end < s["end"]:
                cut = text.rfind("\n\n", pos + SECTION_MAX // 4, end)
                end = cut if cut > 0 else end
            out.append({"title": s["title"] if k == 1 else f"{s['title']} ({k})", "start": pos, "end": end})
            pos, k = end, k + 1
    return out


def passages(text: str, start: int, end: int, size: int = 912, overlap: int = 196):
    """(position, text) of overlapping passages, cut at the end of a sentence when possible."""
    i = start
    while i < end:
        j = min(end, i + size)
        if j < end:
            cut = max(text.rfind(". ", i + size // 2, j), text.rfind("\n", i + size // 2, j))
            j = cut + 1 if cut > 0 else j
        piece = re.sub(r"\s+", " ", text[i:j]).strip()
        if piece:
            yield i, piece
        if j >= end:
            break
        i = max(i + 1, j - overlap)


# Indexing ------------------------------------------------------------------------------------------------------------

def digest_of(text: str) -> str:
    return hashlib.sha256(re.sub(r"\s+", " ", text).strip().encode()).hexdigest()


def ingest(con, owner: str, name: str, markdown: str, conversation: str = "") -> sqlite3.Row:
    """The document of this person with this text, indexed now if it is new (notes and vectors come later)."""
    if len(markdown) > MAX_CHARS:
        raise ValueError("document too long (more than ~5 000 pages)")
    text, marks = strip_pages(markdown)
    if len(re.sub(r"\W", "", text)) < MIN_CHARS:
        raise ValueError(f"{name}: empty or unreadable document")
    digest = digest_of(text)
    now = time.time()
    with con:
        doc = con.execute("SELECT * FROM docs WHERE owner=? AND digest=?", (owner, digest)).fetchone()
        if doc is None:
            doc_id = uuid.uuid4().hex[:20]
            con.execute("INSERT INTO docs (id, owner, name, digest, pages, words, page_map, created, used) VALUES (?,?,?,?,?,?,?,?,?)",
                        (doc_id, owner, name[:200], digest, marks[-1][1] if marks else None, len(text.split()),
                         json.dumps(marks), now, now))
            con.execute("INSERT INTO texts VALUES (?,?)", (doc_id, text))
            for n, s in enumerate(sections(text), 1):
                con.execute("INSERT INTO sections (doc_id, num, title, start, end_, page_start, page_end, words) VALUES (?,?,?,?,?,?,?,?)",
                            (doc_id, n, s["title"], s["start"], s["end"], page_at(marks, s["start"]),
                             page_at(marks, max(s["start"], s["end"] - 1)), len(text[s["start"]:s["end"]].split())))
                for pos, piece in passages(text, s["start"], s["end"]):
                    con.execute("INSERT INTO passages (text, doc_id, section, page, start) VALUES (?,?,?,?,?)",
                                (piece, doc_id, n, page_at(marks, pos), pos))
            log.info("document %s indexed", doc_id)
        else:
            doc_id = doc["id"]
            con.execute("UPDATE docs SET used=? WHERE id=?", (now, doc_id))
        if conversation:
            con.execute("INSERT OR REPLACE INTO doc_conversations VALUES (?,?,?)", (doc_id, conversation[:80], now))
    return con.execute("SELECT * FROM docs WHERE id=?", (doc_id,)).fetchone()


def forget_old(con) -> None:
    old = [r[0] for r in con.execute("SELECT id FROM docs WHERE used < ?", (time.time() - KEEP_DAYS * 86400,))]
    with con:
        for doc_id in old:
            delete(con, doc_id)


def delete(con, doc_id: str) -> None:
    for table in ("sections", "texts", "vectors", "doc_conversations"):
        con.execute(f"DELETE FROM {table} WHERE doc_id=?", (doc_id,))
    con.execute("DELETE FROM passages WHERE doc_id=?", (doc_id,))
    con.execute("DELETE FROM docs WHERE id=?", (doc_id,))


# Model and embeddings ------------------------------------------------------------------------------------------------

def embed(texts: list[str]) -> np.ndarray:
    r = httpx.post(f"{EMBED_URL}/api/embed", json={"model": EMBED_MODEL, "input": texts}, timeout=300)
    r.raise_for_status()
    v = np.asarray(r.json()["embeddings"], dtype=np.float32)
    return v / np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-9)


def ask_model(system: str, user: str, max_tokens: int = 1500) -> str:
    if not (LLM_URL and LLM_MODEL):
        raise Unavailable("no model configured (READING_LLM_URL, READING_LLM_MODEL)")
    try:
        r = httpx.post(f"{LLM_URL}/api/chat", timeout=900, json={
            "model": LLM_MODEL, "stream": False, "think": False,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
            "options": {"temperature": 0.2, "num_predict": max_tokens}})
    except httpx.HTTPError as exc:
        raise Unavailable(str(exc)) from exc
    if r.status_code in (502, 503, 504):
        raise Unavailable(f"model server {r.status_code}")
    r.raise_for_status()
    return (r.json().get("message", {}).get("content") or "").strip()


def busy(calm: float = CALM) -> bool:
    """A conversation was answered less than [calm] seconds ago (the harness's /activity)."""
    if not ACTIVITY_URL:
        return False
    try:
        data = httpx.get(ACTIVITY_URL, timeout=5).json()
    except Exception:
        return False
    idle = data.get("idle_seconds")
    return bool(data.get("active")) or (idle is not None and idle < calm)


def label(s) -> str:
    pages = ""
    if s["page_start"]:
        pages = f", p. {s['page_start']}" + (f"–{s['page_end']}" if s["page_end"] and s["page_end"] != s["page_start"] else "")
    return f"§{s['num']} {s['title']}{pages}"


def note_for(name: str, sec, text: str) -> str:
    pages = f", pages {sec['page_start']}–{sec['page_end']}" if sec["page_start"] else ""
    parts = [text[i:i + NOTE_INPUT] for i in range(0, len(text), NOTE_INPUT)] or [""]
    return "\n\n".join(ask_model(P["note"], f"Document: {name}\nSection {sec['num']}: {sec['title']}{pages}"
                                 + (f" ({k}/{len(parts)})" if len(parts) > 1 else "") + f"\n\n{part}")
                       for k, part in enumerate(parts, 1))


def ready_if_done(con, doc_id: str) -> None:
    left = con.execute("SELECT (SELECT count(*) FROM sections WHERE doc_id=? AND note IS NULL) + "
                       "(SELECT count(*) FROM passages p LEFT JOIN vectors v ON v.passage = p.rowid "
                       " WHERE p.doc_id=? AND v.passage IS NULL)", (doc_id, doc_id)).fetchone()[0]
    if not left:
        with con:
            con.execute("UPDATE docs SET state='ready' WHERE id=?", (doc_id,))


def step_vectors(con) -> bool:
    if not EMBED_URL:
        return False
    while busy(30):
        time.sleep(5)
    batch = con.execute("SELECT p.rowid, p.text, p.doc_id FROM passages p JOIN docs d ON d.id = p.doc_id "
                        "LEFT JOIN vectors v ON v.passage = p.rowid WHERE d.state != 'ready' AND v.passage IS NULL "
                        "ORDER BY d.created, p.rowid LIMIT 8").fetchall()
    if not batch:
        return False
    vecs = embed([r["text"] for r in batch])
    with con:
        for r, v in zip(batch, vecs):
            con.execute("INSERT OR REPLACE INTO vectors VALUES (?,?,?)", (r["rowid"], r["doc_id"], v.tobytes()))
    ready_if_done(con, batch[0]["doc_id"])
    return True


def step_notes(con) -> bool:
    if not (LLM_URL and LLM_MODEL):
        return False
    if not con.execute("SELECT 1 FROM sections s JOIN docs d ON d.id = s.doc_id WHERE d.state != 'ready' AND s.note IS NULL LIMIT 1").fetchone():
        return False
    while busy():
        time.sleep(10)
    sec = con.execute("SELECT s.*, d.name FROM sections s JOIN docs d ON d.id = s.doc_id WHERE d.state != 'ready' "
                      "AND s.note IS NULL ORDER BY d.created, s.num LIMIT 1").fetchone()
    if not sec:
        return False
    text = con.execute("SELECT substr(content, ?, ?) FROM texts WHERE doc_id=?",
                       (sec["start"] + 1, sec["end_"] - sec["start"], sec["doc_id"])).fetchone()
    if text is None:
        return True
    try:
        note = note_for(sec["name"], sec, text[0])
    except Unavailable:
        raise
    except Exception as exc:
        log.warning("note %s/%s failed: %s", sec["doc_id"], sec["num"], exc)
        note = f"(no note: {type(exc).__name__}; read the section with read_document)"
    with con:
        con.execute("UPDATE sections SET note=? WHERE doc_id=? AND num=? AND note IS NULL", (note, sec["doc_id"], sec["num"]))
    ready_if_done(con, sec["doc_id"])
    return True


wake = threading.Event()


def worker(step, name: str) -> None:
    con = connect()
    while True:
        try:
            forget_old(con)
            if step(con):
                continue
        except Unavailable as exc:
            log.warning("%s paused: %s", name, exc)
            time.sleep(60)
            continue
        except Exception:
            log.exception("background work failed (%s)", name)
            time.sleep(30)
            continue
        wake.wait(300)
        wake.clear()


# Search --------------------------------------------------------------------------------------------------------------

def search(con, doc_id: str, question: str, n: int = 6) -> list[sqlite3.Row]:
    """Passages by keywords (bm25) and by meaning, merged by reciprocal rank, in the order of the text."""
    scores: dict[int, float] = {}
    words = [w for w in re.findall(r"\w{2,}", norm(question)) if w not in STOP][:12]
    if words:
        for k, r in enumerate(con.execute("SELECT rowid FROM passages WHERE passages MATCH ? AND doc_id=? "
                                          "ORDER BY bm25(passages) LIMIT 40", (" OR ".join(f'"{w}"' for w in words), doc_id))):
            scores[r[0]] = scores.get(r[0], 0) + 1 / (60 + k)
    rows = con.execute("SELECT passage, vec FROM vectors WHERE doc_id=?", (doc_id,)).fetchall()
    if rows:
        try:
            q = embed([question])[0]
            sims = np.frombuffer(b"".join(r[1] for r in rows), dtype=np.float32).reshape(len(rows), -1) @ q
            for k, i in enumerate(np.argsort(-sims)[:40]):
                scores[rows[int(i)][0]] = scores.get(rows[int(i)][0], 0) + 1 / (60 + k)
        except Exception as exc:
            log.warning("search by meaning unavailable: %s", type(exc).__name__)
    best = sorted(scores, key=lambda rid: -scores[rid])[:n]
    if not best:
        return []
    found = {r["rowid"]: r for r in con.execute(
        f"SELECT p.rowid, p.text, p.section, p.page, p.start, s.title FROM passages p JOIN sections s "
        f"ON s.doc_id = p.doc_id AND s.num = p.section WHERE p.rowid IN ({','.join('?' * len(best))})", best)}
    return sorted((found[r] for r in best if r in found), key=lambda r: r["start"])


def span(spec, n_max: int) -> list[int]:
    """"3", "3-7", "1,4,9"; empty = all."""
    spec = str(spec or "").strip()
    if not spec or spec.lower() in ("all", "tout", "toutes", "*"):
        return list(range(1, n_max + 1))
    nums: set[int] = set()
    for part in re.split(r"[,; ]+", spec):
        m = re.fullmatch(r"(\d+)\s*[-–à]\s*(\d+)", part)
        if m:
            nums.update(range(int(m.group(1)), int(m.group(2)) + 1))
        elif part.isdigit():
            nums.add(int(part))
    return sorted(k for k in nums if 1 <= k <= n_max)


def summary_of(note: str) -> str:
    m = re.search(r"\*\*(?:Summary|Résumé)\*\*\s*:?\s*(.+?)(?=\n\*\*|\Z)", note or "", re.S)
    return (m.group(1) if m else (note or "")[:500]).strip()[:700]


# Server --------------------------------------------------------------------------------------------------------------

Document = Annotated[str, "Name (approximate) or id of the document; empty: the last long document of the conversation"]
Files = Annotated[list[dict], "Filled by the harness"]
User = Annotated[str, "Filled by the harness"]
Conversation = Annotated[str, "Filled by the harness"]


class Reading(McpService):
    name = "reading"
    instructions = ("Long documents attached to the conversation (novels, reports, big PDFs): plan, search, read, "
                    "reading notes, analysis. Never answer about their content from memory.")
    port = 8421

    def setup(self) -> None:
        connect().close()
        threading.Thread(target=worker, args=(step_vectors, "vectors"), daemon=True).start()
        threading.Thread(target=worker, args=(step_notes, "notes"), daemon=True).start()

    def _doc(self, con, owner: str, conversation: str, files, document: str):
        if not owner:
            raise LookupError("no person: these tools need a signed-in account")
        for f in files or []:
            name, kind = str(f.get("name") or "document"), str(f.get("type") or "")
            if kind in TEXT_TYPES or name.lower().endswith((".txt", ".md")):
                import base64
                text = base64.b64decode(str(f.get("data") or "").split(",", 1)[-1]).decode("utf-8", errors="replace")
                if len(text) >= MIN_CHARS:
                    ingest(con, owner, re.sub(r"\.(txt|md)$", "", name) if name.count(".") > 1 else name, text, conversation)
                    wake.set()
        docs = con.execute("SELECT d.*, (SELECT max(seen) FROM doc_conversations c WHERE c.doc_id = d.id AND c.conversation = ?) seen "
                           "FROM docs d WHERE owner=? ORDER BY created DESC", (conversation, owner)).fetchall()
        if not docs:
            raise LookupError("no long document here: attach the file to the message")
        want = (document or "").strip()
        if want:
            for d in docs:
                if d["id"] == want:
                    return d
            target = norm(want)
            hits = [d for d in docs if target in norm(d["name"]) or norm(d["name"].rsplit(".", 1)[0]) in target]
            if hits:
                return sorted(hits, key=lambda d: -(d["seen"] or 0))[0]
            raise LookupError(f"no document {want!r}; documents: " + ", ".join(d["name"] for d in docs[:10]))
        mine = [d for d in docs if d["seen"]]
        return max(mine, key=lambda d: d["seen"]) if mine else docs[0]

    def _state(self, con, d) -> str:
        if d["state"] == "ready":
            return "ready"
        n, notes = con.execute("SELECT count(*), count(note) FROM sections WHERE doc_id=?", (d["id"],)).fetchone()
        np_, nv = con.execute("SELECT (SELECT count(*) FROM passages WHERE doc_id=?), (SELECT count(*) FROM vectors WHERE doc_id=?)",
                              (d["id"], d["id"])).fetchone()
        return (f"being prepared: reading notes {notes}/{n}, search by meaning {round(100 * nv / max(np_, 1))} % "
                "(search by keywords already works)")

    def _head(self, con, d) -> str:
        size = f"{d['pages']} pages, " if d["pages"] else ""
        return f"“{d['name']}” ({size}{d['words']} words) — {self._state(con, d)}"

    def _run(self, work):
        con = connect()
        try:
            return work(con)
        except (LookupError, ValueError) as exc:
            return f"Not done: {exc}."
        except Unavailable as exc:
            return f"Not done: the model is unavailable for now ({exc})."
        finally:
            con.close()

    @tool(readonly=True, takes=["document"])
    def long_documents(self, files: Files = None, airanis_user: User = "", airanis_conversation: Conversation = "") -> str:
        """The person's long documents (novels, big PDFs…) and how far their preparation is."""
        def work(con):
            if files:
                try:
                    self._doc(con, airanis_user, airanis_conversation, files, "")
                except LookupError:
                    pass
            docs = con.execute("SELECT * FROM docs WHERE owner=? ORDER BY created DESC", (airanis_user,)).fetchall()
            if not docs:
                return "No long document for this person."
            return "Long documents:\n" + "\n".join(f"- {self._head(con, d)}" for d in docs)
        return self._run(work)

    @tool(readonly=True, takes=["document"])
    def plan_document(self, document: Document = "", files: Files = None, airanis_user: User = "",
                      airanis_conversation: Conversation = "") -> str:
        """Plan of a long document: its sections (chapters) with pages and words."""
        def work(con):
            d = self._doc(con, airanis_user, airanis_conversation, files, document)
            secs = con.execute("SELECT * FROM sections WHERE doc_id=? ORDER BY num", (d["id"],)).fetchall()
            return self._head(con, d) + "\n" + "\n".join(f"{label(s)} — {s['words']} words" + ("" if s["note"] else " (note to come)")
                                                         for s in secs)
        return self._run(work)

    @tool(readonly=True, takes=["document"])
    def search_document(self, question: Annotated[str, "The full question"], document: Document = "",
                        n: Annotated[int, "Passages, 1-12"] = 6, files: Files = None, airanis_user: User = "",
                        airanis_conversation: Conversation = "") -> str:
        """Passages of a long document that answer a question, with their section and page."""
        def work(con):
            d = self._doc(con, airanis_user, airanis_conversation, files, document)
            rows = search(con, d["id"], question, max(1, min(12, n)))
            qwords = {w for w in re.findall(r"\w{3,}", norm(question)) if w not in STOP}
            titled = []
            for s in con.execute("SELECT * FROM sections WHERE doc_id=? ORDER BY num", (d["id"],)):
                twords = {w for w in re.findall(r"\w{3,}", norm(re.sub(r"^(chapitre|chapter)\s+\S+\.?\s*", "", s["title"], flags=re.I)))
                          if w not in STOP}
                common = qwords & twords
                if twords and (len(common) >= 2 or common == twords):
                    titled.append(s)
            if not rows and not titled:
                return f"{self._head(con, d)}\nNo passage for “{question}”: try other words, or the reading notes."
            out = [self._head(con, d)]
            if titled:
                out.append("Sections whose title matches the question (read them or their note):\n" + "\n".join(
                    f"- {label(t)}" + (f"\n  {summary_of(t['note'])}" if t["note"] else "") for t in titled[:3]))
            out.append(f"Passages for “{question}”, in the order of the text:")
            out += [f"[§{r['section']} {r['title']}" + (f", p. {r['page']}" if r["page"] else "") + f"]\n{r['text']}" for r in rows]
            out.append("Answer from these passages citing section and page; if they are not enough, read the section.")
            return "\n\n".join(out)
        return self._run(work)

    @tool(readonly=True, takes=["document"])
    def read_document(self, document: Document = "", section: Annotated[int, "Section number (see the plan)"] = 1,
                      page_start: Annotated[int, "Or a first page (0: by section)"] = 0,
                      page_end: Annotated[int, "Last page"] = 0,
                      offset: Annotated[int, "To continue a long section: the character given at the end of the previous part"] = 0,
                      files: Files = None, airanis_user: User = "", airanis_conversation: Conversation = "") -> str:
        """Full text of a section (chapter) or of pages of a long document, by parts of 12 000 characters."""
        def work(con):
            d = self._doc(con, airanis_user, airanis_conversation, files, document)
            if page_start:
                if not d["pages"]:
                    return "This document has no pages: read it by section."
                marks = json.loads(d["page_map"] or "[]")
                start = next((pos for pos, p in marks if p >= page_start), None)
                if start is None:
                    return f"Page {page_start} is beyond the document ({d['pages']} pages)."
                last = page_end or page_start
                end = next((pos for pos, p in marks if p > last), None) or 10 ** 12
                title, again = f"pages {page_start}–{last}", f"page_start={page_start}, page_end={last}"
            else:
                s = con.execute("SELECT * FROM sections WHERE doc_id=? AND num=?", (d["id"], section)).fetchone()
                if s is None:
                    return f"No section {section}: see the plan."
                start, end, title, again = s["start"], s["end_"], label(s), f"section={section}"
            text = con.execute("SELECT content FROM texts WHERE doc_id=?", (d["id"],)).fetchone()[0]
            end = min(end, len(text))
            piece = text[start + offset:min(end, start + offset + READ_MAX)]
            left = end - (start + offset + len(piece))
            more = (f"\n\n[{left} more characters: read_document({again}, offset={offset + len(piece)})]" if left > 0
                    else "\n\n[End of the part asked]")
            return f"“{d['name']}” — {title}\n\n{piece.strip()}{more}"
        return self._run(work)

    @tool(readonly=True, takes=["document"])
    def notes_document(self, document: Document = "", sections: Annotated[str, "Sections: 3, 3-7, 1,4,9; empty: all"] = "",
                       files: Files = None, airanis_user: User = "", airanis_conversation: Conversation = "") -> str:
        """Reading notes of sections of a long document (summary, people, places and times, to remember)."""
        def work(con):
            d = self._doc(con, airanis_user, airanis_conversation, files, document)
            secs = con.execute("SELECT * FROM sections WHERE doc_id=? ORDER BY num", (d["id"],)).fetchall()
            chosen = [s for s in secs if s["num"] in set(span(sections, len(secs)))]
            ready = [s for s in chosen if s["note"]]
            if not ready:
                return f"{self._head(con, d)}\nNo note ready for these sections yet: search or read the document."
            text = "\n\n".join(f"### {label(s)}\n{s['note']}" for s in ready)
            tail = ""
            if len(text) > 14_000:
                text = "\n".join(f"{label(s)}: {summary_of(s['note'])}" for s in ready)[:14_000]
                tail = "\n\n(Summaries only: ask for fewer sections for people and details.)"
            if len(ready) < len(chosen):
                tail += f"\n\n({len(chosen) - len(ready)} note(s) still being prepared.)"
            return f"{self._head(con, d)}\n\n{text}{tail}"
        return self._run(work)

    @tool(readonly=True, takes=["document"])
    def analyse_document(self, instruction: Annotated[str, "What to do over the document (list the characters, find inconsistencies…)"],
                         document: Document = "", sections: Annotated[str, "Sections: 3, 3-7; empty: all"] = "",
                         full_text: Annotated[bool, "Work on the full text (only for a few short sections)"] = False,
                         files: Files = None, airanis_user: User = "", airanis_conversation: Conversation = "") -> str:
        """An instruction applied to a whole long document (or to sections), from its reading notes or full text."""
        def work(con):
            d = self._doc(con, airanis_user, airanis_conversation, files, document)
            secs = con.execute("SELECT * FROM sections WHERE doc_id=? ORDER BY num", (d["id"],)).fetchall()
            chosen = [s for s in secs if s["num"] in set(span(sections, len(secs)))]
            if not chosen:
                return "No such section: see the plan."
            size = sum(s["end_"] - s["start"] for s in chosen)
            text = None
            if (full_text or len(chosen) <= 3) and size <= NOTE_INPUT:
                text = con.execute("SELECT content FROM texts WHERE doc_id=?", (d["id"],)).fetchone()[0]
                material, basis = "\n\n".join(f"### {label(s)}\n{text[s['start']:s['end_']]}" for s in chosen), "full text"
            else:
                missing = [s for s in chosen if not s["note"]]
                if missing and len(missing) <= 2:
                    text = text or con.execute("SELECT content FROM texts WHERE doc_id=?", (d["id"],)).fetchone()[0]
                    for s in missing:
                        note = note_for(d["name"], s, text[s["start"]:s["end_"]])
                        with con:
                            con.execute("UPDATE sections SET note=? WHERE doc_id=? AND num=?", (note, d["id"], s["num"]))
                    chosen = [con.execute("SELECT * FROM sections WHERE doc_id=? AND num=?", (d["id"], s["num"])).fetchone() for s in chosen]
                ready = [s for s in chosen if s["note"]]
                if not ready:
                    return f"{self._head(con, d)}\nThe reading notes are not ready yet: search the document, or analyse 1 to 3 sections."
                batches, cur = [], ""
                for block in (f"### {label(s)}\n{s['note']}" for s in ready):
                    if cur and len(cur) + len(block) > 50_000:
                        batches.append(cur)
                        cur = ""
                    cur += block + "\n\n"
                batches.append(cur)
                material = batches[0] if len(batches) == 1 else "\n\n".join(
                    f"## Notes, part {k}\n" + ask_model(P["analyse"], f"Document: {d['name']}\nInstruction: {instruction}\n{P['partial']}\n\n{b}", 1800)
                    for k, b in enumerate(batches, 1))
                basis = "reading notes" + (f", {len(chosen) - len(ready)} section(s) without a note yet" if len(ready) < len(chosen) else "")
            answer = ask_model(P["analyse"], f"Document: {d['name']}\nInstruction: {instruction}\n{P['answer']}\n\n{material}", 1800)
            scope = "the whole document" if len(chosen) == len(secs) else "sections " + ", ".join(str(s["num"]) for s in chosen[:20])
            return f"Analysis of “{d['name']}” ({scope}, from the {basis}):\n\n{answer}"
        return self._run(work)


if __name__ == "__main__":
    Reading().run()
