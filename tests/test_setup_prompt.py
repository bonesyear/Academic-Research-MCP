"""Daily credential prompt: pops on a tool call, once per day, only while a field is unfilled.

Run: python -m unittest tests.test_setup_prompt -v
"""
import socket
import subprocess
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

import academic_credentials as creds
import academic_setup as setup


def _free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class DailyPrompt(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Path(tmp.name) / ".academic-research"
        patcher = mock.patch.multiple(creds, STORE_DIR=self.store,
                                      STORE_PATH=self.store / "credentials.json")
        patcher.start()
        self.addCleanup(patcher.stop)
        env = mock.patch.dict("os.environ", {"ACADEMIC_SETUP_PORT": str(_free_port())},
                                clear=True)
        env.start()
        self.addCleanup(env.stop)
        popen = mock.patch.object(setup.subprocess, "Popen")
        self.popen = popen.start()
        self.addCleanup(popen.stop)

    def test_pops_once_per_day_while_a_field_is_missing(self):
        setup.maybe_prompt()
        self.assertEqual(self.popen.call_count, 1)
        argv, kwargs = self.popen.call_args
        self.assertTrue(argv[0][1].endswith("academic_setup.py"))
        self.assertIs(kwargs["stdout"], subprocess.DEVNULL)
        self.assertEqual((self.store / ".setup_prompted").read_text(encoding="utf-8"),
                         date.today().isoformat())

        setup.maybe_prompt()
        self.assertEqual(self.popen.call_count, 1)

    def test_pops_again_the_next_day(self):
        self.store.mkdir(parents=True, exist_ok=True)
        (self.store / ".setup_prompted").write_text(
            (date.today() - timedelta(days=1)).isoformat(), encoding="utf-8")
        setup.maybe_prompt()
        self.assertEqual(self.popen.call_count, 1)

    def test_the_page_child_gets_no_console_window(self):
        setup.maybe_prompt()
        _, kwargs = self.popen.call_args
        if sys.platform == "win32":
            self.assertEqual(kwargs["creationflags"], subprocess.CREATE_NO_WINDOW)
        else:
            self.assertTrue(kwargs["start_new_session"])

    def test_a_page_already_on_the_port_does_not_spend_today(self):
        holder = socket.socket()
        holder.bind(("127.0.0.1", 0))
        holder.listen(1)
        self.addCleanup(holder.close)
        with mock.patch.dict("os.environ",
                             {"ACADEMIC_SETUP_PORT": str(holder.getsockname()[1])}, clear=True):
            setup.maybe_prompt()
        self.popen.assert_not_called()
        self.assertFalse((self.store / ".setup_prompted").exists())

    def test_no_pop_when_everything_is_filled(self):
        creds.save({name: "x" for name in creds.writable_names()})
        setup.maybe_prompt()
        self.popen.assert_not_called()

    def test_never_raises(self):
        with mock.patch.object(creds, "availability", side_effect=RuntimeError("boom")):
            setup.maybe_prompt()
        self.popen.assert_not_called()


if __name__ == "__main__":
    unittest.main()
