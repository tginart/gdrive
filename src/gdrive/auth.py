"""Purpose: Give gdrive a private Google OAuth session on each machine.
Input: A desktop client file or an interactive setup request.
Output: A Drive service and the verified account email.
"""

import json
import os
import sys
import webbrowser
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urlencode

from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import Resource, build

SCOPE = "https://www.googleapis.com/auth/drive"
CONFIG = (
    Path(os.getenv("XDG_CONFIG_HOME") or Path.home() / ".config") / "personal-drive-api"
)
CLIENT = CONFIG / "client.json"
TOKEN = CONFIG / "token.json"
ONBOARDING = (
    "https://console.cloud.google.com/auth/overview/personal?clientType=desktop"
)
API_PAGE = "https://console.cloud.google.com/apis/library/drive.googleapis.com?"


class SetupError(Exception):
    """The local Drive session needs user action."""


def setup(
    *, client: Path | None, ssh_port: int | None, account: str | None, force: bool
) -> tuple[Resource, str]:
    """Purpose: Reuse a valid login or start the browser flow.
    Input: Optional client file, SSH tunnel port, email, and login request.
    Output: A verified session. Save a new grant only after the account check.
    """
    if TOKEN.exists() and not (force or client or account or ssh_port):
        try:
            return connect()
        except RefreshError as exc:
            if exc.retryable:
                raise
            print("Drive needs a new login.", file=sys.stderr)
    source = client or CLIENT
    if not client and not CLIENT.exists():
        source = _onboard(ssh_port=ssh_port)
    if not source.is_file():
        raise SetupError(
            f"No desktop client at {source}. Run gdrive setup --client PATH."
        )
    config = _read_client(source)
    if source != CLIENT:
        if CLIENT.exists() and _read_client(CLIENT)["client_id"] != config["client_id"]:
            raise SetupError(f"A different client already exists at {CLIENT}.")
        _save(CLIENT, {"installed": config})
    credentials = _authorize(config, ssh_port=ssh_port, account=account)
    return _verify(credentials, expected=account, save=True)


def connect() -> tuple[Resource, str]:
    """Purpose: Load the local grant without a browser or a Cloud CLI.
    Input: The private token file.
    Output: A verified session with an up-to-date access token.
    """
    if not TOKEN.is_file():
        raise SetupError("No Drive login. Run gdrive setup.")
    try:
        credentials = Credentials.from_authorized_user_file(str(TOKEN))
    except ValueError as exc:
        raise SetupError("Invalid Drive token. Run gdrive login.") from exc
    if set(credentials.scopes or []) != {SCOPE}:
        raise SetupError("Expected only the Drive scope. Run gdrive login.")
    refresh = not credentials.valid
    if refresh:
        credentials.refresh(Request())
    return _verify(credentials, expected=credentials.account, save=refresh)


def _verify(
    credentials: Credentials, *, expected: str | None, save: bool
) -> tuple[Resource, str]:
    """Purpose: Prevent an unexpected account or grant from use.
    Input: Google credentials, optional account email, and cache choice.
    Output: The Drive service and email for the permitted account.
    """
    scopes = credentials.granted_scopes or credentials.scopes
    if isinstance(scopes, str):
        scopes = scopes.split()
    if set(scopes or []) != {SCOPE}:
        raise SetupError("Expected only the Drive scope. Run gdrive login.")
    service = build("drive", "v3", credentials=credentials, cache_discovery=False)
    profile = service.about().get(fields="user(emailAddress)").execute()
    email = profile["user"]["emailAddress"]
    if expected and email.casefold() != expected.casefold():
        raise SetupError(
            f"Wrong Google account. Run gdrive login --account {expected}."
        )
    if save:
        data = json.loads(credentials.to_json())
        data.update(type="authorized_user", account=email)
        _save(TOKEN, data)
    return service, email


def _onboard(*, ssh_port: int | None) -> Path:
    """Purpose: Help a first-time user create a Google desktop client.
    Input: A terminal and the optional SSH port.
    Output: The path the user supplied or one new Google download.
    """
    if not sys.stdin.isatty():
        raise SetupError("Run gdrive setup in a terminal or pass --client PATH.")
    downloads = Path.home() / "Downloads"
    before = set(downloads.glob("client_secret_*.json"))
    print(
        "Create a Personal mode Desktop app. Accept Google's policy if you agree, "
        "then choose Download JSON.",
        file=sys.stderr,
    )
    _open(ONBOARDING, remote=ssh_port is not None)
    print(
        "Path to the JSON (Enter to detect a new file in ~/Downloads): ",
        end="",
        file=sys.stderr,
        flush=True,
    )
    answer = input().strip()
    if answer:
        source = Path(answer.strip("'\"")).expanduser()
    else:
        new = set(downloads.glob("client_secret_*.json")) - before
        if len(new) != 1:
            raise SetupError(
                "Could not identify one new client. Run gdrive setup --client PATH."
            )
        source = new.pop()
    app = _read_client(source)
    print("Enable Google Drive API in this project, then press Enter.", file=sys.stderr)
    _open(
        API_PAGE + urlencode({"project": app["project_id"]}),
        remote=ssh_port is not None,
    )
    input()
    return source


def _open(url: str, *, remote: bool) -> None:
    print(url, file=sys.stderr)
    if not remote:
        webbrowser.open_new_tab(url)


def _read_client(source: Path) -> dict:
    """Purpose: Accept desktop clients and use only Google's OAuth endpoints.
    Input: A downloaded client JSON file.
    Output: The client details for the OAuth library.
    """
    try:
        app = json.loads(source.read_text())["installed"]
        for field in ("project_id", "client_id", "client_secret"):
            if not isinstance(app[field], str) or not app[field].strip():
                raise ValueError(f"Missing {field}")
        return {
            "project_id": app["project_id"],
            "client_id": app["client_id"],
            "client_secret": app["client_secret"],
            "auth_uri": "https://accounts.google.com/o/oauth2/v2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
        }
    except (KeyError, TypeError, ValueError) as exc:
        raise SetupError(
            "Use the JSON from a Google Desktop app OAuth client."
        ) from exc


def _authorize(app: dict, *, ssh_port: int | None, account: str | None) -> Credentials:
    """Purpose: Request full Drive access in the user's browser.
    Input: A desktop client and optional SSH port and account hint.
    Output: Refreshable credentials from a loopback callback with PKCE.
    """
    flow = InstalledAppFlow.from_client_config(
        {"installed": app}, scopes=[SCOPE], autogenerate_code_verifier=True
    )
    print("Approve Google Drive access in your browser.", file=sys.stderr)
    # Keep the consent link off stdout, including in SSH sessions.
    with redirect_stdout(sys.stderr):
        credentials = flow.run_local_server(
            host="127.0.0.1",
            port=ssh_port or 0,
            open_browser=ssh_port is None,
            login_hint=account,
            prompt="consent",
            timeout_seconds=600,
            authorization_prompt_message="Open in your browser:\n{url}"
            if ssh_port
            else None,
            success_message="Return to your terminal to check the Drive connection.",
        )
    if not credentials.refresh_token:
        raise SetupError("Google did not issue a refresh token. Run gdrive login.")
    return credentials


def _save(path: Path, data: dict) -> None:
    """Purpose: Keep credentials private and replace them in one operation.
    Input: A local path and credential data.
    Output: A file with mode 0600.
    """
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as temp:
        try:
            json.dump(data, temp)
            temp.close()
            Path(temp.name).replace(path)
        finally:
            Path(temp.name).unlink(missing_ok=True)
