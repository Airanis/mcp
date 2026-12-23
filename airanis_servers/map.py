"""Maps: points (and tracks) drawn on OpenStreetMap, given to the person as a JPEG picture (their Creations).
`python -m airanis_servers.map` (MAP_MCP_PORT, default 8415).

MAP_TILES: tile address (default the OpenStreetMap servers: light use only, see their tile usage policy; a cache
keeps the tiles already fetched, MAP_TILE_CACHE, default ./tile-cache). MAP_FONT, MAP_FONT_BOLD: TrueType fonts
(default DejaVu Sans).
"""
from __future__ import annotations

import io
import math
import os
from pathlib import Path
from typing import Annotated

from PIL import Image, ImageDraw, ImageFont

from airanis_mcp import McpService, tool

from .common import client, say

TILES = os.environ.get("MAP_TILES", "https://tile.openstreetmap.org/{z}/{x}/{y}.png")
TILE_CACHE = Path(os.environ.get("MAP_TILE_CACHE", "tile-cache"))
FONT = os.environ.get("MAP_FONT", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf")
FONT_BOLD = os.environ.get("MAP_FONT_BOLD", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")
MAX_POINTS, MAX_LINES, MAX_LINE_POINTS = 300, 200, 5000
COLORS = {"red": (200, 40, 40), "rouge": (200, 40, 40), "blue": (30, 100, 200), "bleu": (30, 100, 200),
          "green": (30, 140, 60), "vert": (30, 140, 60), "orange": (230, 120, 20), "purple": (130, 60, 170),
          "violet": (130, 60, 170), "black": (30, 30, 30), "noir": (30, 30, 30), "gray": (110, 110, 110),
          "gris": (110, 110, 110), "yellow": (220, 180, 0), "jaune": (220, 180, 0), "pink": (220, 70, 140),
          "rose": (220, 70, 140), "cyan": (0, 150, 170), "brown": (130, 80, 40), "marron": (130, 80, 40)}
PALETTE = [(200, 40, 40), (30, 100, 200), (30, 140, 60), (230, 120, 20), (130, 60, 170), (0, 150, 170),
           (220, 70, 140), (130, 80, 40)]


def color(value, fallback):
    v = str(value or "").strip().lower()
    if v in COLORS:
        return COLORS[v]
    if len(v) == 7 and v.startswith("#"):
        try:
            return tuple(int(v[i:i + 2], 16) for i in (1, 3, 5))
        except ValueError:
            pass
    return fallback


def font(path: str, size: int):
    try:
        return ImageFont.truetype(path, size)
    except OSError:
        return ImageFont.load_default(size)


def pixel(lat, lon, z) -> tuple[float, float]:
    n = 256 * 2 ** z
    r = math.radians(max(min(lat, 85.0), -85.0))
    return (lon + 180) / 360 * n, (1 - math.log(math.tan(r) + 1 / math.cos(r)) / math.pi) / 2 * n


def clean(points, lines):
    """[(n, lat, lon, label, rgb, group)], [([(lat, lon)], rgb)], {group: rgb}; ValueError when nothing is valid."""
    groups, pts, tracks = {}, [], []
    for p in (points or [])[:MAX_POINTS]:
        try:
            lat = float(p.get("lat", p.get("latitude")))
            lon = float(p.get("lon", p.get("lng", p.get("longitude"))))
        except (TypeError, ValueError, AttributeError):
            continue
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            continue
        group = str(p.get("group") or "")[:60]
        if group and group not in groups:
            groups[group] = PALETTE[len(groups) % len(PALETTE)]
        pts.append((len(pts) + 1, lat, lon, str(p.get("label") or "")[:120], color(p.get("color"), groups.get(group, PALETTE[0])), group))
    for i, ln in enumerate((lines or [])[:MAX_LINES]):
        coords = ln.get("points") if isinstance(ln, dict) else ln
        track = []
        for c in (coords or [])[:MAX_LINE_POINTS]:
            try:
                track.append((float(c[0]), float(c[1])) if isinstance(c, (list, tuple)) else (float(c["lat"]), float(c.get("lon", c.get("lng")))))
            except (TypeError, ValueError, KeyError, IndexError):
                continue
        if len(track) >= 2:
            tracks.append((track, color(ln.get("color") if isinstance(ln, dict) else None, PALETTE[(i + 1) % len(PALETTE)])))
    if not pts and not tracks:
        raise ValueError("no valid point (lat, lon)")
    return pts, tracks, groups


def zoom_for(lats, lons, width, height, max_zoom) -> int:
    z = max_zoom
    while z > 2:
        x0, y0 = pixel(max(lats), min(lons), z)
        x1, y1 = pixel(min(lats), max(lons), z)
        if x1 - x0 <= width - 120 and y1 - y0 <= height - 120:
            break
        z -= 1
    return z


def tile(http, z, x, y) -> Image.Image:
    path = TILE_CACHE / str(z) / str(x) / f"{y}.png"
    if not path.exists():
        r = http.get(TILES.format(z=z, x=x, y=y))
        r.raise_for_status()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(r.content)
    return Image.open(path).convert("RGB")


def render(points, lines, title="", numbered=True, labels=True, max_zoom=15, width=1200, height=800):
    pts, tracks, groups = clean(points, lines)
    W, H = max(480, min(int(width), 1600)), max(360, min(int(height), 1200))
    lats = [p[1] for p in pts] + [c[0] for t, _ in tracks for c in t]
    lons = [p[2] for p in pts] + [c[1] for t, _ in tracks for c in t]
    z = zoom_for(lats, lons, W, H, max(3, min(int(max_zoom), 17)))
    cx, cy = pixel((max(lats) + min(lats)) / 2, (max(lons) + min(lons)) / 2, z)
    left, top = cx - W / 2, cy - H / 2
    canvas = Image.new("RGB", (W, H), (230, 230, 230))
    with client(20) as http:
        for tx in range(int(left // 256), int((left + W) // 256) + 1):
            for ty in range(int(top // 256), int((top + H) // 256) + 1):
                if 0 <= ty < 2 ** z:
                    canvas.paste(tile(http, z, tx % 2 ** z, ty), (int(tx * 256 - left), int(ty * 256 - top)))
    d = ImageDraw.Draw(canvas)
    for track, rgb in tracks:
        d.line([(pixel(a, b, z)[0] - left, pixel(a, b, z)[1] - top) for a, b in track], fill=rgb, width=4, joint="curve")
    bold, small = font(FONT_BOLD, 16), font(FONT, 14)
    r = 15 if numbered else 9
    for n, lat, lon, label, rgb, _ in sorted(pts, key=lambda p: -p[0]):
        x, y = pixel(lat, lon, z)
        x, y = x - left, y - top
        d.ellipse((x - r, y - r, x + r, y + r), fill=rgb, outline="white", width=3)
        if numbered:
            d.text((x, y), str(n), fill="white", font=bold if n < 100 else small, anchor="mm")
        elif label and labels and len(pts) <= 30:
            d.text((x + r + 4, y), label[:40], fill=(20, 20, 20), font=bold, anchor="lm", stroke_width=3, stroke_fill="white")
    if title:
        big = font(FONT_BOLD, 22)
        d.rectangle((0, 0, d.textlength(title[:100], font=big) + 24, 38), fill=(255, 255, 255))
        d.text((12, 19), title[:100], fill=(20, 20, 20), font=big, anchor="lm")
    if groups:
        y = H - 30 - 24 * len(groups)
        d.rectangle((8, y - 6, 8 + max(d.textlength(g, font=small) for g in groups) + 40, y + 24 * len(groups)), fill=(255, 255, 255))
        for g, rgb in groups.items():
            d.ellipse((16, y + 4, 30, y + 18), fill=rgb)
            d.text((38, y + 11), g, fill=(20, 20, 20), font=small, anchor="lm")
            y += 24
    d.rectangle((W - 260, H - 22, W, H), fill=(255, 255, 255))
    d.text((W - 6, H - 11), "© OpenStreetMap contributors", fill=(60, 60, 60), font=font(FONT, 13), anchor="rm")
    out = io.BytesIO()
    canvas.save(out, "JPEG", quality=88, optimize=True)   # a PNG of map tiles weighs ~1.6 MB, too much for a phone
    return out.getvalue(), pts


class Map(McpService):
    name = "map"
    instructions = "Maps of real places. Never invent coordinates: find them first (an address search…)."
    port = 8415

    @tool(readonly=True)
    def show_map(self,
                 points: Annotated[list[dict], "Points: {lat, lon, label?, group? (one colour and legend per group), color?}"] = None,
                 lines: Annotated[list[dict], "Tracks: {points: [[lat, lon], …], color?}"] = None,
                 title: Annotated[str, "Short title drawn on the map"] = "",
                 numbered: Annotated[bool, "Numbered markers (else labels beside them)"] = True,
                 max_zoom: Annotated[int, "Closest zoom, 3 to 17"] = 15) -> str:
        """Draws an OpenStreetMap map with points and tracks, given to the person as a picture, with the numbered list."""
        try:
            png, pts = render(points or [], lines or [], title, numbered, True, max_zoom)
        except Exception as exc:
            return f"No map: {exc}"
        listed = "\n".join(f"{n}. {label or f'{lat:.5f}, {lon:.5f}'}" + (f" ({g})" if g else "") for n, lat, lon, label, _, g in pts) if numbered else ""
        return self.file(png, "map.jpg", "image/jpeg", title or say("Map", "Carte")) + ("\n" + listed if listed else "")


if __name__ == "__main__":
    Map().run()
