"""Code: runs a short Python program in a sandbox, for exact calculations and data files (CSV, Excel).
`python -m airanis_servers.code` (CODE_MCP_PORT, default 8424).

Nothing runs here: the program goes to the sandbox (../sandbox/runner.py), a container of its own without any network,
through a Unix socket (CODE_SANDBOX_SOCKET, default /run/sandbox/sandbox.sock). Each run starts from nothing, with the
conversation's files in its folder; the files it writes go to the person's Creations.
"""
from __future__ import annotations

import base64
import binascii
import json
import mimetypes
import os
import re
import socket
from typing import Annotated

from airanis_mcp import McpService, tool

SOCKET = "/run/sandbox/sandbox.sock"
SECONDS = 60
SHOWN = 12_000                    # characters of output given to the model
MAX_BYTES = 40 * 1024 * 1024


class Unavailable(Exception):
    pass


def ask(request: dict, path: str, seconds: int) -> dict:
    body = json.dumps(request).encode()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(seconds * 3 + 30)               # it may wait for its turn
        try:
            s.connect(path)
            s.sendall(len(body).to_bytes(4, "big") + body)
            with s.makefile("rb") as f:
                size = int.from_bytes(f.read(4), "big")
                answer = f.read(size)
        except OSError as exc:
            raise Unavailable(type(exc).__name__) from exc
    if not size or len(answer) < size:
        raise Unavailable("no answer")
    return json.loads(answer)


def middle_out(text: str, limit: int = SHOWN) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[:limit * 2 // 3] + "\n[…]\n" + text[-limit // 3:]


def given(files: list[dict] | None, images: list[str] | None) -> list[dict]:
    """What the conversation holds, as the files of the run; the latest of a name wins."""
    out: dict[str, dict] = {}
    for n, image in enumerate(images or [], 1):
        out[f"image-{n}.jpg"] = {"name": f"image-{n}.jpg", "data": str(image).split(",", 1)[-1]}
    for f in files or []:
        name = re.sub(r"[/\\\x00-\x1f]+", "_", str(f.get("name") or "file"))
        name = re.sub(r"(\.(?:csv|tsv|jsonl?|xml|ya?ml|md|log))\.txt$", r"\1", name, flags=re.I)     # a long text, as the apps send it
        out[name] = {"name": name, "data": str(f.get("data") or "").split(",", 1)[-1]}
    total, kept = 0, []
    for f in reversed(out.values()):
        try:
            total += len(base64.b64decode(f["data"]))
        except binascii.Error:
            continue
        if total <= MAX_BYTES:
            kept.append(f)
    return kept[::-1]


class Code(McpService):
    name = "code"
    port = 8424
    instructions = "Runs Python for exact calculations and data files."

    def setup(self) -> None:
        self.socket = os.environ.get("CODE_SANDBOX_SOCKET", SOCKET)

    def health(self) -> dict:
        return {"ok": True, "name": self.name, "sandbox": os.path.exists(self.socket)}

    @tool(takes=["image", "document"])
    def run_python(self, code: Annotated[str, "The whole program: nothing is kept from an earlier run"],
                   seconds: Annotated[int, "Time allowed (1 to 60)"] = 30,
                   files: Annotated[list[dict] | None, "Filled by the harness"] = None,
                   images_base64: Annotated[list[str] | None, "Filled by the harness"] = None) -> str:
        """Runs a Python 3.12 program and returns what it prints. Use it for every calculation beyond mental arithmetic,
        dates, statistics, and to read or analyse an attached file (CSV, Excel, JSON): the files of the conversation are
        in the current folder, under their names. numpy, pandas, matplotlib, openpyxl, scipy and sympy are there; there is no
        network and nothing can be installed. Files written to the current folder (a chart as PNG, a table as
        xlsx or csv) are given to the person."""
        seconds = max(1, min(int(seconds), SECONDS))
        inputs = given(files, images_base64)
        try:
            r = ask({"code": code, "files": inputs, "seconds": seconds}, self.socket, seconds)
        except Unavailable as exc:
            return f"The sandbox does not answer ({exc}): the program did not run. Do not invent its result."
        out = [middle_out(r["output"])] if r["output"].strip() else []
        if r["timed_out"]:
            out.append(f"Stopped after {seconds} s: the program was not finished.")
        elif r["code"]:
            out.append("The program failed" + (" (killed: out of memory or time)" if r["code"] < 0 else "") + ":")
        if r["errors"].strip():
            out.append(middle_out(r["errors"], 4000))
        if r["code"] and inputs:
            out.append("Files in the folder: " + ", ".join(f["name"] for f in inputs))
        if r["left_out"]:
            out.append("Too large or too many to give: " + ", ".join(r["left_out"]))
        for f in r["files"]:
            kind = mimetypes.guess_type(f["name"])[0] or "application/octet-stream"
            out.append(self.file(base64.b64decode(f["data"]), f["name"], kind, f["name"]))
        return "\n".join(out) or "The program ran and printed nothing."


if __name__ == "__main__":
    Code().run()
