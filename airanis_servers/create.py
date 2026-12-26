"""Pictures, voices, sounds, music and short videos made by your own models: this server makes nothing itself, it asks the one you
already run. `python -m airanis_servers.create` (CREATE_MCP_PORT, 8425).

    CREATE_IMAGE_URL    a server with the API of OpenAI's images (LocalAI…) or of Stable Diffusion web UI (AUTOMATIC1111,
                        Forge, SD.Next), or ComfyUI; CREATE_IMAGE_API says which: openai (default), sdwebui or comfyui
    CREATE_SPEECH_URL   a server with the API of OpenAI's speech (Kokoro-FastAPI, LocalAI, openedai-speech…)
    CREATE_SOUND_URL    ComfyUI, with a workflow that makes sound or music
    CREATE_VIDEO_URL    ComfyUI, with a workflow that makes a short video (MP4 or WebM)

A tool whose address is missing is not offered. For ComfyUI, make the workflow there, export it for the API (Workflow,
Export (API)) and write, where the values go, "%prompt%", "%negative%", "%width%", "%height%", "%seconds%", "%frames%", "%seed%";
the file is CREATE_IMAGE_WORKFLOW, CREATE_SOUND_WORKFLOW or CREATE_VIDEO_WORKFLOW. "%frames%" follows CREATE_VIDEO_FPS (16) and
is a multiple of 4 plus 1, as video models want; CREATE_VIDEO_SECONDS (5) is the longest video. What is made goes to the person's Creations.
"""
from __future__ import annotations

import asyncio
import base64
import copy
import json
import os
import random
import re
import time
from pathlib import Path
from typing import Annotated, Literal

import httpx

from airanis_mcp import McpService, tool

from .common import say

SHAPES = {"square": (1024, 1024), "landscape": (1216, 832), "portrait": (832, 1216)}
NEGATIVE = "nudity, nsfw, gore, watermark, text"
VIDEO_SHAPES = {"landscape": (832, 480), "portrait": (480, 832), "square": (640, 640)}
MAX_BYTES = 25_000_000
WAIT = 1800                         # seconds a model may take, its loading included
TYPES = {"mp3": "audio/mpeg", "wav": "audio/wav", "flac": "audio/flac", "opus": "audio/ogg", "ogg": "audio/ogg", "png": "image/png",
         "jpg": "image/jpeg", "jpeg": "image/jpeg", "webp": "image/webp", "mp4": "video/mp4", "webm": "video/webm"}


class Failed(RuntimeError):
    pass


def setting(name: str, default: str = "") -> str:
    return os.environ.get(f"CREATE_{name}", default).strip()


def filled(node, values: dict):
    """A workflow with its marks replaced: "%seed%" alone becomes a number, inside a longer text it is written there."""
    if isinstance(node, dict):
        return {k: filled(v, values) for k, v in node.items()}
    if isinstance(node, list):
        return [filled(v, values) for v in node]
    if isinstance(node, str):
        whole = re.fullmatch(r"%(\w+)%", node)
        if whole and whole[1] in values:
            return values[whole[1]]
        return re.sub(r"%(\w+)%", lambda m: str(values.get(m[1], m[0])), node)
    return copy.copy(node)


def kind_of(data: bytes) -> str:
    """The file's extension, from its first bytes: what the other server says of it is not needed."""
    for mark, ext in ((b"\x89PNG", "png"), (b"\xff\xd8\xff", "jpg"), (b"fLaC", "flac"), (b"OggS", "ogg"), (b"ID3", "mp3"), (b"\x1a\x45\xdf\xa3", "webm")):
        if data.startswith(mark):
            return ext
    if data[4:8] == b"ftyp":
        return "mp4"
    if data[:4] == b"RIFF":
        return "webp" if data[8:12] == b"WEBP" else "wav"
    if len(data) > 1 and data[0] == 0xFF and data[1] & 0xE0 == 0xE0:
        return "mp3"
    raise Failed("the server answered something that is neither a picture, a sound nor a video")


def file_name(text: str, ext: str) -> str:
    short = re.sub(r"[^\w-]+", "-", text.lower()).strip("-")[:40].strip("-")
    return f"{short or 'creation'}.{ext}"


class Create(McpService):
    name, port = "create", 8425
    label = "Creation"
    instructions = "What is made shows under the answer: never write a link or a file name for it."
    transport_for_tests: httpx.AsyncBaseTransport | None = None

    def setup(self) -> None:
        for made, needs in (("make_image", "IMAGE_URL"), ("read_aloud", "SPEECH_URL"), ("make_sound", "SOUND_URL"), ("make_video", "VIDEO_URL")):
            if not setting(needs):
                self.mcp.remove_tool(made)
        self.one = asyncio.Lock()           # one at a time: they share a graphics card

    def http(self, kind: str) -> httpx.AsyncClient:
        key = setting(f"{kind}_KEY")
        # The administrator's own addresses, at home: no proxy.
        return httpx.AsyncClient(base_url=setting(f"{kind}_URL").rstrip("/"), timeout=httpx.Timeout(15, read=WAIT), trust_env=False,
                                 headers={"Authorization": f"Bearer {key}"} if key else {}, transport=self.transport_for_tests)

    async def _comfy(self, kind: str, values: dict) -> bytes:
        path = setting(f"{kind}_WORKFLOW")
        try:
            workflow = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise Failed(f"CREATE_{kind}_WORKFLOW is missing or is not a workflow") from exc
        async with self.http(kind) as c:
            asked = (await self._ok(await c.post("/prompt", json={"prompt": filled(workflow, values)}))).json()["prompt_id"]
            end = time.monotonic() + WAIT
            while time.monotonic() < end:
                done = (await self._ok(await c.get(f"/history/{asked}"))).json().get(asked)
                if done and done.get("status", {}).get("status_str") == "error":
                    raise Failed("ComfyUI could not run the workflow: see its log")
                if done and (done.get("outputs") or done.get("status", {}).get("completed")):
                    for out in done.get("outputs", {}).values():
                        for f in out.get("images", []) + out.get("audio", []) + out.get("video", []) + out.get("gifs", []):
                            if f.get("type") == "output":
                                return (await self._ok(await c.get("/view", params={k: f.get(k, "") for k in ("filename", "subfolder", "type")}))).content
                    raise Failed("the workflow saved nothing")
                await asyncio.sleep(1)
        raise Failed("it took too long")

    @staticmethod
    async def _ok(r: httpx.Response) -> httpx.Response:
        if r.status_code >= 400:
            raise Failed(f"the model's server answered {r.status_code}")
        if len(r.content) > MAX_BYTES * 2:
            raise Failed("too large")
        return r

    async def _image(self, prompt: str, shape: str) -> bytes:
        width, height = SHAPES[shape]
        api = setting("IMAGE_API", "openai")
        negative, model = setting("NEGATIVE", NEGATIVE), setting("IMAGE_MODEL")
        if api == "comfyui":
            return await self._comfy("IMAGE", {"prompt": prompt, "negative": negative, "width": width, "height": height, "seed": random.getrandbits(48)})
        async with self.http("IMAGE") as c:
            if api == "sdwebui":
                body = {"prompt": prompt, "negative_prompt": negative, "width": width, "height": height, "steps": int(setting("IMAGE_STEPS", "25")),
                        **({"override_settings": {"sd_model_checkpoint": model}} if model else {})}
                return base64.b64decode((await self._ok(await c.post("/sdapi/v1/txt2img", json=body))).json()["images"][0].split(",", 1)[-1])
            if api != "openai":
                raise Failed("CREATE_IMAGE_API: openai, sdwebui or comfyui")
            body = {"prompt": prompt, "n": 1, "size": f"{width}x{height}", "response_format": "b64_json", **({"model": model} if model else {})}
            return base64.b64decode((await self._ok(await c.post("/v1/images/generations", json=body))).json()["data"][0]["b64_json"])

    async def _made(self, work, text: str, title: str) -> str:
        try:
            async with self.one:
                data = await work
            if len(data) > MAX_BYTES:
                raise Failed("too large")
            ext = kind_of(data)
        except Failed:
            raise
        except httpx.HTTPError as exc:
            raise Failed("the model's server does not answer") from exc
        except (KeyError, IndexError, ValueError, TypeError, AttributeError) as exc:
            raise Failed("the model's server answered something unexpected") from exc
        return self.file(data, file_name(title or text, ext), TYPES[ext], title or text[:80])

    def _job(self, title: str, work, text: str) -> str:
        async def run(report):
            report(None, say("Waiting for the model", "En attente du modèle"))
            return await self._made(work(), text, title)
        return self.start_job(title, run, "Started. It shows by itself in the conversation when it is ready; do not call the tool again.")

    @tool()
    async def make_image(self, prompt: Annotated[str, "What to show, in English: subject, place, light, style; no instruction"],
                         shape: Annotated[Literal["square", "landscape", "portrait"], "Shape of the picture"] = "square",
                         title: Annotated[str, "A few words, in the person's language"] = "") -> str:
        """Draws a new picture from a description. Not for a chart, a map or a change to an existing picture."""
        prompt = prompt.strip()[:2000]
        if not prompt:
            return "What should it show?"
        return self._job(title.strip() or say("Picture", "Image"), lambda: self._image(prompt, shape), prompt)

    @tool()
    async def read_aloud(self, text: Annotated[str, "The words to say, exactly as they are"],
                         voice: Annotated[str, "Name of a voice; empty: the usual one"] = "",
                         title: Annotated[str, "A few words, in the person's language"] = "") -> str:
        """Makes a sound file of a text said aloud (a message, a story, a dictation)."""
        text = text.strip()[:6000]
        if not text:
            return "Which text?"

        async def work() -> bytes:
            async with self.http("SPEECH") as c:
                r = await c.post("/v1/audio/speech", json={"model": setting("SPEECH_MODEL", "kokoro"), "input": text, "response_format": "mp3",
                                                         "voice": voice.strip()[:60] or setting("SPEECH_VOICE", "alloy")})
                return (await self._ok(r)).content
        return self._job(title.strip() or say("Reading", "Lecture"), work, text)

    @tool()
    async def make_sound(self, prompt: Annotated[str, "The sound or the music, in English: instruments, mood, tempo, or what makes the noise"],
                         seconds: Annotated[int, "Length, 1 to 180"] = 20,
                         title: Annotated[str, "A few words, in the person's language"] = "") -> str:
        """Makes a new sound or a piece of music from a description. Not for a voice that reads a text."""
        prompt = prompt.strip()[:2000]
        if not prompt:
            return "Which sound?"
        values = {"prompt": prompt, "negative": "", "seconds": max(1, min(180, int(seconds))), "seed": random.getrandbits(48)}
        return self._job(title.strip() or say("Sound", "Son"), lambda: self._comfy("SOUND", values), prompt)


    @tool()
    async def make_video(self, prompt: Annotated[str, "The scene, in English: subject, what moves, place, light, camera; no instruction"],
                         shape: Annotated[Literal["landscape", "portrait", "square"], "Shape of the video"] = "landscape",
                         seconds: Annotated[int, "Length; a few seconds, the server keeps it short"] = 5,
                         title: Annotated[str, "A few words, in the person's language"] = "") -> str:
        """Makes a new short video from a description; it takes minutes. Not for a still picture or a change to an existing video."""
        prompt = prompt.strip()[:2000]
        if not prompt:
            return "What should it show?"
        width, height = VIDEO_SHAPES[shape]
        length = max(1, min(int(setting("VIDEO_SECONDS", "5")), int(seconds)))
        values = {"prompt": prompt, "negative": setting("NEGATIVE", NEGATIVE), "width": width, "height": height, "seconds": length,
                  "frames": length * int(setting("VIDEO_FPS", "16")) // 4 * 4 + 1, "seed": random.getrandbits(48)}
        return self._job(title.strip() or say("Video", "Vidéo"), lambda: self._comfy("VIDEO", values), prompt)


if __name__ == "__main__":
    Create().run()
