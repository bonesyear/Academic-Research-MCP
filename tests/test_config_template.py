"""The shipped backend template must stay credential-free and complete (L5 hygiene at the file).

Reads only config/mcp.servers.template.json; the working mcp.servers.json is never touched.
Run: python -m unittest tests.test_config_template -v   (vendored CPython 3.12)
"""
import json
import re
import unittest
from pathlib import Path

import academic_credentials as creds
from academic_research_mcp_server import BACKENDS, ROOT

TEMPLATE = ROOT / "config" / "mcp.servers.template.json"
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
ALLOWED_ENV = {"OPENAIRE_TOKEN_CACHE"}


class Template(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = TEMPLATE.read_text(encoding="utf-8")
        cls.servers = json.loads(cls.raw)["mcpServers"]

    def test_every_backend_has_a_launch_command(self):
        self.assertEqual(set(self.servers), set(BACKENDS))
        for name, spec in self.servers.items():
            self.assertTrue(spec.get("command"), name)

    def test_python_entries_point_at_modules_that_exist(self):
        python_entries = [n for n, s in self.servers.items() if s["command"] == "__PYTHON__"]
        self.assertEqual(len(python_entries), 13)
        for name in python_entries:
            args = self.servers[name]["args"]
            self.assertEqual(len(args), 1, name)
            module = ROOT / args[0].replace("__ROOT__/", "")
            self.assertTrue(module.is_file(), module)

    def test_no_node_entry_remains(self):
        self.assertEqual([n for n, s in self.servers.items() if s["command"] == "npx"], [])

    def test_no_credential_name_or_email_appears_anywhere(self):
        for spec in creds.SOURCES.values():
            for name in spec.get("any_of", ()):
                self.assertNotIn(name, self.raw)
        self.assertNotIn(creds.CONTACT_EMAIL_ENV, self.raw)
        self.assertIsNone(EMAIL.search(self.raw))

    def test_the_only_env_entry_is_the_openaire_token_cache_path(self):
        env = {name: spec["env"] for name, spec in self.servers.items() if spec.get("env")}
        self.assertEqual({k for spec in env.values() for k in spec}, ALLOWED_ENV)
        self.assertEqual(
            env["openaire"]["OPENAIRE_TOKEN_CACHE"],
            "__HOME__/.academic-research/openaire_token_cache.json",
        )


if __name__ == "__main__":
    unittest.main()
