"""The sandbox: runs short Python programs for the "code" server (airanis_servers/code.py), and nothing else.

It listens on a Unix socket only, in a container with no network at all (docker-compose.example.yml). One request per
connection, JSON both ways, each preceded by its length (4 bytes):
    {"code", "files": [{"name", "data" (base64)}], "seconds"}
    → {"output", "errors", "code", "timed_out", "files": [{"name", "data"}], "left_out": [names]}

Each run has its own account (a number never used twice in a row), its own empty folder and no way to see another
run: when it ends, every process of the account is killed and the folder deleted. Nothing is kept between two runs.
The container gives the walls (no network, read-only system, no privileges, memory and process limits); add gVisor
(runtime: runsc) when the machine has it. Standard library only: this file runs with the right to change accounts.
"""
from __future__ import annotations

import asyncio
import base64
import itertools
import json
import os
import shutil
import signal
import stat
import sys
import tempfile
from pathlib import Path

SOCKET = os.environ.get("SANDBOX_SOCKET", "/run/sandbox/sandbox.sock")
WORK = os.environ.get("SANDBOX_WORK", "/work")
SECONDS = int(os.environ.get("SANDBOX_SECONDS", "60"))
MEMORY = int(os.environ.get("SANDBOX_MEMORY_MB", "2048")) * 1024 * 1024
RUNS = int(os.environ.get("SANDBOX_RUNS", "2"))
SOCKET_GROUP = int(os.environ.get("SANDBOX_SOCKET_GID", "0"))
OUTPUT, REQUEST = 200_000, 80 * 1024 * 1024
FILES, FILE_BYTES, ALL_BYTES = 8, 15 * 1024 * 1024, 30 * 1024 * 1024
ACCOUNTS = range(20000, 60000)
# Without root there are no separate accounts: for the tests only, never to run code one did not write.
SHARED_ACCOUNT = os.environ.get("SANDBOX_SHARED_ACCOUNT") == "tests"
PYTHON, LAUNCH = sys.executable, str(Path(__file__).with_name("launch.py"))

accounts = itertools.cycle(ACCOUNTS)


def processes(uid: int) -> list[int]:
    found = []
    for name in os.listdir("/proc"):
        if name.isdigit():
            try:
                if os.stat(f"/proc/{name}").st_uid == uid and f"\nState:\tZ" not in Path(f"/proc/{name}/status").read_text():
                    found.append(int(name))
            except OSError:
                pass
    return found


async def end(uid: int | None, process: asyncio.subprocess.Process) -> None:
    """Kills everything the run started, processes that left its group included."""
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    if uid is not None:
        for _ in range(50):
            if not processes(uid):
                break
            # One call for the whole account: a process that keeps making others cannot run away from it.
            killer = await asyncio.create_subprocess_exec(PYTHON, "-I", "-c", "import os; os.kill(-1, 9)", user=uid, group=uid,
                                                          extra_groups=[], stderr=asyncio.subprocess.DEVNULL)
            await killer.wait()
            await asyncio.sleep(0.02)
        else:
            os._exit(70)                         # something is still running: the container starts again, clean
    await process.wait()


async def read(stream: asyncio.StreamReader) -> str:
    """The first OUTPUT bytes; the rest is read and forgotten, so the program does not block."""
    kept, cut = b"", False
    while chunk := await stream.read(65536):
        room = OUTPUT - len(kept)
        kept, cut = kept + chunk[:room], cut or len(chunk) > room
    return kept.decode("utf-8", "replace") + ("\n[…]" if cut else "")


def safe(name: str) -> str:
    name = "".join(c for c in os.path.basename(str(name).replace("\\", "/")) if c.isprintable()).strip()[:120]
    return name if name not in ("", ".", "..") else "file"


def made(folder: str, before: dict, uid: int) -> tuple[list[dict], list[str]]:
    """The files the run left at the top of its folder. Regular files of its own account only: a link to a file of
    the system, that this process could read and the run could not, is ignored."""
    out, left, total = [], [], 0
    for entry in sorted(os.listdir(folder)):
        if entry.startswith((".", "__pycache__")) or entry == "main.py":
            continue
        try:
            fd = os.open(os.path.join(folder, entry), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except OSError:
            continue
        with os.fdopen(fd, "rb") as f:
            s = os.fstat(fd)
            if not stat.S_ISREG(s.st_mode) or s.st_uid != uid or before.get(entry) == (s.st_mtime_ns, s.st_size):
                continue
            if len(out) >= FILES or s.st_size > FILE_BYTES or total + s.st_size > ALL_BYTES:
                left.append(entry)
                continue
            data = f.read(FILE_BYTES)
        total += len(data)
        out.append({"name": entry, "data": base64.b64encode(data).decode()})
    return out, left


async def run(request: dict) -> dict:
    uid = None if SHARED_ACCOUNT else next(accounts)
    owner = os.getuid() if uid is None else uid
    seconds = max(1, min(int(request.get("seconds") or 30), SECONDS))
    folder = tempfile.mkdtemp(dir=WORK)
    try:
        for f in [*list(request.get("files") or [])[:FILES], {"name": "main.py", "text": str(request.get("code") or "")}]:
            path = os.path.join(folder, safe(f.get("name", "")))
            with open(path, "wb") as out:
                out.write(f["text"].encode() if "text" in f else base64.b64decode(f.get("data") or ""))
            if uid is not None:
                os.chown(path, uid, uid)
        before = {e.name: (e.stat().st_mtime_ns, e.stat().st_size) for e in os.scandir(folder)}
        if uid is not None:
            os.chown(folder, uid, uid)
        env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": folder, "TMPDIR": folder, "MPLCONFIGDIR": folder + "/.mpl",
               "MPLBACKEND": "Agg", "PYTHONDONTWRITEBYTECODE": "1", "LANG": "C.UTF-8", "OPENBLAS_NUM_THREADS": "2", "OMP_NUM_THREADS": "2"}
        process = await asyncio.create_subprocess_exec(
            PYTHON, "-I", LAUNCH, str(MEMORY), str(seconds), cwd=folder, env=env, start_new_session=True,
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            **({} if uid is None else {"user": uid, "group": uid, "extra_groups": []}))
        texts = asyncio.gather(read(process.stdout), read(process.stderr))
        timed_out = False
        try:
            await asyncio.wait_for(process.wait(), seconds)
        except asyncio.TimeoutError:
            timed_out = True
        finally:
            await end(uid, process)
        output, errors = await texts
        files, left = made(folder, before, owner)
        return {"output": output, "errors": errors, "code": process.returncode, "timed_out": timed_out, "files": files, "left_out": left}
    finally:
        shutil.rmtree(folder, ignore_errors=True)


async def main() -> None:
    if not SHARED_ACCOUNT and os.geteuid() != 0:
        raise SystemExit("the sandbox needs to start as root in its container, to give each run its own account")
    os.umask(0o077)
    if not SHARED_ACCOUNT:
        os.chmod(WORK, 0o711)                    # a run enters its folder, without listing the others
    turn = asyncio.Semaphore(RUNS)

    async def answer(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            size = int.from_bytes(await reader.readexactly(4), "big")
            if size > REQUEST:
                return
            request = json.loads(await reader.readexactly(size))
            async with turn:
                result = await run(request)
            body = json.dumps(result).encode()
            writer.write(len(body).to_bytes(4, "big") + body)
            await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError, ValueError) as exc:
            print("request dropped:", type(exc).__name__, file=sys.stderr)
        finally:
            writer.close()

    if os.path.exists(SOCKET):
        os.unlink(SOCKET)
    server = await asyncio.start_unix_server(answer, SOCKET)
    if SOCKET_GROUP:
        os.chown(SOCKET, 0, SOCKET_GROUP)
    os.chmod(SOCKET, 0o660)                      # the "code" server's group; never the runs' accounts
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
