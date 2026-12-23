import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT.parent / "harness"))     # airanis_mcp, airanis_harness (development checkout)
os.environ.setdefault("READING_DB", os.path.join(tempfile.mkdtemp(), "reading.db"))
