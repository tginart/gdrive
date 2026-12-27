# gdrive

List, search, upload, and download Google Drive files from a macOS or Linux
shell. Use paths for everyday work, IDs for duplicate names, and pipes or JSON
for scripts.

## Quick start

Install with [uv](https://docs.astral.sh/uv/) and Git. The CLI requires
Python 3.10 or newer.

```sh
uv tool install git+https://github.com/tginart/gdrive.git
gdrive setup
gdrive ls /
gdrive recent --json -n 5
```

If your shell can't find `gdrive`, run `uv tool update-shell` and open a new
terminal. To update, repeat the install command with `--reinstall`.

**You control the Google connection.** Each user creates their own OAuth
client. The CLI talks directly to Google and stores credentials on your
machine. It leaves `gcloud` and Application Default Credentials alone.
The [Drive scope](https://developers.google.com/workspace/drive/api/guides/api-specific-auth)
permits reading, creating, editing, and deleting all your Drive files.

## Browser setup

Run `gdrive setup` from a terminal. It verifies an existing grant if available.
With an installed desktop client, it goes straight to Google sign-in.
On a fresh machine it guides you through three browser steps.

1. Create a **Desktop app** in [Google Personal mode](https://console.cloud.google.com/auth/overview/personal?clientType=desktop).
   Review Google's policy, accept if you agree, and click **Download JSON**.
   Press Enter in the terminal to detect one new `client_secret_*.json` file
   in `~/Downloads`, or enter the full path.
2. On the project's Google Drive API page, click **Enable** if needed.
   Wait for Google to confirm, then press Enter in the terminal.
3. Sign in and review Google's consent screen. On success the CLI prints
   your account email. Run `gdrive status` to check it later. To require
   a specific account, use `gdrive setup --account you@example.com`.

The CLI stores `client.json` and `token.json` with owner-only permissions in
`~/.config/personal-drive-api/` (or `$XDG_CONFIG_HOME/personal-drive-api/`).
Keep these files private, including the original download. You can remove the
downloaded copy once setup succeeds. Run `gdrive login` for a new grant.
To revoke access, use [Google Account connections](https://myaccount.google.com/connections).

### Another computer or a private VM

To reuse a client with Drive already enabled, transfer only `client.json`
over a secure connection. On another desktop, run
`gdrive setup --client /path/to/client.json`. Each machine gets its own token.
Never copy `token.json` between machines.

For a VM without a browser, install the CLI there and start a tunnel from
your local machine. Substitute the VM's SSH address for `user@host`.

```sh
ssh user@host 'umask 077 && mkdir -p ~/.config/personal-drive-api'
scp -p ~/.config/personal-drive-api/client.json user@host:.config/personal-drive-api/
ssh -L 127.0.0.1:8765:127.0.0.1:8765 user@host
```

In that SSH session, run `gdrive setup --ssh-port 8765`. Open the printed
Google link on your local machine and leave the tunnel up until the CLI confirms the
account. The callback listens only on the loopback interface.

## Work with files

Drive paths start at **My Drive**. `notes/todo.txt` and `/notes/todo.txt`
mean the same thing. Quote names with spaces. Use `id:FILE_ID` from a listing
when names collide or contain a slash. Use a trailing slash for a destination
folder and an exact path to choose a new name.

```sh
gdrive ls "/Project notes"
gdrive search "Budget" -n 20
gdrive stat id:FILE_ID
gdrive mkdir /inbox
gdrive put ./report.pdf /inbox/
printf 'hello\n' | gdrive put - /inbox/hello.txt
gdrive cat /inbox/hello.txt | wc -c
gdrive get /inbox/report.pdf ./local-copy.pdf
gdrive mv /inbox/hello.txt /inbox/message.txt
gdrive trash /inbox/message.txt
```

- `ls` lists one folder. `recent` defaults to ten results. `search` uses
  [Drive name matching](https://developers.google.com/workspace/drive/api/guides/ref-search-terms)
  across accessible files. All three omit trash and accept `-n COUNT`.
- `get FILE` saves to the current directory. `get FILE -` and `cat FILE`
  send bytes to stdout. Google Docs export as text, Sheets as CSV (first
  sheet), Slides as PDF, and Drawings as PNG.
- `put`, `mkdir`, and `mv` check for existing names. Drive allows duplicates,
  so concurrent writers can still create them. Downloads never replace files.
  The CLI spools stdin to a temporary file for upload.
- `trash` moves one item to trash, including its contents if it is a folder.
  There is no permanent delete command.

## Scripts

Lists and mutations print tab-separated ID, kind, size in bytes, modification
time, and name. Use `--json` before or after a command for exact metadata,
including control characters in names. Raw byte output excludes JSON.
Prompts and errors go to stderr.

```sh
gdrive recent --json | jq -r '.[].name'
gdrive ls --json | jq -r '.[] | select(.size != null) | .id'
```

Exit codes are 0 for success, 1 for an operation error, 2 for invalid arguments,
3 for setup or authentication errors, 130 for interruption, and 141 for a
closed pipe. File commands never start an interactive login.

## Development

```sh
git clone https://github.com/tginart/gdrive.git
cd gdrive
uv sync --locked
uv run --locked python -m unittest discover -s tests -v
```

Tests use simulated Google responses and temporary credential directories.

## License

[MIT](LICENSE) © 2026 tginart
