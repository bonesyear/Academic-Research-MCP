"""Release packaging: wheel contents, license files, manifest, README and the artifact scanner.

Run: python -m unittest tests.test_packaging -v
"""
import importlib.util
import json
import re
import shutil
import tempfile
import unittest
from pathlib import Path, PurePosixPath

import academic_credentials as creds
import academic_research_mcp_server as gateway

try:
    import tomllib
except ModuleNotFoundError:  # Python 3.10 has no tomllib
    tomllib = None

ROOT = gateway.ROOT
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
UPSTREAMS = (
    "@cyanheads/crossref-mcp-server",
    "@cyanheads/pubmed-mcp-server",
    "@fre4x/arxiv",
    "@xbghc/semanticscholar-mcp",
    "tavily-mcp",
    "serper-search-scrape-mcp-server",
)
# Everything that must never reach a wheel: the working config, its backups, secrets, the
# vendored deps, tests and docs.
NEVER_SHIPPED = (
    "config/mcp.servers.json",
    "config/mcp.servers.json.bak-20261215-104003",
    "secrets/openaire_token_cache.json",
    "vendor/mcp/__init__.py",
    "tests/test_packaging.py",
    "docs/adr/0022-packaging-and-versioning.md",
)
MUST_SHIP = (
    "kimi.plugin.json",
    "config/mcp.servers.template.json",
    "locales/en-US.json",
    "servers/academic_research_mcp_server.py",
    "servers/academic_setup.py",
    "servers/academic_credentials.py",
    "skills/academic-research/SKILL.md",
)


def load_scanner():
    spec = importlib.util.spec_from_file_location(
        "build_release", ROOT / "tools" / "build_release.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@unittest.skipIf(tomllib is None, "tomllib requires Python 3.11+")
class Pyproject(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
        cls.project = cls.data["project"]
        cls.setuptools = cls.data["tool"]["setuptools"]

    def test_build_requires_setuptools_that_understands_spdx_license(self):
        requires = self.data["build-system"]["requires"]
        self.assertTrue(any(r.startswith("setuptools>=77") for r in requires), requires)

    def test_project_metadata(self):
        self.assertEqual(self.project["name"], "academic-research")
        self.assertEqual(self.project["requires-python"], ">=3.10")
        self.assertEqual(self.project["license"], "Apache-2.0")
        self.assertEqual(self.project["license-files"], ["LICENSE", "NOTICE"])
        self.assertEqual(
            self.project["scripts"], {"academic-research": "academic_research.launcher:main"}
        )

    def test_runtime_dependencies_are_declared(self):
        names = {re.split(r"[<>=!\[ ]", item, 1)[0] for item in self.project["dependencies"]}
        self.assertEqual(names, {"mcp", "anyio", "pydantic"})

    def test_no_license_classifier_conflicts_with_the_spdx_expression(self):
        self.assertFalse([c for c in self.project["classifiers"] if c.startswith("License ::")])

    def test_root_is_the_package_and_only_it_ships(self):
        self.assertEqual(self.setuptools["packages"], ["academic_research"])
        self.assertEqual(self.setuptools["package-dir"], {"academic_research": "."})
        self.assertIs(self.setuptools["include-package-data"], False)

    def test_package_data_globs_cover_what_must_ship(self):
        globs = self.setuptools["package-data"]["academic_research"]
        for rel in MUST_SHIP:
            self.assertTrue((ROOT / rel).is_file(), rel)
            self.assertTrue(
                any(PurePosixPath(rel).match(glob) for glob in globs),
                "%s matches no package-data glob" % rel,
            )

    def test_package_data_globs_never_reach_credentials_backups_or_vendor(self):
        globs = self.setuptools["package-data"]["academic_research"]
        for rel in NEVER_SHIPPED:
            for glob in globs:
                self.assertFalse(
                    PurePosixPath(rel).match(glob),
                    "glob %s would ship %s" % (glob, rel),
                )

    def test_no_glob_is_a_bare_wildcard(self):
        for glob in self.setuptools["package-data"]["academic_research"]:
            self.assertNotIn(glob, {"*", "**", "**/*", "*.*"})


class ShippedFiles(unittest.TestCase):
    def test_license_is_apache_2(self):
        text = (ROOT / "LICENSE").read_text(encoding="utf-8")
        self.assertIn("Apache License", text)
        self.assertIn("Version 2.0, January 2004", text)
        self.assertIn("APPENDIX", text)

    def test_notice_names_every_ported_upstream(self):
        text = (ROOT / "NOTICE").read_text(encoding="utf-8")
        self.assertIn("Apache License, Version 2.0", text)
        for name in UPSTREAMS:
            self.assertIn(name, text)

    def test_readme_covers_install_python_version_setup_and_every_apply_url(self):
        text = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("pip install", text)
        self.assertIn(">=3.10", text)
        self.assertIn("academic_setup.py", text)
        self.assertIn("config/mcp.servers.template.json", text)
        for spec in creds.SOURCES.values():
            if spec.get("apply_url"):
                self.assertIn(spec["apply_url"], text, spec["label"])

    def test_readme_and_notice_carry_no_email_address(self):
        for name in ("README.md", "NOTICE", "LICENSE"):
            self.assertIsNone(EMAIL.search((ROOT / name).read_text(encoding="utf-8")), name)

    def test_manifest_drops_the_python3_shim_and_the_windows_only_platform(self):
        manifest = json.loads((ROOT / "kimi.plugin.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["license"], "Apache-2.0")
        self.assertEqual(set(manifest["interface"]["platforms"]), {"windows", "macos", "linux"})
        server = manifest["mcpServers"]["academic-research"]
        self.assertEqual(server["command"], "academic-research")
        self.assertEqual(server["args"], [])
        self.assertNotIn("cwd", server)
        if tomllib is not None:
            project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
            self.assertEqual(manifest["version"], project["version"])

    def test_launcher_treats_vendor_as_optional(self):
        source = (ROOT / "launcher.py").read_text(encoding="utf-8")
        self.assertIn("if VENDOR.is_dir():", source)
        self.assertIn('if __name__ == "__main__":', source)
        spec = importlib.util.spec_from_file_location("launcher", ROOT / "launcher.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertTrue(callable(module.main))


class ConfigFallback(unittest.TestCase):
    def _root_with(self, files):
        tmp = Path(tempfile.mkdtemp(prefix="academic-config-"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        (tmp / "config").mkdir()
        for name in files:
            (tmp / "config" / name).write_text("{}", encoding="utf-8")
        return tmp

    def test_working_config_wins_when_it_exists(self):
        original = gateway.ROOT
        try:
            gateway.ROOT = self._root_with(["mcp.servers.json", "mcp.servers.template.json"])
            self.assertEqual(gateway._default_config_path().name, "mcp.servers.json")
        finally:
            gateway.ROOT = original

    def test_template_is_used_when_no_working_config_ships(self):
        original = gateway.ROOT
        try:
            gateway.ROOT = self._root_with(["mcp.servers.template.json"])
            self.assertEqual(gateway._default_config_path().name, "mcp.servers.template.json")
        finally:
            gateway.ROOT = original


class ArtifactScanner(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.scanner = load_scanner()

    def _labels(self, text):
        findings = []
        self.scanner.scan_text("fixture", text, findings)
        return {label for _, _, label in findings}

    def test_secret_shapes_and_real_emails_are_reported(self):
        self.assertIn("openai-style key", self._labels("key = 'sk-%s'" % ("A" * 24)))
        self.assertIn("tavily key", self._labels("tvly-%s" % ("b" * 20)))
        self.assertIn("long hex secret", self._labels("token %s" % ("0f" * 18)))
        self.assertIn("email address", self._labels("contact researcher@university.edu now"))
        self.assertIn("credential assignment", self._labels('"TAVILY_API_KEY": "realvalue123"'))

    def test_placeholders_and_code_are_not_reported(self):
        clean = (
            '"TAVILY_API_KEY": ""\n'
            'os.environ.get("NCBI_API_KEY", "")\n'
            "url = https://api.crossref.org/works?query=llm\n"
            "placeholder contact@example.com and nobody@nowhere.invalid\n"
            "NCBI_API_KEY = os.environ.get(\"NCBI_API_KEY\")\n"
        )
        self.assertEqual(self._labels(clean), set())

    def test_forbidden_entries_are_named(self):
        for name in NEVER_SHIPPED:
            self.assertTrue(self.scanner.forbidden_entry("academic_research/" + name), name)
        for name in MUST_SHIP:
            self.assertIsNone(self.scanner.forbidden_entry("academic_research/" + name), name)
        self.assertIsNone(self.scanner.forbidden_entry("academic_research-0.7.0.dist-info/RECORD"))

    def test_required_entries_track_the_source_tree(self):
        required = self.scanner.required_entries()
        for rel in MUST_SHIP:
            self.assertIn("academic_research/" + rel, required)
        on_disk = {p.name for p in (ROOT / "servers").glob("*.py")}
        self.assertEqual(on_disk, {Path(n).name for n in required if "/servers/" in n})

    def test_every_packaged_source_file_passes_the_release_scan(self):
        self.assertIsNotNone(tomllib)
        globs = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))[
            "tool"]["setuptools"]["package-data"]["academic_research"]
        matched = {path for glob in globs for path in ROOT.glob(glob) if path.is_file()}
        for rel in MUST_SHIP:
            self.assertIn(ROOT / rel, matched)
        for path in sorted(matched):
            with self.subTest(file=str(path.relative_to(ROOT))):
                findings = []
                self.scanner.scan_text(path.relative_to(ROOT).as_posix(),
                                       path.read_text(encoding="utf-8"), findings)
                self.assertEqual(findings, [])

    def test_scanner_reads_no_credential_file(self):
        source = (ROOT / "tools" / "build_release.py").read_text(encoding="utf-8")
        self.assertNotIn("academic_credentials", source)
        self.assertNotIn("credentials.json", source)
        self.assertNotIn("openaire_token_cache", source)
        self.assertIn("zipfile.ZipFile", source)


if __name__ == "__main__":
    unittest.main()
