"""Purpose: Expose Google Drive as Unix commands and byte streams.
Input: Command arguments and optional stdin.
Output: Results on stdout, diagnostics on stderr, and a process exit code.
"""

import argparse
import json
import os
import sys
import webbrowser
from importlib.metadata import version
from pathlib import Path

from google.auth.exceptions import GoogleAuthError
from google_auth_oauthlib.flow import WSGITimeoutError
from googleapiclient.errors import HttpError
from httplib2 import HttpLib2Error
from oauthlib.oauth2 import OAuth2Error
from requests.exceptions import RequestException

from . import auth, files


def main(argv: list[str] | None = None) -> int:
    """Purpose: Parse a command and map failures to stable Unix exit codes.
    Input: Optional arguments in place of sys.argv.
    Output: A process exit status. Never log an OAuth response or token.
    """
    args = _parse(argv)
    try:
        _run(args)
        sys.stdout.flush()
        return 0
    except BrokenPipeError:
        with open(os.devnull, "wb") as sink:
            os.dup2(sink.fileno(), sys.stdout.fileno())
        return 141
    except KeyboardInterrupt:
        return 130
    except auth.SetupError as exc:
        return _error(str(exc), 3)
    except (WSGITimeoutError, EOFError):
        return _error("Setup did not finish. Run gdrive setup again.", 3)
    except webbrowser.Error:
        return _error(
            "No browser found. Use gdrive setup --ssh-port with an SSH tunnel.", 3
        )
    except (OAuth2Error, GoogleAuthError):
        return _error("Google authorization failed. Run gdrive login.", 3)
    except HttpError as exc:
        if exc.status_code == 401:
            return _error("Login expired. Run gdrive login.", 3)
        if exc.status_code == 403 and b"accessNotConfigured" in exc.content:
            return _error(
                "Enable the Drive API for your OAuth project, then run gdrive setup.", 3
            )
        return _error(f"Drive API {exc.status_code}: {_safe(exc.reason)}")
    except (RequestException, HttpLib2Error):
        return _error("Cannot reach Google. Check your connection and retry.")
    except (files.PathError, OSError, ValueError) as exc:
        return _error(_safe(str(exc)))


def _parse(argv: list[str] | None) -> argparse.Namespace:
    """Purpose: Define commands and reject invalid options before any API call.
    Input: Optional arguments.
    Output: Parsed command options.
    """
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="write machine-readable JSON",
    )
    parser = argparse.ArgumentParser(
        prog="gdrive",
        parents=[common],
        description="Google Drive from the shell. Start with gdrive setup.",
        epilog="Paths start at My Drive. Use id:FILE_ID to disambiguate names.",
    )
    parser.add_argument(
        "--version", action="version", version="gdrive " + version("gdrive")
    )
    commands = parser.add_subparsers(dest="cmd", required=True, metavar="COMMAND")

    def command(name: str, description: str) -> argparse.ArgumentParser:
        return commands.add_parser(
            name, help=description, description=description, parents=[common]
        )

    for name, help_text in (
        ("setup", "configure a desktop client and sign in through your browser"),
        ("login", "request a new Google Drive grant"),
    ):
        sub = command(name, help_text)
        sub.add_argument("--client", type=Path, help="import a desktop OAuth JSON file")
        sub.add_argument("--ssh-port", type=int, help="use a forwarded port on a VM")
        sub.add_argument("--account", help="require this Google email address")
    command("status", "check the signed-in Google account")
    for name, description in (
        ("ls", "list a folder, default /"),
        ("recent", "list recently modified items, default 10"),
        ("search", "find items by name across Drive"),
    ):
        sub = command(name, description)
        sub.add_argument(
            "-n",
            "--limit",
            type=int,
            default=10 if name == "recent" else None,
            help="maximum number of results",
        )
        if name == "ls":
            sub.add_argument("path", nargs="?", default="/", help="Drive folder")
        elif name == "search":
            sub.add_argument("term", help="literal text for Drive name contains")
    for name, description in (
        ("stat", "show metadata for a Drive item"),
        ("cat", "stream a file to stdout"),
        ("get", "download to a new local file, or - for stdout"),
        ("mkdir", "create a folder"),
        ("mv", "move or rename a Drive item"),
        ("trash", "move one item to the Drive trash"),
    ):
        sub = command(name, description)
        sub.add_argument("path", help="Drive path or id:FILE_ID")
        if name == "get":
            sub.add_argument("local", nargs="?", help="local path, directory, or -")
        if name == "mv":
            sub.add_argument("destination", help="new Drive path or folder ending in /")
    put = command("put", "upload a new file from a local path or stdin")
    put.add_argument("source", help="local filename or -")
    put.add_argument("destination", nargs="?", help="Drive path or folder ending in /")
    args = parser.parse_args(argv)
    if (
        getattr(args, "ssh_port", None) is not None
        and not 1024 <= args.ssh_port <= 65535
    ):
        parser.error("--ssh-port must be between 1024 and 65535")
    if getattr(args, "limit", None) is not None and args.limit < 1:
        parser.error("--limit must be positive")
    if (args.cmd == "cat" or getattr(args, "local", None) == "-") and getattr(
        args, "json", False
    ):
        parser.error("--json cannot be used with raw file output")
    return args


def _run(args: argparse.Namespace) -> None:
    """Purpose: Send one operation to the verified account.
    Input: Parsed options.
    Output: Raw bytes, JSON, or tab-separated fields.
    """
    as_json = getattr(args, "json", False)
    if args.cmd in ("setup", "login"):
        service, email = auth.setup(
            client=args.client,
            account=args.account,
            ssh_port=args.ssh_port,
            force=args.cmd == "login",
        )
    else:
        service, email = auth.connect()
    if args.cmd in ("setup", "login", "status"):
        print(json.dumps({"email": email, "scope": auth.SCOPE}) if as_json else email)
        return
    api = service.files()
    if args.cmd in ("ls", "recent", "search"):
        items = files.list_files(
            api,
            folder=getattr(args, "path", None),
            search=getattr(args, "term", None),
            limit=args.limit,
        )
        if as_json:
            print(json.dumps(list(items), ensure_ascii=False))
        else:
            for item in items:
                _row(item)
        return
    if args.cmd in ("cat", "get"):
        target = files.download(
            api, args.path, getattr(args, "local", "-"), stdout=sys.stdout.buffer
        )
        if target is not None:
            print(json.dumps({"path": str(target)}) if as_json else _safe(str(target)))
        return
    if args.cmd == "stat":
        item = files.resolve(api, args.path)
        if item["id"] == "root":
            item = api.get(fileId="root", fields=files.FIELDS).execute()
    elif args.cmd == "put":
        item = files.upload(api, args.source, args.destination, stdin=sys.stdin.buffer)
    elif args.cmd == "mkdir":
        item = files.mkdir(api, args.path)
    elif args.cmd == "mv":
        item = files.move(api, args.path, args.destination)
    else:
        assert args.cmd == "trash"
        item = files.trash(api, args.path)
    if as_json:
        print(json.dumps(item, ensure_ascii=False))
    elif args.cmd == "stat":
        for key, value in item.items():
            print(f"{key}\t{_safe(str(value))}")
    else:
        _row(item)


def _row(item: dict) -> None:
    kind = "dir" if item["mimeType"] == files.FOLDER else "file"
    print(
        item["id"],
        kind,
        item.get("size", "-"),
        item.get("modifiedTime", "-"),
        _safe(item["name"]),
        sep="\t",
    )


def _safe(text: str) -> str:
    # A remote name must not inject terminal commands or extra table rows.
    return "".join(c if c.isprintable() else ascii(c)[1:-1] for c in text)


def _error(message: str, code: int = 1) -> int:
    print(f"gdrive: {message}", file=sys.stderr)
    return code
