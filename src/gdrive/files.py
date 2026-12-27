"""Purpose: Use Drive paths and IDs for Unix file commands.
Input: A Google Drive files resource, remote names, and local streams.
Output: File metadata or the requested bytes.
"""

import mimetypes
import os
import shutil
from collections.abc import Iterator
from pathlib import Path
from tempfile import NamedTemporaryFile, TemporaryFile
from typing import BinaryIO

from googleapiclient.discovery import Resource
from googleapiclient.http import HttpRequest, MediaIoBaseDownload, MediaIoBaseUpload

FOLDER = "application/vnd.google-apps.folder"
FIELDS = "id,name,mimeType,size,modifiedTime,webViewLink,parents,trashed"
CHUNK_BYTES = 8 * 1024 * 1024
EXPORTS = {
    "application/vnd.google-apps.document": ("text/plain", ".txt"),
    "application/vnd.google-apps.spreadsheet": ("text/csv", ".csv"),
    "application/vnd.google-apps.presentation": ("application/pdf", ".pdf"),
    "application/vnd.google-apps.drawing": ("image/png", ".png"),
}


class PathError(Exception):
    """The requested Drive path cannot identify a single usable file."""


def list_files(
    files: Resource,
    *,
    folder: str | None = None,
    search: str | None = None,
    limit: int | None = None,
) -> Iterator[dict]:
    """Purpose: List one directory or search across Drive.
    Input: Optional directory, literal name filter, and result limit.
    Output: A stream of metadata in name or recent order.
    """
    query = "trashed = false"
    if folder is not None:
        parent = resolve(files, folder, directory=True)
        query += f" and {_quote(parent['id'])} in parents"
    if search is not None:
        query += f" and name contains {_quote(search)}"
    order = "folder,name_natural" if folder is not None else "modifiedTime desc"
    yield from _pages(files, query, order=order, limit=limit)


def resolve(files: Resource, path: str, *, directory: bool = False) -> dict:
    """Purpose: Resolve a path without a guess when Drive has duplicate names.
    Input: A My Drive path or id:FILE_ID. An optional directory constraint.
    Output: The unique file metadata.
    """
    if not path:
        raise PathError("Empty path.")
    if path.startswith("id:"):
        if not path[3:]:
            raise PathError("Expected id:FILE_ID.")
        item = files.get(
            fileId=path[3:], fields=FIELDS, supportsAllDrives=True
        ).execute()
        if item["trashed"]:
            raise PathError("That item is in the trash.")
    else:
        item = {"name": "/", "id": "root", "mimeType": FOLDER}
        for name in path.split("/"):
            if name in ("", "."):
                continue
            if name == "..":
                raise PathError("Use a path from My Drive instead of '..'.")
            _require_folder(item)
            item = _child(files, item["id"], name)
            if item is None:
                raise PathError(f"Drive path does not exist: {path!r}")
    if directory or path.endswith("/"):
        _require_folder(item)
    return item


def mkdir(files: Resource, path: str) -> dict:
    name, parent = _target(files, path.rstrip("/"))
    return files.create(
        body={"name": name, "parents": [parent], "mimeType": FOLDER},
        fields=FIELDS,
        supportsAllDrives=True,
    ).execute()


def upload(
    files: Resource, source: str, destination: str | None, *, stdin: BinaryIO
) -> dict:
    """Purpose: Upload a file without a silent replacement.
    Input: A local path or '-' for stdin and an optional Drive path.
    Output: New file metadata.
    Note: Resumable uploads need a seekable stream. Spool pipes to disk.
    """
    if source == "-" and (not destination or destination.endswith("/")):
        raise PathError("Supply a destination filename for stdin.")
    if not destination or destination.endswith("/"):
        destination = (destination or "") + Path(source).name
    name, parent = _target(files, destination)
    mime = mimetypes.guess_type(name)[0] or "application/octet-stream"
    with TemporaryFile() if source == "-" else open(source, "rb") as stream:
        if source == "-":
            shutil.copyfileobj(stdin, stream)
            stream.seek(0)
        size = os.fstat(stream.fileno()).st_size
        media = MediaIoBaseUpload(
            stream, mimetype=mime, chunksize=CHUNK_BYTES, resumable=size > CHUNK_BYTES
        )
        return files.create(
            body={"name": name, "parents": [parent]},
            media_body=media,
            fields=FIELDS,
            supportsAllDrives=True,
        ).execute()


def download(
    files: Resource, path: str, destination: str | None, *, stdout: BinaryIO
) -> Path | None:
    """Purpose: Send a Drive file to stdout or a new local file.
    Input: A remote reference, optional local path, and byte stream.
    Output: The local path, or None for stdout.
    Note: Publish a completed download only if the destination is free.
    """
    item = resolve(files, path)
    if item["mimeType"] == FOLDER:
        raise PathError("Cannot download a folder. Use gdrive ls.")
    export = EXPORTS.get(item["mimeType"])
    if export:
        request = files.export_media(fileId=item["id"], mimeType=export[0])
    else:
        request = files.get_media(fileId=item["id"], supportsAllDrives=True)
    if destination == "-":
        _write(request, stdout)
        return None
    if destination is None or Path(destination).is_dir():
        name = item["name"] + (export[1] if export else "")
        if "/" in name or name in {"", ".", ".."} or "\x00" in name:
            raise PathError("Supply an explicit local filename.")
        target = Path(destination or ".") / name
    else:
        target = Path(destination)
    if target.exists() or target.is_symlink():
        raise PathError(f"Local file already exists: {target!s}")
    with NamedTemporaryFile(dir=target.parent) as temp:
        _write(request, temp)
        temp.flush()
        os.link(temp.name, target)
    return target


def move(files: Resource, source: str, destination: str) -> dict:
    """Purpose: Rename or move one item without a silent replacement.
    Input: The source reference and an exact destination path.
    Output: The updated metadata.
    """
    item = _movable(files, source)
    if destination.endswith("/"):
        if "/" in item["name"]:
            raise PathError("Supply a destination filename without a slash.")
        destination += item["name"]
    name, parent = _target(files, destination)
    parents = item.get("parents", [])
    # The parents field uses the real folder ID even for the "root" alias.
    if parent == "root":
        parent = files.get(fileId="root", fields="id").execute()["id"]
    changes = {}
    if parent not in parents:
        changes["addParents"] = parent
        if parents:
            changes["removeParents"] = ",".join(parents)
    return files.update(
        fileId=item["id"],
        body={"name": name},
        fields=FIELDS,
        supportsAllDrives=True,
        **changes,
    ).execute()


def trash(files: Resource, path: str) -> dict:
    item = _movable(files, path)
    return files.update(
        fileId=item["id"], body={"trashed": True}, fields=FIELDS, supportsAllDrives=True
    ).execute()


def _pages(
    files: Resource, query: str, *, order: str, limit: int | None
) -> Iterator[dict]:
    """Purpose: Honor result limits even when Drive returns short or empty pages.
    Input: A literal Drive query, sort order, and optional limit.
    Output: Each matching entry once.
    """
    token = None
    while True:
        page = files.list(
            q=query,
            spaces="drive",
            orderBy=order,
            pageSize=min(1000, limit or 1000),
            pageToken=token,
            fields=f"nextPageToken,files({FIELDS})",
        ).execute()
        for item in page.get("files", []):
            yield item
            if limit is not None:
                limit -= 1
                if limit == 0:
                    return
        token = page.get("nextPageToken")
        if not token:
            return


def _target(files: Resource, path: str) -> tuple[str, str]:
    """Purpose: Check the parent folder and avoid duplicate names.
    Input: The exact destination path.
    Output: A new name and the ID of its parent.
    """
    folder, _, name = path.rpartition("/")
    if name in ("", ".", "..") or path.startswith("id:") and not folder:
        raise PathError("Supply a destination path with a filename.")
    parent = resolve(files, folder or "/", directory=True)["id"]
    if _child(files, parent, name) is not None:
        raise PathError(f"Drive destination already exists: {path!r}")
    return name, parent


def _child(files: Resource, parent: str, name: str) -> dict | None:
    query = f"trashed = false and {_quote(parent)} in parents and name = {_quote(name)}"
    matches = list(_pages(files, query, order="name", limit=2))
    if len(matches) > 1:
        raise PathError(f"Ambiguous name {name!r}. Use id:FILE_ID from gdrive ls.")
    return matches[0] if matches else None


def _movable(files: Resource, path: str) -> dict:
    item = resolve(files, path)
    if item["id"] == "root" or not item.get("parents"):
        raise PathError("Cannot move or trash the root or an item without a parent.")
    return item


def _require_folder(item: dict) -> None:
    if item["mimeType"] != FOLDER:
        raise PathError(f"Not a directory: {item['name']!r}")


def _quote(value: str) -> str:
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def _write(request: HttpRequest, stream: BinaryIO) -> None:
    download = MediaIoBaseDownload(stream, request, chunksize=CHUNK_BYTES)
    done = False
    while not done:
        _, done = download.next_chunk(num_retries=3)
