"""Simple, exact picture edits (Pillow, no AI): crop, resize, rotate, adjust, blur zones, add text, annotate, put
side by side, convert, read the metadata, remove it; and a mosaic of a video (pictures at their times, ffmpeg). `python -m airanis_servers.images` (IMAGES_MCP_PORT, 8416).

The picture is the one the person sent with the message, or the last one a tool made in the same answer: the
harness passes it in images_base64, a parameter the model never sees. The result goes to the person's Creations
(and becomes the picture of the next edit). Positions and sizes are in PERCENT of the picture (0 to 100): they do
not depend on its resolution, and the model can estimate them from what it sees. Metadata (GPS position, camera) is
always removed from what comes out.
"""
from __future__ import annotations

import base64
import io
import math
import os
import subprocess
import tempfile
from typing import Annotated, Literal

from PIL import ExifTags, Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont, ImageOps

from airanis_mcp import McpService, tool

from .common import say

FONT_BOLD = os.environ.get("IMAGES_FONT_BOLD", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf")
MAX_PIXELS, MAX_SIDE = 40_000_000, 8000
Image.MAX_IMAGE_PIXELS = MAX_PIXELS * 2
COLORS = {"white": "#ffffff", "blanc": "#ffffff", "black": "#000000", "noir": "#000000", "red": "#e02424",
          "rouge": "#e02424", "green": "#16a34a", "vert": "#16a34a", "blue": "#2563eb", "bleu": "#2563eb",
          "yellow": "#facc15", "jaune": "#facc15", "orange": "#f97316", "purple": "#8b5cf6", "violet": "#8b5cf6",
          "pink": "#ec4899", "rose": "#ec4899", "gray": "#6b7280", "gris": "#6b7280", "cyan": "#06b6d4"}
Box = Annotated[list[float], "[left, top, right, bottom] in % of the picture (0-100)"]
Pictures = Annotated[list[str], "Filled by the harness"]


class Refused(Exception):
    pass


def colour(value, default="#ffffff") -> str:
    v = str(value or "").strip().lower()
    return COLORS.get(v, v if v.startswith("#") else default) if v else default


def load(images: list[str] | None, index: int = -1) -> Image.Image:
    if not images:
        raise Refused("no picture: send a photo with the message (or make one first)")
    img = Image.open(io.BytesIO(base64.b64decode(str(images[index]).split(",", 1)[-1])))
    if img.width * img.height > MAX_PIXELS:
        raise Refused("picture too large")
    img.load()
    return img


def upright(img: Image.Image) -> Image.Image:
    """EXIF orientation applied, then the metadata dropped: nothing made here keeps the GPS position or the camera."""
    out = ImageOps.exif_transpose(img)
    for key in ("exif", "xmp", "XML:com.adobe.xmp"):
        out.info.pop(key, None)
    return out


def pct(value, total) -> int:
    return int(round(max(0.0, min(100.0, float(value))) / 100.0 * total))


def box(b, img) -> tuple[int, int, int, int]:
    if not isinstance(b, (list, tuple)) or len(b) != 4:
        raise Refused("zone expected: [left, top, right, bottom] in % of the picture")
    x1, x2 = sorted((pct(b[0], img.width), pct(b[2], img.width)))
    y1, y2 = sorted((pct(b[1], img.height), pct(b[3], img.height)))
    if x2 - x1 < 2 or y2 - y1 < 2:
        raise Refused("zone too small")
    return x1, y1, x2, y2


def encode(img: Image.Image, fmt: str = "", quality: int = 92) -> tuple[bytes, str]:
    fmt = (fmt or ("PNG" if img.mode in ("RGBA", "LA", "P") else "JPEG")).upper().replace("JPG", "JPEG")
    if fmt == "JPEG" and img.mode not in ("RGB", "L"):
        bg = Image.new("RGB", img.size, "white")
        bg.paste(img, mask=img.convert("RGBA").split()[-1])
        img = bg
    out = io.BytesIO()
    img.save(out, format=fmt, **({"quality": quality} if fmt in ("JPEG", "WEBP") else {"optimize": True}))
    return out.getvalue(), fmt


def font(size: int):
    try:
        return ImageFont.truetype(FONT_BOLD, max(8, size))
    except OSError:
        return ImageFont.load_default(max(8, size))


def fit(draw, text, max_width, size):
    """Lines of [text] that fit in max_width, shrinking the font when needed (4 lines at most)."""
    while size > 10:
        f = font(size)
        lines, line = [], ""
        for w in text.split():
            test = f"{line} {w}".strip()
            if draw.textlength(test, font=f) <= max_width or not line:
                line = test
            else:
                lines.append(line); line = w
        if line:
            lines.append(line)
        if len(lines) <= 4 and all(draw.textlength(x, font=f) <= max_width for x in lines):
            return f, lines
        size = int(size * 0.88)
    return font(10), [text]


class Images(McpService):
    name = "images"
    instructions = ("Exact edits of the person's picture (the one sent with the message, or the last one made). "
                    "Positions in % of the picture. One edit per call; chain them.")
    port = 8416

    def _give(self, img: Image.Image, what: str, fmt: str = "", quality: int = 92) -> str:
        data, fmt = encode(img, fmt, quality)
        ext = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp"}[fmt]
        return self.file(data, f"picture.{ext}", f"image/{'jpeg' if ext == 'jpg' else ext}", what) + \
            f"\n{what}: {img.width}×{img.height} px, {fmt}, {len(data) // 1024} KB."

    def _run(self, work, *args) -> str:
        try:
            return work(*args)
        except Refused as exc:
            return f"Not done: {exc}."

    @tool(readonly=True, needs=["image"])
    def crop(self, zone: Box = None, ratio: Annotated[str, "Or a ratio: 1:1, 4:3, 16:9, 9:16, 3:2…"] = "",
             position: Annotated[Literal["center", "top", "bottom", "left", "right"], "With a ratio: which part to keep"] = "center",
             images_base64: Pictures = None) -> str:
        """Crops the picture: a zone in %, or a ratio (1:1, 16:9…) with the part to keep."""
        def work():
            img = upright(load(images_base64))
            if zone:
                return self._give(img.crop(box(zone, img)), say("Cropped picture", "Image recadrée"))
            try:
                rw, rh = (float(x) for x in ratio.replace("/", ":").split(":"))
            except ValueError:
                raise Refused("give a zone [left, top, right, bottom] in %, or a ratio (1:1, 4:3, 16:9, 9:16…)")
            w, h = img.size
            cw, ch = (int(h * rw / rh), h) if w / h > rw / rh else (w, int(w * rh / rw))
            x = {"left": 0, "right": w - cw}.get(position, (w - cw) // 2)
            y = {"top": 0, "bottom": h - ch}.get(position, (h - ch) // 2)
            return self._give(img.crop((x, y, x + cw, y + ch)), say("Cropped picture", "Image recadrée"))
        return self._run(work)

    @tool(readonly=True, needs=["image"])
    def resize(self, width: Annotated[int, "Width in pixels (height follows when alone)"] = 0,
               height: Annotated[int, "Height in pixels (width follows when alone)"] = 0,
               max_side: Annotated[int, "Longest side in pixels"] = 0,
               percent: Annotated[float, "Scale in % (50 = half)"] = 0, images_base64: Pictures = None) -> str:
        """Changes the size: width and/or height, longest side, or a percentage."""
        def work():
            img = upright(load(images_base64))
            w, h = img.size
            if percent:
                f = max(1.0, min(400.0, percent)) / 100
                size = (max(1, int(w * f)), max(1, int(h * f)))
            elif max_side:
                f = max(16, min(MAX_SIDE, max_side)) / max(w, h)
                size = (max(1, int(w * f)), max(1, int(h * f)))
            elif width or height:
                size = (width or max(1, int(w * height / h)), height or max(1, int(h * width / w)))
            else:
                raise Refused("give width/height (px), max_side (px) or percent")
            if max(size) > MAX_SIDE:
                raise Refused(f"at most {MAX_SIDE} px a side")
            return self._give(img.resize(size, Image.Resampling.LANCZOS), say("Resized picture", "Image redimensionnée"))
        return self._run(work)

    @tool(readonly=True, needs=["image"])
    def rotate(self, angle: Annotated[float, "Degrees, clockwise"] = 0,
               mirror: Annotated[Literal["", "horizontal", "vertical"], "Flip"] = "",
               background: Annotated[str, "Colour of the corners after a rotation that is not a right angle"] = "white",
               images_base64: Pictures = None) -> str:
        """Rotates (degrees, clockwise) and/or flips the picture."""
        def work():
            img = upright(load(images_base64))
            if not angle and not mirror:
                raise Refused("give an angle or a mirror (horizontal, vertical)")
            if angle:
                img = img.rotate(-angle, expand=True, resample=Image.Resampling.BICUBIC,
                                 fillcolor=colour(background) if img.mode == "RGB" else None)
            if mirror == "horizontal":
                img = ImageOps.mirror(img)
            elif mirror == "vertical":
                img = ImageOps.flip(img)
            return self._give(img, say("Rotated picture", "Image pivotée"))
        return self._run(work)

    @tool(readonly=True, needs=["image"])
    def adjust(self, brightness: Annotated[float, "-100 to +100, 0 unchanged"] = 0, contrast: float = 0,
               saturation: float = 0, sharpness: float = 0,
               style: Annotated[Literal["", "black_and_white", "sepia", "auto"], "A style (auto: automatic contrast)"] = "",
               images_base64: Pictures = None) -> str:
        """Adjusts brightness, contrast, saturation, sharpness (-100 to +100) and/or a style (black and white, sepia, auto)."""
        def work():
            img = upright(load(images_base64)).convert("RGB")
            for value, enhancer in ((brightness, ImageEnhance.Brightness), (contrast, ImageEnhance.Contrast),
                                    (saturation, ImageEnhance.Color), (sharpness, ImageEnhance.Sharpness)):
                if value:
                    img = enhancer(img).enhance(max(0.0, min(3.0, 1 + value / 100)))
            if style == "black_and_white":
                img = ImageOps.grayscale(img)
            elif style == "sepia":
                img = ImageOps.colorize(ImageOps.grayscale(img), "#2e1f0f", "#f5e6c8")
            elif style == "auto":
                img = ImageOps.autocontrast(img, cutoff=1)
            return self._give(img, say("Adjusted picture", "Image retouchée"))
        return self._run(work)

    @tool(readonly=True, needs=["image"])
    def blur(self, zones: Annotated[list[list[float]], "Zones to hide: [[left, top, right, bottom], …] in %"],
             style: Annotated[Literal["blur", "pixelate", "black"], "How to hide them"] = "blur",
             strength: Annotated[int, "1 to 100"] = 60, images_base64: Pictures = None) -> str:
        """Hides zones of the picture (faces, number plates…): blur, pixelate or black band."""
        def work():
            img = upright(load(images_base64)).convert("RGB")
            if not zones:
                raise Refused("give the zones to hide")
            force = max(1, min(100, strength))
            for z in zones:
                x1, y1, x2, y2 = box(z, img)
                part = img.crop((x1, y1, x2, y2))
                if style == "pixelate":
                    n = max(2, int(max(part.size) * (101 - force) / 400))
                    part = part.resize((max(1, part.width // max(1, part.width // n)), max(1, part.height // max(1, part.height // n))),
                                       Image.Resampling.BILINEAR).resize(part.size, Image.Resampling.NEAREST)
                elif style == "black":
                    part = Image.new("RGB", part.size, "black")
                else:
                    part = part.filter(ImageFilter.GaussianBlur(radius=max(2, max(part.size) * force / 400)))
                img.paste(part, (x1, y1))
            return self._give(img, say("Zones hidden", "Zones masquées"))
        return self._run(work)

    @tool(readonly=True, needs=["image"])
    def add_text(self, top: Annotated[str, "Text at the top (meme style)"] = "",
                 bottom: Annotated[str, "Text at the bottom (meme style)"] = "",
                 text: Annotated[str, "Or one text, placed with position"] = "",
                 position: Annotated[Literal["top", "center", "bottom"], "Where text goes"] = "bottom",
                 color: Annotated[str, "Colour of the letters"] = "white", outline: Annotated[str, "Outline colour"] = "black",
                 size: Annotated[float, "Letter height in % of the picture (3-20)"] = 9,
                 capitals: Annotated[bool, "Capitals for top and bottom"] = True, images_base64: Pictures = None) -> str:
        """Writes text on the picture: top and/or bottom (meme style), or one text at a position."""
        def work():
            img = upright(load(images_base64)).convert("RGB")
            draw = ImageDraw.Draw(img)
            w, h = img.size
            blocks = [b for b in (("top", top), ("bottom", bottom), (position, text)) if b[1]]
            if not blocks:
                raise Refused("give top and/or bottom, or text with a position")
            base = int(h * max(3.0, min(20.0, size)) / 100)
            for pos, words in blocks:
                words = words.upper() if capitals and (top or bottom) else words
                f, lines = fit(draw, words, w * 0.92, base)
                lh = int(f.size * 1.15)
                y = {"top": int(h * 0.03), "center": (h - lh * len(lines)) // 2}.get(pos, h - lh * len(lines) - int(h * 0.04))
                for line in lines:
                    draw.text(((w - draw.textlength(line, font=f)) / 2, y), line, font=f, fill=colour(color),
                              stroke_width=max(2, f.size // 12), stroke_fill=colour(outline, "#000000"))
                    y += lh
            return self._give(img, say("Text added", "Texte ajouté"))
        return self._run(work)

    @tool(readonly=True, needs=["image"])
    def annotate(self, items: Annotated[list[dict], "Marks: {type: box|circle|arrow|line|text, zone (box, circle) or "
                                                    "start/end [x, y] (arrow, line) or position [x, y] (text), in %; color; text}"],
                 images_base64: Pictures = None) -> str:
        """Draws boxes, circles, arrows and labels on the picture."""
        def work():
            img = upright(load(images_base64)).convert("RGB")
            draw = ImageDraw.Draw(img)
            if not items:
                raise Refused("give the marks to draw")
            lw = max(3, min(img.size) // 150)
            for it in items:
                kind, c = str(it.get("type") or "box").lower(), colour(it.get("color"), "#e02424")
                if kind in ("box", "circle"):
                    b = box(it.get("zone"), img)
                    (draw.ellipse if kind == "circle" else draw.rectangle)(b, outline=c, width=lw)
                    anchor = (b[0], max(0, b[1] - lw * 8))
                elif kind in ("arrow", "line"):
                    s, e = it.get("start"), it.get("end")
                    if not (isinstance(s, list) and isinstance(e, list)):
                        raise Refused("arrow: start=[x, y] and end=[x, y] in %")
                    p1, p2 = (pct(s[0], img.width), pct(s[1], img.height)), (pct(e[0], img.width), pct(e[1], img.height))
                    draw.line([p1, p2], fill=c, width=lw)
                    if kind == "arrow":
                        a = math.atan2(p2[1] - p1[1], p2[0] - p1[0])
                        for d in (2.6, -2.6):
                            draw.line([p2, (p2[0] + lw * 6 * math.cos(a + d), p2[1] + lw * 6 * math.sin(a + d))], fill=c, width=lw)
                    anchor = p1
                elif kind == "text":
                    pt = it.get("position") or [5, 5]
                    anchor = (pct(pt[0], img.width), pct(pt[1], img.height))
                else:
                    raise Refused(f"unknown mark {kind}")
                if it.get("text"):
                    draw.text(anchor, str(it["text"]), font=font(max(14, min(img.size) // 28)), fill=c, stroke_width=2, stroke_fill="#ffffff")
            return self._give(img, say("Annotated picture", "Image annotée"))
        return self._run(work)

    @tool(readonly=True, needs=["image"])
    def combine(self, layout: Annotated[Literal["side_by_side", "vertical"], "How to put them together"] = "side_by_side",
                captions: Annotated[list[str], "A caption for each picture"] = None, gap: int = 12,
                background: str = "white", images_base64: Pictures = None) -> str:
        """Puts the pictures sent (2 or 3) side by side or one above the other, with captions."""
        def work():
            imgs = [upright(load(images_base64, i)).convert("RGB") for i in range(len(images_base64 or []))]
            if len(imgs) < 2:
                raise Refused("send at least two pictures (three at most)")
            vertical = layout == "vertical"
            if vertical:
                side = min(i.width for i in imgs)
                imgs = [i.resize((side, int(i.height * side / i.width)), Image.Resampling.LANCZOS) for i in imgs]
                out = Image.new("RGB", (side, sum(i.height for i in imgs) + gap * (len(imgs) - 1)), colour(background))
            else:
                side = min(i.height for i in imgs)
                imgs = [i.resize((int(i.width * side / i.height), side), Image.Resampling.LANCZOS) for i in imgs]
                out = Image.new("RGB", (sum(i.width for i in imgs) + gap * (len(imgs) - 1), side), colour(background))
            starts, at = [], 0
            for i in imgs:
                out.paste(i, (0, at) if vertical else (at, 0))
                starts.append(at)
                at += (i.height if vertical else i.width) + gap
            if captions:
                draw = ImageDraw.Draw(out)
                f = font(max(16, out.height // 18))
                for n, cap in enumerate(captions[:len(imgs)]):
                    draw.text((12, starts[n] + 8) if vertical else (starts[n] + 12, 8), str(cap), font=f, fill="#ffffff",
                              stroke_width=3, stroke_fill="#000000")
            if max(out.size) > MAX_SIDE:
                out.thumbnail((MAX_SIDE, MAX_SIDE), Image.Resampling.LANCZOS)
            return self._give(out, say("Pictures combined", "Images assemblées"))
        return self._run(work)

    @tool(readonly=True, needs=["image"])
    def convert(self, format: Annotated[Literal["jpg", "png", "webp"], "Format wanted"] = "jpg",
                quality: Annotated[int, "30 to 100"] = 88, max_kb: Annotated[int, "Size to stay under, in KB (0: none)"] = 0,
                images_base64: Pictures = None) -> str:
        """Converts the picture (JPEG, PNG, WebP), optionally under a file size."""
        def work():
            img = upright(load(images_base64))
            fmt, q = format.upper(), max(30, min(100, quality))
            if max_kb and fmt != "PNG":
                img = img.convert("RGB")
                for _ in range(12):
                    out = io.BytesIO()
                    img.save(out, format="WEBP" if fmt == "WEBP" else "JPEG", quality=q)
                    if out.tell() <= max_kb * 1024:
                        break
                    if q > 50:
                        q -= 8
                    else:
                        img = img.resize((int(img.width * 0.85), int(img.height * 0.85)), Image.Resampling.LANCZOS)
            return self._give(img, say("Converted picture", "Image convertie"), fmt, q)
        return self._run(work)

    @tool(readonly=True, needs=["video"])
    def video_mosaic(self, every: Annotated[float, "Seconds between two pictures; 0 = chosen from the length"] = 0,
                     count: Annotated[int, "Or how many pictures over the whole video (60 at most)"] = 0,
                     video: Annotated[str, "Which video of the conversation (its name); empty = the last"] = "",
                     files: Annotated[list[dict], "Filled by the harness"] = None) -> str:
        """A mosaic of a video of the conversation: a picture every few seconds, with its time, in a grid, to see how
        it goes at a glance (shown to the person; nothing is kept)."""
        return self._run(self._mosaic, every, count, video, files)

    def _mosaic(self, every, count, video, files) -> str:
        videos = [f for f in files or [] if isinstance(f, dict) and f.get("data")
                  and (str(f.get("type", "")).startswith("video/")
                       or str(f.get("name", "")).lower().endswith((".mp4", ".mov", ".mkv", ".webm", ".3gp")))]
        if not videos:
            raise Refused("no video in the conversation: send one (+ › Files), or make one first")
        key = str(video or "").strip().lower()
        chosen = next((f for f in reversed(videos) if key and key in str(f.get("name", "")).lower()), videos[-1])
        with tempfile.TemporaryDirectory(prefix="mosaic-") as tmp:
            path = os.path.join(tmp, "video")
            with open(path, "wb") as out:
                out.write(base64.b64decode(str(chosen["data"]).split(",", 1)[-1]))
            try:
                length = float(subprocess.run(
                    ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "default=nw=1:nk=1", path],
                    capture_output=True, text=True, timeout=60).stdout.strip() or 0)
            except (ValueError, OSError, subprocess.SubprocessError):
                length = 0
            if length <= 0:
                raise Refused("this video cannot be read")
            n = max(1, min(int(count or 0), 60)) if count else 0
            step = float(every or 0) or (length / n if n else max(1.0, length / 16))
            step = max(step, length / 60, 0.2)
            times = [round(step * (k + 0.5), 2) for k in range(int(length // step) or 1) if step * (k + 0.5) < length]
            frames = []
            for t in times:
                try:
                    jpg = subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-ss", f"{t:.2f}", "-i", path,
                                          "-frames:v", "1", "-vf", "scale=320:-2", "-f", "image2pipe", "-vcodec", "mjpeg",
                                          "-q:v", "5", "-"], capture_output=True, timeout=60).stdout
                except (OSError, subprocess.SubprocessError):
                    jpg = b""
                if jpg:
                    frames.append({"image": jpg, "t": t})
        if not frames:
            raise Refused("no picture could be taken from this video")
        name = str(chosen.get("name") or "video")
        return self.mosaic(frames, name, say(
            f"Mosaic of {name} shown to the person: {len(frames)} pictures, one every {step:g} s, over {length:.0f} s.",
            f"Mosaïque de {name} affichée : {len(frames)} images, une toutes les {step:g} s, sur {length:.0f} s."))

    @tool(readonly=True, needs=["image"])
    def info(self, images_base64: Pictures = None) -> str:
        """Size, format and metadata of the picture (date, camera, whether a GPS position is inside)."""
        def work():
            raw = load(images_base64)
            exif = raw.getexif()
            tags = {ExifTags.TAGS.get(k, k): v for k, v in exif.items()}
            lines = [f"Size: {raw.width}×{raw.height} px", f"Format: {raw.format or '?'} ({raw.mode})"]
            lines += [f"{label}: {tags[key]}" for key, label in (("DateTime", "Date"), ("Make", "Make"), ("Model", "Camera"),
                                                                 ("Software", "Software")) if tags.get(key)]
            lines.append("GPS position: present" if exif and exif.get_ifd(0x8825) else "GPS position: none")
            return "\n".join(lines)
        return self._run(work)

    @tool(readonly=True, needs=["image"])
    def remove_metadata(self, images_base64: Pictures = None) -> str:
        """The same picture without its metadata (no GPS position, camera or date)."""
        return self._run(lambda: self._give(upright(load(images_base64)), say("Picture without metadata", "Image sans métadonnées")))


if __name__ == "__main__":
    Images().run()
