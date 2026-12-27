"""Purpose: Check the desktop and SSH setup paths without live credentials.
Input: Synthetic client files and simulated browser and Google responses.
Output: Assertions on scopes, account checks and credential storage.
"""

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from google.auth.exceptions import RefreshError
from google.oauth2.credentials import Credentials
from googleapiclient.http import HttpRequest

from gdrive import auth, cli

EMAIL = "test@example.org"
DESKTOP = {
    "installed": {
        "project_id": "example-project",
        "client_id": "test.apps.googleusercontent.com",
        "client_secret": "example",
    }
}


class SetupTests(unittest.TestCase):
    """Purpose: Exercise the installed command's setup logic in isolation.
    Input: A temporary home and one example account.
    Output: No requests or writes outside the fixture.
    """

    def setUp(self) -> None:
        home = TemporaryDirectory()
        self.addCleanup(home.cleanup)
        self.home = Path(home.name)
        config = self.home / "config"
        self.client = config / "client.json"
        self.token = config / "token.json"
        self.grant = Credentials(
            "test-token",
            expiry=datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=1),
            client_id="test",
            client_secret="test",
            refresh_token="test-refresh",
            scopes=[auth.SCOPE],
            token_uri="https://oauth2.googleapis.com/token",
        )
        self.addCleanup(patch.stopall)
        patch.object(auth, "CLIENT", self.client).start()
        patch.object(auth, "TOKEN", self.token).start()
        self.login = patch.object(
            auth.InstalledAppFlow,
            "run_local_server",
            autospec=True,
            return_value=self.grant,
        ).start()
        self.api = patch.object(
            HttpRequest, "execute", return_value={"user": {"emailAddress": EMAIL}}
        ).start()
        patch(
            "google.auth.default", side_effect=AssertionError("unexpected ADC")
        ).start()
        self.output, self.errors = io.StringIO(), io.StringIO()

    def command(self, *args: str) -> int:
        with redirect_stdout(self.output), redirect_stderr(self.errors):
            return cli.main(list(args))

    def test_first_run_from_empty_home(self) -> None:
        downloads = self.home / "Downloads"
        downloads.mkdir()
        (downloads / "client_secret_old.json").write_text("wrong client")

        def prompt() -> str:
            (downloads / "client_secret_new.json").write_text(json.dumps(DESKTOP))
            return ""

        with (
            patch.object(Path, "home", return_value=self.home),
            patch("sys.stdin.isatty", return_value=True),
            patch("builtins.input", side_effect=prompt),
            patch("webbrowser.open_new_tab") as browser,
        ):
            self.assertEqual(self.command("setup", "--json"), 0)
        self.assertEqual(browser.call_args_list[0].args, (auth.ONBOARDING,))
        self.assertEqual(
            browser.call_args_list[1].args, (auth.API_PAGE + "project=example-project",)
        )
        self.assertTrue(self.login.call_args.kwargs["open_browser"])
        self.assertEqual(self.login.call_args.kwargs["host"], "127.0.0.1")
        flow = self.login.call_args.args[0]
        url, _ = flow.authorization_url()
        query = parse_qs(urlsplit(url).query)
        self.assertEqual(query["scope"], [auth.SCOPE])
        self.assertEqual(query["code_challenge_method"], ["S256"])
        self.assertEqual(query["access_type"], ["offline"])
        self.assertEqual(json.loads(self.output.getvalue())["email"], EMAIL)
        self.assertNotIn("test-token", self.output.getvalue() + self.errors.getvalue())
        for file in (self.client, self.token):
            self.assertEqual(file.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.token.parent.stat().st_mode & 0o777, 0o700)

    def test_existing_client_and_ssh(self) -> None:
        auth._save(self.client, DESKTOP)
        self.assertEqual(self.command("setup", "--ssh-port", "8750"), 0)
        self.assertEqual(self.login.call_args.kwargs["port"], 8750)
        self.assertFalse(self.login.call_args.kwargs["open_browser"])
        self.assertEqual(json.loads(self.token.read_text())["account"], EMAIL)

    def test_setup_reuses_a_valid_login(self) -> None:
        auth._save(self.client, DESKTOP)
        self.assertEqual(self.command("setup"), 0)
        with patch.object(Credentials, "refresh") as refresh:
            self.assertEqual(self.command("setup"), 0)
            refresh.assert_not_called()
        self.login.assert_called_once()
        self.assertEqual(self.command("login"), 0)
        self.assertEqual(self.login.call_count, 2)

    def test_unexpected_account_or_grant_is_not_saved(self) -> None:
        auth._save(self.client, DESKTOP)
        self.assertEqual(self.command("login", "--account", "wrong@example.org"), 3)
        self.assertFalse(self.token.exists())
        with patch.object(Credentials, "granted_scopes", [auth.SCOPE, "extra"]):
            self.assertEqual(self.command("setup"), 3)
        self.assertFalse(self.token.exists())

    def test_only_setup_opens_browser_after_revocation(self) -> None:
        auth._save(self.client, DESKTOP)
        self.grant.expiry = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(
            hours=1
        )
        self.assertEqual(self.command("setup"), 0)
        self.login.reset_mock()
        with patch.object(Credentials, "refresh", side_effect=RefreshError("revoked")):
            self.assertEqual(self.command("status"), 3)
            self.login.assert_not_called()
            self.assertEqual(self.command("setup"), 0)
            self.login.assert_called_once()

    def test_import_existing_client(self) -> None:
        source = self.home / "download.json"
        source.write_text(json.dumps(DESKTOP))
        self.assertEqual(self.command("setup", "--client", str(source)), 0)
        self.assertEqual(
            auth._read_client(self.client)["client_id"],
            DESKTOP["installed"]["client_id"],
        )
        self.assertIn(EMAIL, self.output.getvalue())

    def test_bad_client_and_missing_session(self) -> None:
        auth._save(self.client, {"web": {}})
        self.assertEqual(self.command("setup"), 3)
        self.assertEqual(self.command("ls"), 3)
        self.assertIn("gdrive setup", self.errors.getvalue())
        self.assertFalse(self.output.getvalue())
        self.login.assert_not_called()
        self.api.assert_not_called()
