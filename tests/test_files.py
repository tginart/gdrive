"""Purpose: Test Drive file operations without access to private files.
Input: A Drive API client with a simulated HTTP transport.
Output: Checks on requests, output bytes and failure behavior.
"""

import io
import json
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from googleapiclient.discovery import build
from httplib2 import Response

from gdrive import auth, cli, files

FILE = {
    "name": "one.txt",
    "id": "1",
    "mimeType": "text/plain",
    "parents": ["folder"],
    "trashed": False,
    "size": "4",
}
DIR = {
    "name": "notes",
    "id": "folder",
    "mimeType": files.FOLDER,
    "parents": ["root-id"],
    "trashed": False,
}


def response(data: dict | bytes) -> tuple[Response, bytes]:
    content = data if isinstance(data, bytes) else json.dumps(data).encode()
    return Response({"status": "200", "content-length": str(len(content))}), content


class DriveTests(unittest.TestCase):
    """Purpose: Exercise the real API request builders with offline data.
    Input: A queue of HTTP responses for each test.
    Output: Assertions on how each command uses Drive.
    """

    def setUp(self) -> None:
        self.http = Mock(spec=["request"], request=Mock(spec=[]))
        self.service = build("drive", "v3", http=self.http, cache_discovery=False)
        self.files = self.service.files()

    def reply(self, *items: dict | bytes) -> None:
        self.http.request.side_effect = [response(item) for item in items]

    def query(self, index: int) -> dict:
        url = self.http.request.call_args_list[index].args[0]
        return parse_qs(urlsplit(url).query)

    def test_pagination_across_empty_page_and_literal_query(self) -> None:
        self.reply(
            {"files": [], "nextPageToken": "p2"},
            {"files": [FILE], "nextPageToken": "p3"},
        )
        result = list(files.list_files(self.files, search="a'b\\c", limit=1))
        self.assertEqual(result, [FILE])
        self.assertEqual(self.query(1)["pageToken"], ["p2"])
        self.assertEqual(
            self.query(0)["q"], [r"trashed = false and name contains 'a\'b\\c'"]
        )

    def test_nested_paths_and_ambiguous_names(self) -> None:
        self.reply({"files": [DIR]}, {"files": [FILE]})
        self.assertEqual(files.resolve(self.files, "/notes/one.txt"), FILE)
        self.assertIn("'folder' in parents", self.query(1)["q"][0])
        self.reply({"files": [FILE, FILE]})
        with self.assertRaisesRegex(files.PathError, "Ambiguous"):
            files.trash(self.files, "one.txt")
        self.assertEqual(self.http.request.call_count, 3)

    def test_create_folder_and_reject_duplicate_upload(self) -> None:
        self.reply({}, DIR, {"files": [DIR]})
        self.assertEqual(files.mkdir(self.files, "notes"), DIR)
        body = json.loads(self.http.request.call_args_list[1].kwargs["body"])
        self.assertEqual(body["parents"], ["root"])
        self.assertEqual(body["mimeType"], files.FOLDER)
        with self.assertRaisesRegex(files.PathError, "already exists"):
            files.upload(self.files, "-", "notes", stdin=io.BytesIO(b"x"))

    def test_stdin_upload(self) -> None:
        self.reply({"files": [DIR]}, {}, FILE)
        files.upload(self.files, "-", "notes/one.txt", stdin=io.BytesIO(b"data"))
        body = self.http.request.call_args.kwargs["body"]
        self.assertIn(b"data", body)
        self.assertIn(b'"parents": ["folder"]', body)

    def test_download_is_exclusive_and_streams_binary(self) -> None:
        content = b"\x00\xfftest"
        self.reply(FILE, content, FILE, FILE, content)
        out = io.BytesIO()
        with TemporaryDirectory() as directory:
            result = files.download(self.files, "id:1", directory, stdout=out)
            self.assertEqual(result, Path(directory) / "one.txt")
            self.assertEqual(result.read_bytes(), content)
            with self.assertRaisesRegex(files.PathError, "already exists"):
                files.download(self.files, "id:1", directory, stdout=out)
            self.assertEqual(out.getvalue(), b"")
        files.download(self.files, "id:1", "-", stdout=out)
        self.assertEqual(out.getvalue(), content)

    def test_unsafe_remote_name_and_doc_export(self) -> None:
        doc = dict(FILE, mimeType="application/vnd.google-apps.document")
        self.reply(dict(FILE, name="../bad"), doc, b"Hello")
        out = io.BytesIO()
        with self.assertRaisesRegex(files.PathError, "explicit local filename"):
            files.download(self.files, "id:1", None, stdout=out)
        files.download(self.files, "id:1", "-", stdout=out)
        self.assertEqual(out.getvalue(), b"Hello")
        self.assertEqual(self.query(-1)["mimeType"], ["text/plain"])

    def test_move_and_trash_preserve_root(self) -> None:
        self.reply(FILE, {}, {"id": "root-id"}, FILE, FILE, dict(FILE, trashed=True))
        files.move(self.files, "id:1", "/new.txt")
        self.assertEqual(self.query(-1)["addParents"], ["root-id"])
        self.assertEqual(self.query(-1)["removeParents"], ["folder"])
        files.trash(self.files, "id:1")
        self.assertEqual(
            json.loads(self.http.request.call_args.kwargs["body"]), {"trashed": True}
        )
        with self.assertRaises(files.PathError):
            files.trash(self.files, "/")

    def test_pipe_friendly_stdout(self) -> None:
        item = dict(FILE, name="one\nrow\t\x1b[1m")
        self.reply({"files": [item]}, {"files": [item]}, {"files": [item]})
        with patch.object(
            auth, "connect", return_value=(self.service, "test@example.org")
        ):
            for args in (["ls", "--json"], ["--json", "recent"]):
                with redirect_stdout(io.StringIO()) as output:
                    self.assertEqual(cli.main(args), 0)
                self.assertEqual(json.loads(output.getvalue()), [item])
            with redirect_stdout(io.StringIO()) as output:
                self.assertEqual(cli.main(["ls"]), 0)
            self.assertNotIn("\x1b", output.getvalue())
            self.assertEqual(output.getvalue().count("\n"), 1)
            self.assertEqual(len(output.getvalue().split("\t")), 5)

    def test_bad_flags_do_not_contact_google(self) -> None:
        with patch.object(auth, "connect") as connect, redirect_stderr(io.StringIO()):
            for args in (
                ["recent", "-n", "0"],
                ["cat", "foo", "--json"],
                ["setup", "--ssh-port", "1"],
            ):
                with self.assertRaises(SystemExit) as error:
                    cli.main(args)
                self.assertEqual(error.exception.code, 2)
            connect.assert_not_called()
