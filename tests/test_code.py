"""The code server with a real sandbox process. Without root there are no separate accounts (SANDBOX_SHARED_ACCOUNT):
what the container brings (accounts, no network) is checked by tools/check-sandbox.sh."""
import base64
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import pytest

from airanis_servers.code import Code

SANDBOX = Path(__file__).resolve().parents[1] / "sandbox"
FILE = "[AIRANIS_FILE]"


@pytest.fixture(scope="module")
def service():
    with tempfile.TemporaryDirectory() as d:
        os.mkdir(d + "/work")
        env = {**os.environ, "SANDBOX_SOCKET": d + "/s", "SANDBOX_WORK": d + "/work", "SANDBOX_SHARED_ACCOUNT": "tests"}
        p = subprocess.Popen([sys.executable, "-I", str(SANDBOX / "runner.py")], env=env)
        for _ in range(100):
            if os.path.exists(d + "/s"):
                break
            time.sleep(0.05)
        s = Code()
        s.socket, s.work = d + "/s", d + "/work"
        yield s
        p.terminate()
        p.wait()


def b64(text): return base64.b64encode(text.encode()).decode()


def files(answer):
    out, rest = {}, answer
    while FILE in rest:
        rest = rest[rest.index(FILE) + len(FILE):]
        doc, _ = json.JSONDecoder().raw_decode(rest)
        out[doc["name"]] = base64.b64decode(doc["data"])
    return out


def test_prints_and_shows_the_last_value(service):
    assert service.run_python("x = 2**100\nprint('hi')\nx") == f"hi\n{2**100}"
    assert "ZeroDivisionError" in service.run_python("1/0")
    assert "printed nothing" in service.run_python("x = 1")


def test_files_in_and_out(service):
    given = [{"name": "../a.csv", "data": b64("m,v\n1,10\n2,32\n")}]
    answer = service.run_python("import csv\nrows=list(csv.DictReader(open('.._a.csv')))\nopen('sum.csv','w').write('total\\n%d' % sum(int(r['v']) for r in rows))", files=given)
    assert files(answer) == {"sum.csv": b"total\n42"}              # not the file given, nor main.py
    assert "main.py" not in service.run_python("import os\nos.listdir('.') == ['main.py']").replace("True", "")


def test_a_long_csv_keeps_its_name(service):
    assert service.run_python("open('big.csv').read()", files=[{"name": "big.csv.txt", "data": b64("a,b")}]) == "a,b"


def test_nothing_is_kept_or_left_running(service):
    service.run_python("open('x','w').write('1')\nimport subprocess,sys\nsubprocess.Popen([sys.executable,'-c','import time; time.sleep(30)'])")
    assert os.listdir(service.work) == []
    assert "False" in service.run_python("import os\nos.path.exists('x')")


def test_links_to_the_system_are_not_followed(service):
    assert files(service.run_python("import os\nos.symlink('/etc/passwd','p.txt')\nos.mkfifo('f')\nos.mkdir('d')")) == {}


def test_limits(service):
    t = time.time()
    assert "Stopped after 1 s" in service.run_python("print('begun', flush=True)\nwhile True: pass", seconds=1)
    assert time.time() - t < 5
    assert "failed" in service.run_python("x = bytearray(3 * 1024**3)")
    long = service.run_python("print('a' * 5_000_000)")
    assert len(long) < 13_000
    assert "Too large" in service.run_python("open('big','wb').write(b'0' * 20_000_000)")


def test_the_server_is_not_in_its_environment(service, monkeypatch):
    assert "SANDBOX" not in service.run_python("import os\nprint(dict(os.environ))")


def test_without_a_sandbox():
    s = Code()
    s.socket = "/nowhere/s"
    assert "did not run" in s.run_python("1")
