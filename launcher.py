#!/usr/bin/env python3
"""Start the academic MCP gateway. `vendor/` is an optional offline accelerator."""

from pathlib import Path
import runpy
import site
import sys


ROOT = Path(__file__).resolve().parent
VENDOR = ROOT / "vendor"


def main():
    # An installed package resolves mcp/pydantic from site-packages; a source checkout
    # without them falls back to the vendored copies.
    if VENDOR.is_dir():
        site.addsitedir(str(VENDOR))
        sys.path.insert(0, str(VENDOR))
    sys.path.insert(0, str(ROOT))
    runpy.run_path(str(ROOT / "servers" / "academic_research_mcp_server.py"), run_name="__main__")


if __name__ == "__main__":
    main()
