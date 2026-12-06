"""The `setup` op: what the model sees about configuration, and never a password.

agent.py imports Playwright at module level for the browser ops; `setup` opens
no browser, so a stand-in module is enough here and the test runs without it.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

LIB = Path(__file__).resolve().parent.parent / "lib"
sys.path.insert(0, str(LIB))
if "playwright.sync_api" not in sys.modules:
    try:
        import playwright.sync_api  # noqa: F401
    except ImportError:
        stand_in = types.ModuleType("playwright.sync_api")
        stand_in.Error = Exception
        stand_in.sync_playwright = None
        sys.modules["playwright"] = types.ModuleType("playwright")
        sys.modules["playwright.sync_api"] = stand_in

import agent  # noqa: E402
import credentials  # noqa: E402


def keys(value) -> set[str]:
    if isinstance(value, dict):
        return set(value) | {key for item in value.values() for key in keys(item)}
    if isinstance(value, list):
        return {key for item in value for key in keys(item)}
    return set()


class SetupTest(unittest.TestCase):
    def test_reports_profiles_command_and_no_secret(self) -> None:
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"DSH_HOME": home}):
            folder = Path(home) / "storages" / "dsh-library-access" / "institutions"
            folder.mkdir(parents=True)
            (folder / "broken.json").write_text("[]", encoding="utf-8")
            result = agent.action_setup()

        self.assertTrue(result["ok"])
        scnu = next(entry for entry in result["institutions"] if entry["id"] == "scnu")
        self.assertEqual([route["id"] for route in scnu["routes"]], ["carsi", "vpn"])
        self.assertTrue(all(route["autoLogin"] for route in scnu["routes"]))
        self.assertEqual([Path(path).name for path in result["invalidProfiles"]], ["broken.json"])
        self.assertEqual(result["profileDir"], str(folder))
        self.assertIn(f'"{sys.executable}"', result["credentialCommand"])
        self.assertIn(str(LIB / "credentials.py"), result["credentialCommand"])
        self.assertTrue(result["credentialCommand"].startswith("& "), "PowerShell call operator")
        self.assertFalse({key for key in keys(result) if "password" in key.lower()})
        json.dumps(result)

    @unittest.skipUnless(credentials.supported(), "the Windows Credential Manager exists only on Windows")
    def test_lists_stored_usernames_only(self) -> None:
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"DSH_HOME": home}):
            credentials.store("scnu", "zz-test-route", "student01", "hidden-🔑")
            try:
                result = agent.action_setup()
            finally:
                credentials.delete("scnu", "zz-test-route")
        scnu = next(entry for entry in result["institutions"] if entry["id"] == "scnu")
        self.assertIn({"route": "zz-test-route", "username": "student01"}, scnu["accounts"])
        self.assertNotIn("hidden-🔑", json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    unittest.main()
