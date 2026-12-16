"""Test package bootstrap: vendored deps + servers on path (mirrors launcher.py)."""
import site
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
site.addsitedir(str(ROOT / "vendor"))
sys.path.insert(0, str(ROOT / "vendor"))
sys.path.insert(0, str(ROOT / "servers"))