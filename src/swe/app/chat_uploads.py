# -*- coding: utf-8 -*-
"""Storage for Console attachments with user-visible filenames."""

from __future__ import annotations

import errno
import fcntl
import os
import re
import shutil
import tempfile
import unicodedata
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator
from uuid import uuid4

CHAT_UPLOADS_DIR = "chat-uploads"
LEGACY_CHAT_UPLOAD_LOCK = ".lock"
_UPLOAD_ID = re.compile(r"[a-f0-9]{32}")


class InvalidChatUploadName(ValueError):
    """The supplied or numbered filename cannot be stored."""


def validate_chat_upload_name(name: str) -> None:
    if (
        not name
        or name in {".", ".."}
        or "/" in name
        or "\\" in name
        or any(unicodedata.category(char) == "Cc" for char in name)
    ):
        raise InvalidChatUploadName("Invalid attachment filename")


def iter_chat_uploads(media_dir: Path) -> Iterator[Path]:
    """Yield published regular files in this media directory."""
    root = media_dir / CHAT_UPLOADS_DIR
    if root.is_symlink() or not root.is_dir():
        return
    for upload in root.iterdir():
        if not _UPLOAD_ID.fullmatch(upload.name) or upload.is_symlink():
            continue
        try:
            for path in upload.iterdir():
                if not path.is_symlink() and path.is_file():
                    yield path
        except (FileNotFoundError, NotADirectoryError):
            continue


def iter_other_media_paths(media_dir: Path) -> Iterator[Path]:
    """Walk media while excluding files handled by attachment discovery."""
    uploads_root = media_dir / CHAT_UPLOADS_DIR
    for directory, subdirs, files in os.walk(media_dir):
        parent = Path(directory)
        if parent == uploads_root:
            subdirs[:] = [
                name for name in subdirs if not name.startswith(".upload-")
            ]
            files = [name for name in files if name != LEGACY_CHAT_UPLOAD_LOCK]
        if parent.parent == uploads_root and _UPLOAD_ID.fullmatch(parent.name):
            files = [name for name in files if (parent / name).is_symlink()]
        yield from (parent / name for name in files)


def _prepare_root(media_dir: Path) -> Path:
    root = media_dir / CHAT_UPLOADS_DIR
    root.mkdir(parents=True, exist_ok=True)
    if root.is_symlink():
        raise ValueError("Invalid attachment storage directory")
    return root


@contextmanager
def _upload_lock(directory: Path, name: str) -> Iterator[None]:
    directory_fd = os.open(
        directory,
        os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
    )
    try:
        flags = os.O_NOFOLLOW | os.O_RDWR
        try:
            lock_fd = os.open(
                name,
                flags | os.O_CREAT | os.O_EXCL,
                0o600,
                dir_fd=directory_fd,
            )
        except FileExistsError:
            lock_fd = os.open(name, flags, dir_fd=directory_fd)
    finally:
        os.close(directory_fd)
    with os.fdopen(lock_fd, "rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _publish_upload(
    root: Path,
    upload_id: str,
    name: str,
    data: bytes,
) -> Path:
    target = root / upload_id
    with tempfile.TemporaryDirectory(prefix=".upload-", dir=root) as temporary:
        payload = Path(temporary) / "payload"
        payload.mkdir()
        with (payload / name).open("xb") as stream:
            stream.write(data)
        payload.rename(target)
    return target / name


def save_chat_upload(
    data: bytes,
    *,
    media_dir: Path,
    workspace_dir: Path | None,
    filename: str,
) -> Path:
    media_dir = media_dir.resolve()
    canonical_media = media_dir
    if workspace_dir is not None:
        workspace_dir = workspace_dir.resolve()
        canonical_media = (workspace_dir / "media").resolve()
        canonical_media.relative_to(workspace_dir)

    # File Manager hides governance from the working and upload roots.
    lock_dir = (
        workspace_dir / "governance" if workspace_dir else canonical_media
    )
    lock_dir.mkdir(parents=True, exist_ok=True)
    with _upload_lock(lock_dir, ".chat-uploads.lock"):
        root = _prepare_root(canonical_media)
        mirror = (
            _prepare_root(media_dir) if media_dir != canonical_media else None
        )
        # Share the legacy lock with workers still serving during a rollout.
        with _upload_lock(root, LEGACY_CHAT_UPLOAD_LOCK):
            return _save_locked_upload(
                data,
                canonical_media,
                root,
                mirror,
                filename,
            )


def _save_locked_upload(
    data: bytes,
    canonical_media: Path,
    root: Path,
    mirror: Path | None,
    filename: str,
) -> Path:
    occupied = {path.name for path in iter_chat_uploads(canonical_media)}
    name = filename
    stem, extension = os.path.splitext(filename)
    number = 1
    while name in occupied:
        name = f"{stem}（{number}）{extension}"
        number += 1
    if any(
        len(os.fsencode(name)) > os.pathconf(directory, "PC_NAME_MAX")
        for directory in (root, mirror)
        if directory is not None
    ):
        raise InvalidChatUploadName("Attachment filename is too long")

    upload_id = uuid4().hex
    mirror_path = None
    try:
        if mirror is not None:
            mirror_path = _publish_upload(mirror, upload_id, name, data)
        return _publish_upload(root, upload_id, name, data)
    except OSError as exc:
        if mirror_path is not None:
            shutil.rmtree(mirror_path.parent)
        if exc.errno == errno.ENAMETOOLONG:
            raise InvalidChatUploadName(
                "Attachment filename is too long",
            ) from exc
        raise
