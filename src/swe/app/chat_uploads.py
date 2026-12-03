# -*- coding: utf-8 -*-
"""Storage for Console attachments with user-visible filenames."""

from __future__ import annotations

import asyncio
import errno
import hmac
import json
import os
import re
import shutil
import stat
import tempfile
import unicodedata
from functools import partial
from pathlib import Path
from typing import Iterator
from uuid import uuid4
from weakref import WeakValueDictionary

import anyio

from .file_manager_execution import run_file_manager_read

CHAT_UPLOADS_DIR = "chat-uploads"
LEGACY_CHAT_UPLOAD_LOCK = ".lock"
_UPLOAD_ID = re.compile(r"[a-f0-9]{32}")
_UPLOAD_LIMITERS: WeakValueDictionary[Path, anyio.CapacityLimiter] = (
    WeakValueDictionary()
)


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
            subdirs[:] = [name for name in subdirs if name != ".upload-owner"]
            files = [name for name in files if (parent / name).is_symlink()]
        yield from (parent / name for name in files)


def _prepare_root(media_dir: Path) -> Path:
    root = media_dir / CHAT_UPLOADS_DIR
    root.mkdir(parents=True, exist_ok=True)
    if root.is_symlink():
        raise ValueError("Invalid attachment storage directory")
    return root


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


async def save_chat_upload(
    data: bytes,
    *,
    media_dir: Path,
    workspace_dir: Path | None,
    filename: str,
) -> Path:
    canonical_media, media_dir = await run_file_manager_read(
        _resolve_upload_directories,
        media_dir,
        workspace_dir,
    )

    limiter = _UPLOAD_LIMITERS.get(canonical_media)
    if limiter is None:
        limiter = anyio.CapacityLimiter(1)
        _UPLOAD_LIMITERS[canonical_media] = limiter

    save = partial(
        _save_chat_upload,
        data,
        canonical_media,
        media_dir,
        filename,
    )
    task = asyncio.create_task(anyio.to_thread.run_sync(save, limiter=limiter))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        # A queued upload can be cancelled. A running save must keep its slot
        # until the thread finishes, even when the request task is cancelled.
        if task not in limiter.statistics().borrowers:
            task.cancel()
        with anyio.CancelScope(shield=True):
            completion = asyncio.gather(task, return_exceptions=True)
            while not completion.done():
                try:
                    await asyncio.shield(completion)
                except asyncio.CancelledError:
                    continue
        raise


def _resolve_upload_directories(
    media_dir: Path,
    workspace_dir: Path | None,
) -> tuple[Path, Path]:
    media_dir = media_dir.resolve()
    canonical_media = media_dir
    if workspace_dir is not None:
        workspace_dir = workspace_dir.resolve()
        canonical_media = (workspace_dir / "media").resolve()
        canonical_media.relative_to(workspace_dir)
    return canonical_media, media_dir


def _save_chat_upload(
    data: bytes,
    canonical_media: Path,
    media_dir: Path,
    filename: str,
) -> Path:
    root = _prepare_root(canonical_media)
    mirror = _prepare_root(media_dir) if media_dir != canonical_media else None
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


def _upload_owner_mac(owner: dict) -> str:
    from ..agents.memory.conversation_archive import (
        _load_or_create_cursor_secret,
    )

    payload = json.dumps(owner, sort_keys=True, separators=(",", ":")).encode()
    return hmac.digest(
        _load_or_create_cursor_secret(),
        b"swe-chat-upload-owner-v1\x00" + payload,
        "sha256",
    ).hex()


def sign_upload_owner(path: Path, workspace, user_id: str) -> None:
    """Record an authenticated uploader for a newly published attachment."""
    from .conversation_storage.runtime import resolved_scope
    from ..observability.identity import service_unit_id

    scope = resolved_scope(workspace, service_unit_id=service_unit_id())
    event = {
        "kind": "chat_upload_owner",
        "workspace": str(Path(workspace.workspace_dir).resolve()),
        "service_unit": scope.service_unit_id,
        "source": scope.source_id,
        "tenant": scope.tenant_id,
        "agent": scope.agent_id,
        "user": user_id,
        "path": str(path.resolve()),
    }
    record = {"owner": event, "mac": _upload_owner_mac(event)}
    owner_dir = path.parent / ".upload-owner"
    owner_dir.mkdir(mode=0o700)
    marker = owner_dir / "record.json"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(
        os.open(marker, flags, 0o600),
        "w",
        encoding="utf-8",
    ) as stream:
        json.dump(record, stream)


def read_owned_upload(path: Path, workspace, user_id: str) -> bytes | None:
    """Read an upload only after verifying its signed uploader association."""
    from .conversation_storage.runtime import resolved_scope
    from ..observability.identity import service_unit_id

    descriptors = []
    try:
        workspace_dir = Path(workspace.workspace_dir).resolve()
        path = Path(os.path.abspath(path))
        relative = path.relative_to(workspace_dir / "media" / CHAT_UPLOADS_DIR)
        if len(relative.parts) != 2 or not _UPLOAD_ID.fullmatch(
            relative.parts[0],
        ):
            return None
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | os.O_DIRECTORY
        directory = os.open(workspace_dir, flags)
        descriptors.append(directory)
        for part in ("media", CHAT_UPLOADS_DIR, relative.parts[0]):
            directory = os.open(part, flags, dir_fd=directory)
            descriptors.append(directory)
        owner_dir = os.open(".upload-owner", flags, dir_fd=directory)
        descriptors.append(owner_dir)
        marker = os.open(
            "record.json",
            os.O_RDONLY | os.O_NOFOLLOW,
            dir_fd=owner_dir,
        )
        with os.fdopen(marker, encoding="utf-8") as stream:
            record = json.load(stream)
        scope = resolved_scope(workspace, service_unit_id=service_unit_id())
        expected_owner = {
            "kind": "chat_upload_owner",
            "workspace": str(workspace_dir),
            "service_unit": scope.service_unit_id,
            "source": scope.source_id,
            "tenant": scope.tenant_id,
            "agent": scope.agent_id,
            "user": user_id,
            "path": str(path),
        }
        if (
            not isinstance(record, dict)
            or record.get("owner") != expected_owner
            or not isinstance(record.get("mac"), str)
            or not hmac.compare_digest(
                record["mac"],
                _upload_owner_mac(expected_owner),
            )
        ):
            return None
        fd = os.open(
            relative.parts[1],
            os.O_RDONLY | os.O_NOFOLLOW,
            dir_fd=directory,
        )
        with os.fdopen(fd, "rb") as stream:
            metadata = os.fstat(stream.fileno())
            if (
                not stat.S_ISREG(metadata.st_mode)
                or metadata.st_size > 10 * 1024 * 1024
            ):
                return None
            return stream.read(10 * 1024 * 1024 + 1)
    except (OSError, ValueError, TypeError, AttributeError):
        return None
    finally:
        for descriptor in reversed(descriptors):
            os.close(descriptor)
