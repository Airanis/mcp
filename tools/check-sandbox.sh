#!/usr/bin/env bash
# Checks the walls of a running sandbox container, from the inside, as the code people run would meet them.
# Usage: tools/check-sandbox.sh <name of the servers' container>     (docker rights needed)
set -euo pipefail
docker exec -i "${1:?name of the servers container}" python - <<'P'
import sys
from airanis_servers.code import ask
def run(code, seconds=10): return ask({"code": code, "files": [], "seconds": seconds}, "/run/sandbox/sandbox.sock", seconds)
bad = []
def check(what, ok, seen=""):
    print("OK    " if ok else "FAILED", what, "" if ok else seen); ok or bad.append(what)
r = run("import os\nprint(os.getuid(), os.getgroups(), open('/proc/self/status').read().split('CapEff:')[1].split()[0])")
uid, rest = r["output"].split(" ", 1)
check("own account, no group, no capability", 20000 <= int(uid) < 60000 and rest.split() == ["[]", "0" * 16], r)
r = run("import socket\nsocket.create_connection(('1.1.1.1', 443), 3)")
check("no network", r["code"] != 0 and "unreachable" in r["errors"].lower(), r)
r = run("import socket\ns = socket.socket(socket.AF_UNIX)\ns.connect('/run/sandbox/sandbox.sock')")
check("the runner's socket is closed to it", "PermissionError" in r["errors"], r)
for path in ("/", "/sandbox", "/tmp", "/dev/shm", "/work", "/run/sandbox"):
    r = run(f"open({path!r} + '/x', 'w')")
    check(f"cannot write in {path}", r["code"] != 0, r)
r = run("import os\nos.listdir('/work')")
check("cannot list the other runs", "PermissionError" in r["errors"], r)
r = run("import os, time\nif os.fork() == 0:\n    os.setsid()\n    if os.fork() == 0:\n        time.sleep(60)\n    os._exit(0)")
r = run("import os\nprint([p for p in os.listdir('/proc') if p.isdigit() and os.stat('/proc/' + p).st_uid >= 20000 and os.stat('/proc/' + p).st_uid != os.getuid()])")
check("nothing left of an earlier run", r["output"].strip() == "[]", r)
r = run("import os\nwhile True:\n    try: os.fork()\n    except OSError: pass", 3)
check("a fork bomb is stopped", r["timed_out"], r)
check("and the sandbox still answers", run("print(1)")["output"] == "1\n")
r = run("x = []\nwhile True: x.append(bytearray(50_000_000))")
check("memory is limited", r["code"] != 0, r)
r = run("import pandas, scipy, sympy, openpyxl, matplotlib.pyplot as plt\nplt.plot([1, 2])\nplt.show()", 40)
check("the libraries and a chart", [f["name"] for f in r["files"]] == ["figure-1.png"], r["errors"])
sys.exit(1 if bad else 0)
P
