import asyncio
import base64
import io
import json
from datetime import date, datetime, timedelta, timezone

import pytest
from PIL import Image

from airanis_servers import chart, code, common, music, encyclopedia, geo, images, map as map_, news, office, reading, shopping, weather, web

FILE = "[AIRANIS_FILE]"


def made(answer: str) -> tuple[dict, bytes]:
    doc, _ = json.JSONDecoder().raw_decode(answer[answer.index(FILE) + len(FILE):])
    return doc, base64.b64decode(doc["data"])


def photo(w=400, h=300, exif=True) -> str:
    img = Image.new("RGB", (w, h), (200, 50, 50))
    out = io.BytesIO()
    if exif:
        e = Image.Exif()
        e[0x010F] = "Camera Maker"
        e[0x8825] = {2: (48.0, 51.0, 0.0)}
        img.save(out, "JPEG", exif=e)
    else:
        img.save(out, "JPEG")
    return base64.b64encode(out.getvalue()).decode()


@pytest.mark.parametrize("cls", [geo.Geo, weather.Weather, web.Web, encyclopedia.Encyclopedia, map_.Map, images.Images, chart.Chart, office.Office, news.News, reading.Reading, shopping.Shopping, music.Music, code.Code])
def test_servers_start_and_list_their_tools(cls):
    service = cls()
    tools = asyncio.run(service.mcp.list_tools())
    assert tools and all(t.description for t in tools)
    for t in tools:
        if cls is images.Images and t.name not in ("job_status",):
            assert {"images_base64", "files"} & set(t.inputSchema["properties"])      # a video sheet takes files


def test_geo():
    assert geo.haversine(48.8566, 2.3522, 45.764, 4.8357) == pytest.approx(392, abs=2)       # Paris - Lyon
    assert geo.bearing(0, 0, 0, 10) == pytest.approx(90)
    lat, lon = geo.destination(0, 0, 90, 111.195)
    assert (lat, lon) == (pytest.approx(0, abs=1e-6), pytest.approx(1, abs=1e-3))
    assert geo.alignment_r2([(0, 0), (1, 1), (2, 2)]) == pytest.approx(1)
    assert geo.intersection((0, 0), (2, 2), (0, 2), (2, 0)) == (pytest.approx(1), pytest.approx(1))
    az, el = geo.sun(48.85, 2.35, datetime(2026, 6, 21, 11, 50, tzinfo=timezone.utc))
    assert 170 < az < 190 and 60 < el < 66                                                   # summer noon in Paris


def test_weather_words():
    assert weather.spelled(date(2026, 12, 11)) in ("Friday 11 December 2026", "vendredi 11 décembre 2026")
    towns = [{"name": "Paris", "country": "United States", "population": 25000},
             {"name": "Paris", "country": "France", "country_code": "FR", "population": 2100000}]
    assert weather.place_of(towns, "")["country"] == "France"
    assert weather.place_of(towns, "united states")["population"] == 25000


def test_internal_addresses_are_refused():
    for url in ("http://127.0.0.1/", "http://localhost:8760/", "http://10.0.0.1/", "http://192.168.1.1/",
                "http://169.254.169.254/latest", "file:///etc/passwd", "http://[::1]/", "https://example.com:22/"):
        with pytest.raises(ValueError):
            common.public_url(url)


def test_page_text():
    text = web.page_text("<html><head><title>x</title><script>bad()</script></head><body><nav>menu</nav>"
                         "<h1>Title</h1><p>First   paragraph.</p><footer>foot</footer></body></html>")
    assert text == "Title\n\nFirst paragraph." or text.split() == ["Title", "First", "paragraph."]
    assert "bad" not in text and "menu" not in text


def test_wikimedia_original_is_shrunk():
    url = web.image_url({"img_src": "https://upload.wikimedia.org/wikipedia/commons/a/ab/Big.jpg"})
    assert url == "https://upload.wikimedia.org/wikipedia/commons/thumb/a/ab/Big.jpg/960px-Big.jpg"


def test_encyclopedia_summary():
    assert encyclopedia.short("One. Two! Three? Four.", 2) == "One. Two!"


def test_map_points(monkeypatch, tmp_path):
    monkeypatch.setattr(map_, "tile", lambda http, z, x, y: Image.new("RGB", (256, 256), (240, 240, 240)))
    answer = map_.Map().show_map(points=[{"lat": 48.85, "lon": 2.35, "label": "Paris", "group": "towns"},
                                         {"lat": 45.76, "lon": 4.84, "label": "Lyon"}, {"lat": 999, "lon": 0}],
                                 lines=[{"points": [[48.85, 2.35], [45.76, 4.84]], "color": "blue"}], title="Trip")
    doc, png = made(answer)
    assert doc["type"] == "image/jpeg" and doc["title"] == "Trip"
    assert Image.open(io.BytesIO(png)).size == (1200, 800)
    assert "1. Paris (towns)" in answer and "2. Lyon" in answer and "3." not in answer
    assert map_.Map().show_map(points=[{"lat": "x"}]).startswith("No map")


def test_chart():
    data = [{"month": "Jan", "km": 120}, {"month": "Feb", "km": 95}]
    spec = chart.spec("Running", "bar", data, "month", "km")
    assert spec["encoding"]["x"]["sort"] is None and spec["mark"]["type"] == "bar"
    with pytest.raises(ValueError):
        chart.spec("x", "bar", data, "month", "missing")
    doc, png = made(chart.Chart().create_chart("Running", "line", data, "month", "km"))
    assert doc["name"] == "chart.png" and png[:4] == b"\x89PNG"
    assert chart.Chart().create_chart("x", "heatmap", data, "month", "km").startswith("No chart")


def test_images_crop_and_metadata():
    tools = images.Images()
    doc, data = made(tools.crop(zone=[0, 0, 50, 50], images_base64=[photo()]))
    out = Image.open(io.BytesIO(data))
    assert out.size == (200, 150)
    assert not out.getexif()                                   # no camera, no GPS position in what comes out
    _, data = made(tools.crop(ratio="1:1", images_base64=[photo()]))
    assert Image.open(io.BytesIO(data)).size == (300, 300)
    assert "GPS position: present" in tools.info(images_base64=[photo()])
    assert tools.crop(zone=[0, 0, 50, 50]).startswith("Not done")         # no picture
    assert tools.resize(images_base64=[photo()]).startswith("Not done")   # nothing asked


def test_images_other_edits():
    tools = images.Images()
    for answer in (tools.resize(max_side=100, images_base64=[photo()]),
                   tools.rotate(angle=90, images_base64=[photo()]),
                   tools.adjust(brightness=20, style="sepia", images_base64=[photo()]),
                   tools.blur(zones=[[10, 10, 40, 40]], style="pixelate", images_base64=[photo()]),
                   tools.add_text(top="hello", bottom="world", images_base64=[photo()]),
                   tools.annotate(items=[{"type": "arrow", "start": [10, 10], "end": [50, 50], "text": "here"}],
                                  images_base64=[photo()]),
                   tools.combine(captions=["a", "b"], images_base64=[photo(), photo(200, 300, False)]),
                   tools.convert(format="webp", max_kb=5, images_base64=[photo()]),
                   tools.remove_metadata(images_base64=[photo()])):
        assert FILE in answer, answer
    _, data = made(tools.rotate(angle=90, images_base64=[photo()]))
    assert Image.open(io.BytesIO(data)).size == (300, 400)


def test_tools_are_called_through_mcp():
    out = asyncio.run(geo.Geo().mcp.call_tool("distance", {"lat1": 0, "lon1": 0, "lat2": 0, "lon2": 1}))
    content = out[0] if isinstance(out, tuple) else out
    assert "111.195 km" in content[0].text
    out = asyncio.run(images.Images().mcp.call_tool("info", {"images_base64": [photo()]}))
    content = out[0] if isinstance(out, tuple) else out
    assert "400×300" in content[0].text




RSS = b"""<?xml version="1.0"?><rss version="2.0"><channel><title>Daily</title>
<item><title>Floods in Valencia</title><link>https://example.org/a?utm_source=x</link>
<description>&lt;p&gt;Heavy rain&lt;/p&gt;</description><pubDate>Mon, 07 Dec 2026 10:00:00 GMT</pubDate></item>
<item><title>Other</title><link>https://example.org/b</link></item></channel></rss>"""


def test_news_feed_and_period():
    items = news.parse_feed(RSS, "https://example.org/rss")
    assert items[0]["source"] == "Daily" and items[0]["summary"] == "Heavy rain" and items[0]["date"].day == 7
    assert news.canonical_url("https://www.x.org/a/?utm_source=1&id=2") == "https://x.org/a?id=2"
    start, end, _ = news.parse_period("hier")
    assert end - start == timedelta(days=1)
    start, end, _ = news.parse_period("24h")
    assert end is None
    with pytest.raises(ValueError):
        news.parse_period("whenever")
    merged = news.merge({"web": [{"title": "Floods in Valencia", "url": "https://example.org/a", "source": "a",
                                  "summary": "", "date": None}], "feeds": items}, "relevance")
    assert len(merged) == 2 and merged[0]["seen_in"] == ["a", "Daily"]


def test_news_without_sources(monkeypatch):
    monkeypatch.setattr(news, "SEARXNG_URL", "")
    monkeypatch.delenv("NEWS_FEEDS", raising=False)
    assert news.News().search_news("x")["advice"].startswith("No news source")
    assert "error" in news.News().read_article("http://127.0.0.1/")


def office_file(kind: str) -> dict:
    out = io.BytesIO()
    if kind == "docx":
        from docx import Document
        d = Document(); d.add_paragraph("Hello Bob"); d.save(out)
    elif kind == "xlsx":
        from openpyxl import Workbook
        wb = Workbook(); wb.active.title = "Data"; wb.active.append(["a", 1]); wb.save(out)
    else:
        from pptx import Presentation
        p = Presentation(); s = p.slides.add_slide(p.slide_layouts[1]); s.shapes.title.text = "Intro"; p.save(out)
    return {"name": f"report.{kind}", "type": office.KINDS[kind], "data": base64.b64encode(out.getvalue()).decode()}


def test_office_read_edit_write():
    o = office.Office()
    files = [office_file("docx"), office_file("xlsx"), office_file("pptx")]
    assert "Hello Bob" in o.read_docx(files=files)
    assert "sheets Data" in o.read_xlsx(files=files)
    assert "a | 1" in o.read_xlsx(sheet_name="Data", files=files)
    assert "Intro" in o.read_pptx(files=files)
    doc, data = made(o.edit_docx(find="Bob", replace="Alice", append="End.", files=files))
    assert doc["name"] == "report-v2.docx"
    again = o.read_docx(files=[{"name": doc["name"], "type": doc["type"], "data": doc["data"]}])
    assert "Hello Alice" in again and "End." in again
    doc, _ = made(o.edit_xlsx("Data", cell="B1", value=5, append_row=["b", 2], files=files))
    assert "b | 2" in o.read_xlsx(sheet_name="Data", files=[{**doc}]) and "a | 5" in o.read_xlsx(sheet_name="Data", files=[doc])
    doc, _ = made(o.edit_pptx(add_slide_title="Next", add_slide_bullets=["x", "y"], files=files))
    assert "Next" in o.read_pptx(files=[doc])
    assert office.edited_name("report-v2.docx") == "report-v3.docx"
    for answer in (o.write_docx("My notes", ["one", "two"]), o.write_xlsx("Budget", [["a", 1]]),
                   o.write_pptx("Talk", [{"title": "A", "bullets": ["b"]}])):
        assert FILE in answer
    assert o.read_docx(files=[]).startswith("Not done")
    assert o.read_docx(document="nope.docx", files=files).startswith("Not done")


def test_relative_results_are_dropped(monkeypatch):
    class R:
        status_code = 200
        def json(self):
            return {"results": [{"url": "http:///go/v1/x", "title": "bad"}, {"url": "/go/v1/y", "title": "bad"},
                                {"url": "https://example.org/a", "title": "good", "content": "c"}]}
    class C:
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def get(self, *a, **k): return R()
    monkeypatch.setattr(web, "SEARXNG_URL", "http://s")
    monkeypatch.setattr(web, "client", lambda *a, **k: C())
    out = web.Web().search_web("x")
    assert "example.org/a" in out and "bad" not in out


def novel() -> str:
    chapters = []
    for i, (title, body) in enumerate([("Le départ", "Marc quitte Lyon un matin de juin avec sa sœur Julie."),
                                       ("La forêt", "Dans la forêt, Marc trouve une clé dorée sous un chêne."),
                                       ("Le retour", "Julie ouvre le coffre avec la clé dorée et découvre la lettre.")], 1):
        chapters.append(f"Chapitre {['I', 'II', 'III'][i - 1]}. {title}\n\n" + (body + " ") * 1 + ("Il faisait beau. " * 120))
    return "\n\n".join(chapters)


def test_reading_split_and_tools(monkeypatch):
    from airanis_servers import reading
    files = [{"name": "roman.pdf.txt", "type": "text/plain", "data": base64.b64encode(novel().encode()).decode()}]
    r = reading.Reading.__new__(reading.Reading)          # no background threads in tests
    plan = r.plan_document(files=files, airanis_user="u1", airanis_conversation="c1")
    assert "“roman.pdf”" in plan and "§1 Chapitre I. Le départ" in plan and "§3 Chapitre III. Le retour" in plan
    found = r.search_document("Où Marc trouve-t-il la clé dorée ?", airanis_user="u1", airanis_conversation="c1")
    assert "chêne" in found
    text = r.read_document(section=2, airanis_user="u1", airanis_conversation="c1")
    assert "forêt" in text and "End of the part" in text
    assert "Not done" in r.plan_document(airanis_user="u2")                 # someone else: nothing
    monkeypatch.setattr(reading, "ask_model", lambda system, user, n=1500: "**Summary**: something happens.")
    out = r.analyse_document("Who finds the key?", airanis_user="u1", airanis_conversation="c1")
    assert "something happens" in out
    con = reading.connect()
    monkeypatch.setattr(reading, "LLM_URL", "http://x")
    monkeypatch.setattr(reading, "LLM_MODEL", "m")
    while reading.step_notes(con):
        pass
    notes = r.notes_document(sections="1-2", airanis_user="u1", airanis_conversation="c1")
    assert notes.count("something happens") == 2
    again = r.plan_document(files=files, airanis_user="u1", airanis_conversation="c2")   # same text: not indexed twice
    assert con.execute("SELECT count(*) FROM docs WHERE owner='u1'").fetchone()[0] == 1 and "roman.pdf" in again


class FakeData:
    """airanis_mcp.Data without a harness: documents and memories in dicts."""
    docs, mem = {}, []

    def __init__(self, grant):
        self.available, self.groups = bool(grant), ["family"] if grant == "fam" else []

    def get(self, kind, doc_id, group=""):
        return self.docs.get((kind, doc_id, group))

    def list(self, kind, group=""):
        return [d for (k, _, g), d in self.docs.items() if k == kind and g == group]

    def save(self, kind, doc_id, doc, group=""):
        self.docs[(kind, doc_id, group)] = {**doc, "id": doc_id}

    def remember(self, text, group=""):
        self.mem.append((group, text))

    def recall(self, query, n=5, group=""):
        return [t for g, t in self.mem if g == group][:n]


def test_shopping(monkeypatch):
    monkeypatch.setattr(shopping, "Data", FakeData)
    monkeypatch.setattr(shopping, "GROUP", "family")
    monkeypatch.setattr(shopping.Shopping, "_lookup", staticmethod(lambda code: "Pâte à tartiner 400 g"))
    FakeData.docs, FakeData.mem = {}, []
    s = shopping.Shopping()
    assert "lait, Pâtes" in s.add_items(["lait", "Pâtes", "lait "], airanis_data="fam")
    lst = FakeData.docs[("list", shopping.list_id(s._default_name()), "family")]
    assert [i["text"] for i in lst["items"]][:2] == ["lait", "Pâtes"]                  # shared by the family, no double
    s.remove_items(["pates"], airanis_data="fam")
    assert "Pâtes" not in s.show_list(airanis_data="fam") and FakeData.mem and "Pâtes" in FakeData.mem[0][1]
    assert "Pâtes" in s.usual_items(airanis_data="fam")
    s.add_items(["pain"], airanis_data="solo")                                         # not in the group: own list
    assert ("list", shopping.list_id(s._default_name()), "") in FakeData.docs
    assert "Pâte à tartiner" in s.add_barcode("3017620422003", airanis_data="fam")
    assert FakeData.docs[("product", "3017620422003", "family")]["name"].startswith("Pâte")
    assert json.loads(s.scan_product())["airanis_ask"]["kind"] == "barcode"
    with pytest.raises(PermissionError):
        s.show_list(airanis_data="")


def test_music():
    from airanis_servers import music
    assert music.open_pitches(music.tuning_of("standard")) == [40, 45, 50, 55, 59, 64]
    assert music.open_pitches(music.tuning_of("drop-d"))[0] == 38
    assert music.open_pitches(music.tuning_of("7-string"))[0] == 35
    tuning, notes, bars = music.parse_ascii("e|-----0-|---3--|\nB|---1---|------|\nG|-0-----|-12---|\n"
                                            "D|-------|------|\nA|-------|------|\nE|-------|------|")
    assert tuning == ["E", "A", "D", "G", "B", "E"]
    assert notes[:3] == [{"t": 0, "s": 3, "f": 0}, {"t": 1, "s": 4, "f": 1}, {"t": 2, "s": 5, "f": 0}]
    assert {"t": 3, "s": 3, "f": 12} in notes and bars == [3]
    up, lost = music.transpose([{"t": 0, "s": 0, "f": 0}], tuning, -2)          # E2 down a tone: not on the E string
    assert lost == 1 and up == []
    moved, lost = music.transpose([{"t": 0, "s": 0, "f": 0}], tuning, 0, music.tuning_of("drop-d"))
    assert moved == [{"t": 0, "s": 0, "f": 2}] and not lost
    assert music.chord_shape("C") == [None, 3, 2, 0, 1, 0]
    assert music.chord_shape("F") == [1, 3, 3, 2, 1, 1]
    assert music.chord_shape("Bm") == [None, 2, 4, 4, 3, 2]
    assert music.chord_shape("Am7") == [None, 0, 2, 0, 1, 0]
    m = music.Music()
    out = m.metronome(bpm=500, beats=3)
    doc, _ = json.JSONDecoder().raw_decode(out[out.index("[AIRANIS_WIDGET]") + 16:])
    assert doc["type"] == "metronome" and doc["data"]["bpm"] == 300 and doc["data"]["beats"] == 3
    out = m.chord_shapes(chords="C G Am Xyz")
    doc, _ = json.JSONDecoder().raw_decode(out[out.index("[AIRANIS_WIDGET]") + 16:])
    assert [c["name"] for c in doc["data"]["chords"]] == ["C", "G", "Am"] and "Xyz" in doc["text"]
    assert m.show_tablature(tab="nothing here").startswith("No tablature")
