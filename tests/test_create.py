"""The creation server, against played model servers of each kind."""
import asyncio
import base64
import json

import httpx
import pytest

from airanis_servers.create import Create, Failed, filled, kind_of

PNG, MP3, FLAC = b"\x89PNG\r\n\x1a\n" + b"0" * 50, b"ID3" + b"0" * 50, b"fLaC" + b"0" * 50
WORKFLOW = {"3": {"class_type": "KSampler", "inputs": {"seed": "%seed%", "model": ["4", 0]}}, "6": {"inputs": {"text": "photo of %prompt%, sharp"}},
            "7": {"inputs": {"seconds": "%seconds%", "width": "%width%"}},
            "8": {"inputs": {"length": "%frames%"}}}


@pytest.fixture
def world(monkeypatch, tmp_path):
    for k in ("IMAGE_URL", "IMAGE_API", "IMAGE_MODEL", "SPEECH_URL", "SOUND_URL", "VIDEO_URL", "VIDEO_SECONDS", "VIDEO_FPS"):
        monkeypatch.delenv(f"CREATE_{k}", raising=False)
    (tmp_path / "w.json").write_text(json.dumps(WORKFLOW))
    seen = []

    def make(answer=None, **env):
        for k, v in env.items():
            monkeypatch.setenv(f"CREATE_{k}", v.replace("WORKFLOW", str(tmp_path / "w.json")))

        def play(r: httpx.Request):
            seen.append((r.url.path, json.loads(r.content) if r.content else dict(r.url.params), r.headers.get("authorization")))
            if answer is not None:
                return answer(r) if callable(answer) else answer
            return {"/v1/images/generations": lambda: httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(PNG).decode()}]}),
                    "/sdapi/v1/txt2img": lambda: httpx.Response(200, json={"images": [base64.b64encode(PNG).decode()]}),
                    "/v1/audio/speech": lambda: httpx.Response(200, content=MP3), "/prompt": lambda: httpx.Response(200, json={"prompt_id": "p1"}),
                    "/history/p1": lambda: httpx.Response(200, json={"p1": {"outputs": {"9": {"audio": [{"filename": "a.flac", "subfolder": "x", "type": "output"}]}}}}),
                    "/view": lambda: httpx.Response(200, content=FLAC)}[r.url.path]()
        monkeypatch.setattr(Create, "transport_for_tests", httpx.MockTransport(play))
        return Create(), seen
    return make


def result(service, call) -> dict:
    async def run():
        said = await call
        assert "[AIRANIS_JOB]" in said
        ident = json.loads(said.split("[AIRANIS_JOB]", 1)[1].splitlines()[0])["id"]
        for _ in range(200):
            j = json.loads(service.job_status(ident))
            if j["status"] != "running":
                return j
            await asyncio.sleep(.01)
    return asyncio.run(run())


def held(job) -> dict:
    assert job["status"] == "done", job
    return json.loads(job["result"].split("[AIRANIS_FILE]", 1)[1])


def test_only_what_is_set_up_is_offered(world):
    def tools(s): return {t.name for t in asyncio.run(s.mcp.list_tools())}
    assert tools(world()[0]) == {"job_status"}
    assert tools(world(SPEECH_URL="http://voice")[0]) == {"job_status", "read_aloud"}


@pytest.mark.parametrize("api, path", [("openai", "/v1/images/generations"), ("sdwebui", "/sdapi/v1/txt2img")])
def test_a_picture(world, api, path):
    s, seen = world(IMAGE_URL="http://img/", IMAGE_API=api, IMAGE_KEY="k", IMAGE_MODEL="m")
    f = held(result(s, s.make_image("A cat on a boat", "landscape", "Le chat")))
    assert base64.b64decode(f["data"]) == PNG and f["name"] == "le-chat.png" and f["type"] == "image/png" and f["title"] == "Le chat"
    where, asked, key = seen[0]
    assert where == path and asked["prompt"] == "A cat on a boat" and key == "Bearer k" and ("1216x832" == asked.get("size") or asked["width"] == 1216)


def test_a_voice(world):
    s, seen = world(SPEECH_URL="http://voice", SPEECH_VOICE="ff_siwis")
    assert held(result(s, s.read_aloud("Bonjour")))["type"] == "audio/mpeg" and seen[0][1]["voice"] == "ff_siwis" and seen[0][1]["input"] == "Bonjour"


def test_a_sound_from_a_workflow(world):
    s, seen = world(SOUND_URL="http://comfy", SOUND_WORKFLOW="WORKFLOW")
    assert held(result(s, s.make_sound("rain", 999)))["type"] == "audio/flac"
    sent = seen[0][1]["prompt"]
    assert isinstance(sent["3"]["inputs"]["seed"], int) and sent["3"]["inputs"]["model"] == ["4", 0]
    assert sent["6"]["inputs"]["text"] == "photo of rain, sharp" and sent["7"]["inputs"] == {"seconds": 180, "width": "%width%"}
    assert seen[-1][1] == {"filename": "a.flac", "subfolder": "x", "type": "output"}


@pytest.mark.parametrize("where, data, kind", [("images", b"\0\0\0\x20ftypisom" + b"0" * 50, "mp4"), ("gifs", b"\x1a\x45\xdf\xa3" + b"0" * 50, "webm")])
def test_a_video(world, where, data, kind):
    def play(r):
        if r.url.path == "/prompt":
            return httpx.Response(200, json={"prompt_id": "v"})
        if r.url.path == "/view":
            return httpx.Response(200, content=data)
        return httpx.Response(200, json={"v": {"outputs": {"9": {where: [{"filename": "a", "subfolder": "", "type": "output"}]}}}})
    s, seen = world(play, VIDEO_URL="http://comfy", VIDEO_WORKFLOW="WORKFLOW")
    f = held(result(s, s.make_video("waves", "portrait", 60, "Vagues")))
    assert f["name"] == f"vagues.{kind}" and f["type"] == f"video/{kind}" and base64.b64decode(f["data"]) == data
    sent = seen[0][1]["prompt"]
    assert sent["7"]["inputs"] == {"seconds": 5, "width": 480} and sent["8"]["inputs"]["length"] == 81


@pytest.mark.parametrize("answer, said", [(httpx.Response(500), "500"), (httpx.Response(200, json={}), "unexpected"),
                                           (httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(b"<html>").decode()}]}), "neither")])
def test_failures_are_said(world, answer, said):
    s, _ = world(answer, IMAGE_URL="http://img")
    j = result(s, s.make_image("x"))
    assert j["status"] == "failed" and said in j["message"]


def test_a_server_off_or_a_workflow_missing(world):
    def off(_): raise httpx.ConnectError("no")
    s, _ = world(off, IMAGE_URL="http://img")
    assert "does not answer" in result(s, s.make_image("x"))["message"]
    s, _ = world(SOUND_URL="http://comfy", SOUND_WORKFLOW="/nowhere")
    assert "CREATE_SOUND_WORKFLOW" in result(s, s.make_sound("x"))["message"]


def test_pieces():
    assert filled({"a": ["%x%", "%y%"]}, {"x": 1}) == {"a": [1, "%y%"]}
    with pytest.raises(Failed):
        kind_of(b"")
