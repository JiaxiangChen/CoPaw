# -*- coding: utf-8 -*-
"""Shared tenant admission and persistent workspace reset state."""

import asyncio
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
from uuid import uuid4

from .bootstrap_lock import fcntl
from .bootstrap_state import TenantBootstrapUnavailable, write_bootstrap_json


class TenantWorkspaceBusy(RuntimeError):
    """The tenant has active work or another reset owns its scope."""


@dataclass(frozen=True)
class TenantResetAdmission:
    """Keep admission state outside the directory being deleted."""

    base_dir: Path

    def scope(self, tenant_id: str) -> "WorkspaceAdmission":
        key = sha256(tenant_id.encode()).hexdigest()
        return WorkspaceAdmission(self.base_dir / ".workspace-reset" / key)


@dataclass(frozen=True)
class WorkspaceAdmission:
    path: Path

    @contextmanager
    def _lock(self, *, exclusive: bool):
        if fcntl is None:
            raise TenantBootstrapUnavailable(
                "workspace admission requires flock",
            )
        try:
            self.path.parent.mkdir(exist_ok=True)
            handle = self.path.with_suffix(".lock").open("a+b")
        except OSError as exc:
            raise TenantBootstrapUnavailable(
                "workspace admission unavailable",
            ) from exc
        with handle:
            mode = fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH
            try:
                fcntl.flock(handle, mode | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                if exclusive:
                    raise TenantWorkspaceBusy() from exc
                raise TenantBootstrapUnavailable(
                    "workspace reset in progress",
                ) from exc
            except OSError as exc:
                raise TenantBootstrapUnavailable(
                    "workspace admission unavailable",
                ) from exc
            yield

    @contextmanager
    def work(self, *, expected_generation: str | None = None):
        with self._lock(exclusive=False):
            try:
                state = json.loads(self.path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                generation = ""
            except (OSError, ValueError) as exc:
                raise TenantBootstrapUnavailable(
                    "workspace reset state unavailable",
                ) from exc
            else:
                if not isinstance(state, dict) or not isinstance(
                    state.get("generation"),
                    str,
                ):
                    raise TenantBootstrapUnavailable(
                        "workspace reset requires operations retry",
                    )
                generation = state["generation"]
            if (
                expected_generation is not None
                and expected_generation != generation
            ):
                raise TenantBootstrapUnavailable(
                    "workspace runtime was replaced",
                )
            yield generation

    @contextmanager
    def reset(self):
        with self._lock(exclusive=True):
            yield

    def mark_reset_started(self):
        write_bootstrap_json(self.path, {"generation": None})

    def mark_reset_complete(self):
        write_bootstrap_json(self.path, {"generation": uuid4().hex})


@dataclass(frozen=True)
class WorkspaceRuntimeAdmission:
    """Bind a background operation to the lifetime of its workspace."""

    scope: WorkspaceAdmission
    generation: str

    def work(self):
        return self.scope.work(expected_generation=self.generation)

    def create_task(self, operation, *, name=None):
        return admitted_task(self, operation, name=name)


def admitted_task(runtime, operation, *, name=None):
    """Acquire before scheduling and release even if cancelled before start."""
    lease = runtime.work() if runtime is not None else nullcontext()
    lease.__enter__()
    try:
        task = asyncio.create_task(operation(), name=name)
    except BaseException:
        lease.__exit__(None, None, None)
        raise
    task.add_done_callback(lambda _: lease.__exit__(None, None, None))
    return task
