"""Office documents: read, edit and write Word, Excel and PowerPoint files (python-docx, openpyxl, python-pptx).
`python -m airanis_servers.office` (OFFICE_MCP_PORT, default 8418).

The documents are the ones the person attached to the conversation, then the ones tools made during the answer:
the harness passes them in the "files" parameter, which the model never sees; the model names one by its file name.
An edit never changes the original: the new version goes to the person's Creations (and is the one the next edit
works on). Nothing is kept here.
"""
from __future__ import annotations

import base64
import io
import re
from typing import Annotated, Any

from airanis_mcp import McpService, tool

from .common import say

KINDS = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pptx": "application/vnd.openxmlformats-officedocument.presentationml.presentation",
}
MAX_ROWS, MAX_BYTES = 500, 25 * 1024 * 1024
Files = Annotated[list[dict], "Filled by the harness"]
Name = Annotated[str, "File name of the document (empty: the last one of this kind)"]


class Refused(Exception):
    pass


def pick(files: list[dict] | None, ext: str, name: str) -> tuple[str, bytes]:
    """(file name, bytes) of the document wanted among the conversation's files."""
    mine = [f for f in files or [] if str(f.get("name", "")).lower().endswith("." + ext) or f.get("type") == KINDS[ext]]
    if not mine:
        raise Refused(f"no .{ext} document in this conversation: attach it to the message")
    found = mine[-1]
    if name:
        wanted = name.strip().lower()
        found = next((f for f in reversed(mine) if str(f.get("name", "")).lower() == wanted), None) or \
            next((f for f in reversed(mine) if wanted in str(f.get("name", "")).lower()), None)
        if found is None:
            raise Refused(f"{name} is not among the documents: " + ", ".join(str(f.get("name")) for f in mine))
    data = base64.b64decode(str(found["data"]).split(",", 1)[-1])
    if len(data) > MAX_BYTES:
        raise Refused("document too large")
    return str(found.get("name") or f"document.{ext}"), data


def slug(title: str) -> str:
    return re.sub(r"[^\w-]+", "_", title.strip()).strip("_")[:60] or "document"


def edited_name(name: str) -> str:
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    m = re.search(r"-v(\d+)$", stem)
    stem, n = (stem[:m.start()], int(m.group(1)) + 1) if m else (stem, 2)
    return f"{stem}-v{n}.{ext}" if ext else f"{stem}-v{n}"


def replace_in_paragraph(para, find: str, replace: str) -> bool:
    if find not in para.text:
        return False
    for run in para.runs:
        if find in run.text:
            run.text = run.text.replace(find, replace)
            return True
    # The text spans several runs (different formatting): the first run takes it all.
    text = para.text.replace(find, replace)
    for run in para.runs[1:]:
        run.text = ""
    if para.runs:
        para.runs[0].text = text
    return True


def body_placeholder(slide):
    return next((ph for ph in slide.placeholders if ph.placeholder_format.idx == 1), None)


def set_bullets(frame, bullets: list[str]) -> None:
    frame.text = str(bullets[0])
    for b in bullets[1:]:
        frame.add_paragraph().text = str(b)


class Office(McpService):
    name = "office"
    instructions = ("Word, Excel and PowerPoint documents attached to the conversation: read, edit (always a new "
                    "version), or write new ones. Name a document by its file name.")
    port = 8418

    def _give(self, save, name: str, ext: str, what: str) -> str:
        out = io.BytesIO()
        save(out)
        return self.file(out.getvalue(), name, KINDS[ext], name) + f"\n{what}: {name}."

    def _run(self, work, *args) -> str:
        try:
            return work(*args)
        except Refused as exc:
            return f"Not done: {exc}."
        except Exception as exc:
            return f"Not done: the document could not be read or changed ({type(exc).__name__}: {str(exc)[:200]})."

    # Read ------------------------------------------------------------------------------------------------------

    @tool(readonly=True, needs=["document"])
    def read_docx(self, document: Name = "", files: Files = None) -> str:
        """Text of a Word document of the conversation (paragraphs, then tables)."""
        def work():
            from docx import Document
            name, data = pick(files, "docx", document)
            doc = Document(io.BytesIO(data))
            parts = [p.text for p in doc.paragraphs if p.text.strip()]
            for table in doc.tables:
                parts += [" | ".join(c.text for c in row.cells) for row in table.rows]
            return f"{name}:\n" + ("\n".join(parts) or "(empty)")
        return self._run(work)

    @tool(readonly=True, needs=["document"])
    def read_xlsx(self, document: Name = "", sheet_name: Annotated[str, "Exact sheet name (empty: list the sheets)"] = "",
                  files: Files = None) -> str:
        """A sheet of an Excel workbook of the conversation; without sheet_name, the list of its sheets."""
        def work():
            from openpyxl import load_workbook
            name, data = pick(files, "xlsx", document)
            wb = load_workbook(io.BytesIO(data), data_only=True, read_only=True)
            if not sheet_name:
                return f"{name}: sheets " + ", ".join(wb.sheetnames)
            if sheet_name not in wb.sheetnames:
                raise Refused(f"no sheet {sheet_name!r} (sheets: {', '.join(wb.sheetnames)})")
            lines = []
            for i, row in enumerate(wb[sheet_name].iter_rows(values_only=True)):
                if i >= MAX_ROWS:
                    lines.append(f"… cut at {MAX_ROWS} rows")
                    break
                lines.append(" | ".join("" if v is None else str(v) for v in row))
            return f"{name}, {sheet_name}:\n" + ("\n".join(lines) or "(empty)")
        return self._run(work)

    @tool(readonly=True, needs=["document"])
    def read_pptx(self, document: Name = "", files: Files = None) -> str:
        """Text of each slide of a PowerPoint presentation of the conversation."""
        def work():
            from pptx import Presentation
            name, data = pick(files, "pptx", document)
            parts = []
            for i, slide in enumerate(Presentation(io.BytesIO(data)).slides, 1):
                texts = [s.text_frame.text for s in slide.shapes if s.has_text_frame and s.text_frame.text.strip()]
                parts.append(f"--- Slide {i} ---\n" + "\n".join(texts))
            return f"{name}:\n" + ("\n\n".join(parts) or "(empty)")
        return self._run(work)

    # Edit (always a new version) ---------------------------------------------------------------------------------

    @tool(readonly=True, needs=["document"])
    def edit_docx(self, document: Name = "", find: Annotated[str, "Exact text to replace (empty: only append)"] = "",
                  replace: Annotated[str, "Replacement text"] = "",
                  append: Annotated[str, "Paragraph to add at the end"] = "", files: Files = None) -> str:
        """Edits a Word document: replaces a text found as is, and/or adds a paragraph at the end. Gives a new version."""
        def work():
            from docx import Document
            name, data = pick(files, "docx", document)
            doc = Document(io.BytesIO(data))
            changed = False
            if find:
                paras = list(doc.paragraphs) + [p for t in doc.tables for r in t.rows for c in r.cells for p in c.paragraphs]
                for p in paras:
                    changed = replace_in_paragraph(p, find, replace) or changed
            if append:
                doc.add_paragraph(append)
                changed = True
            if not changed:
                raise Refused("nothing to change: the text to find is not in the document, and nothing to append")
            return self._give(doc.save, edited_name(name), "docx", say("New version", "Nouvelle version"))
        return self._run(work)

    @tool(readonly=True, text="", needs=["document"])
    def edit_xlsx(self, sheet_name: Annotated[str, "Exact sheet name"], document: Name = "",
                  cell: Annotated[str, "Cell to change, e.g. B3"] = "",
                  value: Annotated[Any, "New value of the cell (text or number)"] = None,
                  append_row: Annotated[list, "Values of a row to add at the end of the sheet"] = None,
                  files: Files = None) -> str:
        """Edits an Excel workbook: changes a cell and/or adds a row at the end of a sheet. Gives a new version."""
        def work():
            from openpyxl import load_workbook
            name, data = pick(files, "xlsx", document)
            wb = load_workbook(io.BytesIO(data))
            if sheet_name not in wb.sheetnames:
                raise Refused(f"no sheet {sheet_name!r} (sheets: {', '.join(wb.sheetnames)})")
            ws, changed = wb[sheet_name], False
            if cell and value is not None:
                if not re.fullmatch(r"[A-Za-z]{1,3}\d{1,7}", cell.strip()):
                    raise Refused(f"{cell} is not a cell reference (e.g. B3)")
                ws[cell.strip().upper()] = value
                changed = True
            if append_row:
                ws.append(list(append_row))
                changed = True
            if not changed:
                raise Refused("give cell and value, and/or append_row")
            return self._give(wb.save, edited_name(name), "xlsx", say("New version", "Nouvelle version"))
        return self._run(work)

    @tool(readonly=True, needs=["document"])
    def edit_pptx(self, document: Name = "", slide_index: Annotated[int, "Slide to change, from 1 (0: none)"] = 0,
                  new_text: Annotated[str, "New text of that slide's first text box"] = "",
                  add_slide_title: Annotated[str, "Title of a slide to add at the end"] = "",
                  add_slide_bullets: Annotated[list[str], "Bullets of that new slide"] = None,
                  files: Files = None) -> str:
        """Edits a PowerPoint presentation: replaces the text of a slide and/or adds a title + bullets slide. Gives a new version."""
        def work():
            from pptx import Presentation
            name, data = pick(files, "pptx", document)
            prs, changed = Presentation(io.BytesIO(data)), False
            if slide_index and new_text:
                if not 1 <= slide_index <= len(prs.slides):
                    raise Refused(f"no slide {slide_index} ({len(prs.slides)} slides)")
                target = next((s for s in prs.slides[slide_index - 1].shapes if s.has_text_frame), None)
                if target is None:
                    raise Refused(f"slide {slide_index} has no text box")
                target.text_frame.text = new_text
                changed = True
            if add_slide_title:
                slide = prs.slides.add_slide(prs.slide_layouts[1 if len(prs.slide_layouts) > 1 else 0])
                if slide.shapes.title:
                    slide.shapes.title.text = add_slide_title
                body = body_placeholder(slide)
                if add_slide_bullets and body:
                    set_bullets(body.text_frame, add_slide_bullets)
                changed = True
            if not changed:
                raise Refused("give slide_index and new_text, and/or add_slide_title")
            return self._give(prs.save, edited_name(name), "pptx", say("New version", "Nouvelle version"))
        return self._run(work)

    # Write new documents -------------------------------------------------------------------------------------------

    @tool(readonly=True)
    def write_docx(self, title: str, paragraphs: Annotated[list[str], "Paragraphs, in order"]) -> str:
        """Writes a new Word document (a title, then paragraphs)."""
        def work():
            from docx import Document
            doc = Document()
            if title:
                doc.add_heading(title, level=1)
            for text in paragraphs or []:
                doc.add_paragraph(str(text))
            return self._give(doc.save, f"{slug(title)}.docx", "docx", say("New document", "Nouveau document"))
        return self._run(work)

    @tool(readonly=True)
    def write_xlsx(self, title: str, rows: Annotated[list[list], "Rows, each a list of values; the first can be the headers"],
                   sheet_name: str = "Sheet1") -> str:
        """Writes a new Excel workbook from rows of values."""
        def work():
            from openpyxl import Workbook
            wb = Workbook()
            ws = wb.active
            ws.title = (sheet_name or "Sheet1")[:31]
            for row in rows or []:
                ws.append(list(row) if isinstance(row, (list, tuple)) else [row])
            return self._give(wb.save, f"{slug(title)}.xlsx", "xlsx", say("New workbook", "Nouveau classeur"))
        return self._run(work)

    @tool(readonly=True)
    def write_pptx(self, title: str, slides: Annotated[list[dict], "Slides: {title, bullets: [text, …]}"]) -> str:
        """Writes a new PowerPoint presentation: a title slide, then title + bullets slides."""
        def work():
            from pptx import Presentation
            prs = Presentation()
            first = prs.slides.add_slide(prs.slide_layouts[0])
            if first.shapes.title:
                first.shapes.title.text = title
            for entry in slides or []:
                slide = prs.slides.add_slide(prs.slide_layouts[1])
                if slide.shapes.title:
                    slide.shapes.title.text = str(entry.get("title", ""))
                body = body_placeholder(slide)
                if entry.get("bullets") and body:
                    set_bullets(body.text_frame, list(entry["bullets"]))
            return self._give(prs.save, f"{slug(title)}.pptx", "pptx", say("New presentation", "Nouvelle présentation"))
        return self._run(work)


if __name__ == "__main__":
    Office().run()
