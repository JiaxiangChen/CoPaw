# -*- coding: utf-8 -*-
from __future__ import annotations

import asyncio
import threading

import pytest

from swe.app import chat_uploads
from swe.app.file_manager import FileManagerService
from swe.app.file_manager_execution import run_file_manager_mutation


@pytest.mark.asyncio
async def test_upload_slots_are_independent_and_survive_cancellation(
    tmp_path,
    monkeypatch,
):
    loop = asyncio.get_running_loop()
    started_a = asyncio.Event()
    started_b_and_c = asyncio.Event()
    release = threading.Event()
    running = set()
    event_loop_thread = threading.get_ident()
    resolve = chat_uploads._resolve_upload_directories
    save = chat_uploads._save_chat_upload

    def resolve_in_worker(media_dir, workspace_dir):
        assert threading.get_ident() != event_loop_thread
        return resolve(media_dir, workspace_dir)

    monkeypatch.setattr(
        chat_uploads,
        "_resolve_upload_directories",
        resolve_in_worker,
    )

    def record_start(workspace, payload):
        running.add((workspace, payload))
        if workspace == "a":
            started_a.set()
        if {name for name, _ in running} >= {"b", "c"}:
            started_b_and_c.set()

    def pause_save(data, canonical_media, media_dir, filename):
        loop.call_soon_threadsafe(
            record_start,
            canonical_media.parent.name,
            data,
        )
        assert release.wait(10)
        if data == b"error":
            raise OSError("simulated write failure")
        return save(data, canonical_media, media_dir, filename)

    monkeypatch.setattr(chat_uploads, "_save_chat_upload", pause_save)

    def upload(workspace, data):
        root = tmp_path / workspace
        return asyncio.create_task(
            chat_uploads.save_chat_upload(
                data,
                media_dir=root / "media",
                workspace_dir=root,
                filename="report.pdf",
            ),
        )

    first = upload("a", b"first")
    tasks = [first]
    try:
        await asyncio.wait_for(started_a.wait(), 3)
        queued = upload("a", b"discarded")
        second = upload("a", b"second")
        tasks.extend(
            (queued, second, upload("b", b"error"), upload("c", b"third")),
        )
        await asyncio.wait_for(started_b_and_c.wait(), 3)
        queued.cancel()
        with pytest.raises(asyncio.CancelledError):
            await queued

        first.cancel()
        assert await asyncio.wait_for(
            run_file_manager_mutation(lambda: True),
            3,
        )
        assert not first.done()
        assert running == {("a", b"first"), ("b", b"error"), ("c", b"third")}
    finally:
        release.set()
        results = await asyncio.wait_for(
            asyncio.gather(*tasks, return_exceptions=True),
            5,
        )

    assert isinstance(results[0], asyncio.CancelledError)
    assert isinstance(results[3], OSError)
    assert results[2].name == "report（1）.pdf"
    assert results[2].read_bytes() == b"second"
    assert results[4].name == "report.pdf"
    assert await upload("b", b"retry")
    assert not list(tmp_path.rglob("*.lock"))
    assert not list(tmp_path.rglob(".lock"))

    service = FileManagerService(tmp_path / "a", cursor_secret=b"test")
    service.delete_directory("upload", "chat-uploads")
    assert not (tmp_path / "a" / "media" / "chat-uploads").exists()
