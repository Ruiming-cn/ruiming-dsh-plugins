"""Windows Credential Manager round trips and the terminal commands.

Runs against the real Credential Manager under a throwaway institution id and
removes what it wrote; skipped off Windows.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "lib"))

import credentials  # noqa: E402

SECRET = "pässwörd-🔑-测试"


@unittest.skipUnless(credentials.supported(), "the Windows Credential Manager exists only on Windows")
class CredentialStoreTest(unittest.TestCase):
    def setUp(self) -> None:
        self.institution = f"zz-test-{uuid.uuid4().hex[:8]}"

    def tearDown(self) -> None:
        credentials.delete(self.institution, "vpn")
        credentials.delete(self.institution)

    def test_round_trip_and_route_precedence(self) -> None:
        credentials.store(self.institution, None, "student01", SECRET)
        credentials.store(self.institution, "vpn", "vpn-user", "other-secret")

        account = credentials.read(self.institution)
        self.assertEqual((account.username, account.password), ("student01", SECRET))
        self.assertNotIn(SECRET, repr(account))
        self.assertEqual(credentials.lookup(self.institution, "vpn").username, "vpn-user")
        self.assertEqual(credentials.lookup(self.institution, "carsi").username, "student01")
        self.assertEqual(
            [account for account in credentials.list_accounts() if account.institution == self.institution],
            [
                credentials.StoredAccount(self.institution, None, "student01"),
                credentials.StoredAccount(self.institution, "vpn", "vpn-user"),
            ],
        )

        self.assertTrue(credentials.delete(self.institution, "vpn"))
        self.assertFalse(credentials.delete(self.institution, "vpn"))
        self.assertEqual(credentials.lookup(self.institution, "vpn").username, "student01")

    def test_terminal_set_and_status_never_print_the_password(self) -> None:
        with tempfile.TemporaryDirectory() as home, mock.patch.dict(os.environ, {"DSH_HOME": home}):
            folder = Path(home) / "storages" / "dsh-library-access"
            (folder / "institutions").mkdir(parents=True)
            profile = json.loads((Path(__file__).resolve().parent.parent / "institutions" / "scnu.json").read_text(encoding="utf-8"))
            profile["id"] = self.institution
            (folder / "institutions" / f"{self.institution}.json").write_text(json.dumps(profile), encoding="utf-8")
            marker = credentials.cooldown_marker(self.institution, "vpn")
            marker.parent.mkdir(parents=True)
            marker.write_text("0", encoding="utf-8")

            output = io.StringIO()
            with mock.patch("builtins.input", return_value=" student01 "), mock.patch(
                "getpass.getpass", return_value=SECRET
            ), contextlib.redirect_stdout(output):
                self.assertEqual(credentials.main(["set", self.institution]), 0)
                self.assertEqual(credentials.main(["status", self.institution]), 0)

            self.assertEqual(credentials.read(self.institution).password, SECRET)
            self.assertFalse(marker.exists(), "storing an account lifts the auto-login pause")
            self.assertIn("student01", output.getvalue())
            self.assertNotIn(SECRET, output.getvalue())

    def test_set_refuses_an_unknown_institution(self) -> None:
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors):
            self.assertEqual(credentials.main(["set", self.institution]), 2)
        self.assertIn("未知机构", errors.getvalue())
        self.assertIsNone(credentials.read(self.institution))


if __name__ == "__main__":
    unittest.main()
