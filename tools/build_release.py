#!/usr/bin/env python3
"""Build the release wheel and prove the artifact carries no credentials.

The build is `pip wheel . --no-deps`, which never reads a credential, so a missing key can
never fail it. The scan then fails the release when the artifact contains the working config,
a backup, a secret-shaped string or a real email address. Findings report file, line and
pattern name only — never the matched value.
"""

import argparse
import hashlib
import re
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

FORBIDDEN_PARTS = frozenset({"secrets", ".npm-cache", "vendor", "tests", "docs", "__pycache__"})
FORBIDDEN_NAMES = ("mcp.servers.json", ".bak-", ".pyc")

SECRET_PATTERNS = (
    ("openai-style key", re.compile(r"\bsk-[A-Za-z0-9]{20,}")),
    ("tavily key", re.compile(r"\btvly-[A-Za-z0-9_-]{16,}")),
    ("github token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})")),
    ("aws access key id", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("slack token", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("bearer token", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{20,}")),
    ("long hex secret", re.compile(r"\b[0-9a-f]{32,}\b")),
    (
        "credential assignment",
        re.compile(
            r"(?i)\b(?:api[_-]?key|apikey|access[_-]?token|refresh[_-]?token|secret|password|passwd"
            r"|OPENALEX_API_KEY|SEMANTIC_SCHOLAR_API_KEY|NCBI_API_KEY|CORE_API_KEY"
            r"|OPENAIRE_REFRESH_TOKEN|OPENCITATIONS_ACCESS_TOKEN|TAVILY_API_KEY|SERPER_API_KEY"
            r"|ACADEMIC_CONTACT_EMAIL|UNPAYWALL_EMAIL|OPENALEX_DEFAULT_EMAIL)\b"
            r"[\"']?\s*[:=]\s*[\"'][^\"'\s]{8,}[\"']"
        ),
    ),
)
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
# Placeholder domains only: a real address must never be explained away as an allowlist entry.
EMAIL_ALLOW = re.compile(r"(?i)@(?:example\.(?:com|org|net)|[\w.-]*\.(?:invalid|test)|localhost)\b")


def required_entries():
    names = [
        "academic_research/launcher.py",
        "academic_research/kimi.plugin.json",
        "academic_research/config/mcp.servers.template.json",
        "academic_research/skills/academic-research/SKILL.md",
    ]
    names += [f"academic_research/locales/{p.name}" for p in sorted((ROOT / "locales").glob("*.json"))]
    names += [f"academic_research/servers/{p.name}" for p in sorted((ROOT / "servers").glob("*.py"))]
    return names


def forbidden_entry(name):
    parts = set(Path(name).parts)
    if parts & FORBIDDEN_PARTS:
        return "forbidden directory"
    base = Path(name).name
    if base == "mcp.servers.json":
        return "working config"
    for marker in FORBIDDEN_NAMES[1:]:
        if marker in base:
            return f"forbidden name ({marker})"
    return None


def scan_text(name, text, findings):
    for number, line in enumerate(text.splitlines(), 1):
        for label, pattern in SECRET_PATTERNS:
            if pattern.search(line):
                findings.append((name, number, label))
        for match in EMAIL_RE.finditer(line):
            if not EMAIL_ALLOW.search(match.group(0)):
                findings.append((name, number, "email address"))


def scan_wheel(wheel):
    findings = []
    with zipfile.ZipFile(wheel) as archive:
        names = archive.namelist()
        for name in names:
            reason = forbidden_entry(name)
            if reason:
                findings.append((name, 0, reason))
        present = set(names)
        for name in required_entries():
            if name not in present:
                findings.append((name, 0, "required entry missing"))
        for suffix in (".dist-info/licenses/LICENSE", ".dist-info/licenses/NOTICE"):
            if not any(entry.endswith(suffix) for entry in names):
                findings.append((suffix, 0, "required entry missing"))
        for name in names:
            if name.endswith("/") or name.endswith(".pyc"):
                continue
            text = archive.read(name).decode("utf-8", errors="replace")
            scan_text(name, text, findings)
    return names, findings


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", default=str(ROOT.parent / "release"), help="wheel output directory")
    parser.add_argument(
        "--no-build-isolation",
        action="store_true",
        help="build with the already-installed setuptools instead of downloading it",
    )
    args = parser.parse_args()

    out = Path(args.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    command = [sys.executable, "-m", "pip", "wheel", ".", "--no-deps", "--wheel-dir", str(out)]
    if args.no_build_isolation:
        command.append("--no-build-isolation")
    result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True)
    if result.returncode != 0:
        tail = (result.stdout + result.stderr).splitlines()[-40:]
        print("BUILD FAILED (pip wheel exit %s)" % result.returncode)
        print("\n".join(tail))
        return 1

    wheels = sorted(out.glob("academic_research-*.whl"), key=lambda p: p.stat().st_mtime)
    if not wheels:
        print("BUILD FAILED: no academic_research-*.whl in %s" % out)
        return 1
    wheel = wheels[-1]

    names, findings = scan_wheel(wheel)
    digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
    print("wheel:   %s" % wheel)
    print("sha256:  %s" % digest)
    print("size:    %d bytes, %d entries" % (wheel.stat().st_size, len(names)))
    if findings:
        print("SCAN FAILED: %d finding(s)" % len(findings))
        for name, number, label in findings:
            print("  %s:%s  %s" % (name, number, label))
        return 1
    print("scan:    0 credentials, 0 emails, 0 forbidden entries, all required entries present")
    return 0


if __name__ == "__main__":
    sys.exit(main())
