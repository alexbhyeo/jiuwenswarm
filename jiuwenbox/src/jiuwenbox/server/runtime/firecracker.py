# Copyright (c) Huawei Technologies Co., Ltd. 2025-2026. All rights reserved.
"""Firecracker sandbox runtime adapter.

Per-session microVM backend (see
``.agents/agent-docs/designs/proposals/D-20261123-1054-firecracker-microvm-per-session``
and the follow-up port design
``.agents/agent-docs/designs/proposals/D-20261204-0407-firecracker-session-manager-port``).

Host-side VM lifecycle (jailer spawn, per-VM network namespace, snapshot
create/load) is implemented by the modules under
``jiuwenbox.server.runtime.firecracker_manager``, ported as a library from
agent-core's ``fc_session_manager`` (see the port design doc, §3 Option B).
This module is the thin ``RuntimeAdapter`` translation layer plus the
guest-agent exec protocol, which is **not** ported from agent-core (see the
port design doc §5.4: agent-core's guest agent has no background-job
support, so jiuwenbox's own guest agent -- and its ad hoc JSON-over-vsock
protocol -- is kept unchanged here).

Each sandbox is one Firecracker process, launched through ``jailer`` inside
its own per-VM network namespace (see ``firecracker_manager.network``), with
its own writable rootfs copy and a guest-agent reachable over vsock (host
side is a plain AF_UNIX socket per Firecracker's documented
host-initiated-connection handshake: ``CONNECT <port>\\n`` -> ``OK <port>\\n``
ack, then the socket is the data channel).
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import secrets
import shlex
import shutil
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from jiuwenbox.models.sandbox import (
    BackgroundExecResult,
    BackgroundJobStatus,
    BackgroundJobSummary,
    ExecResult,
    KillBackgroundJobResult,
)
from jiuwenbox.server.runtime.base import (
    RuntimeAdapter,
    RuntimeBackgroundExecRequest,
    RuntimeExecRequest,
)
from jiuwenbox.server.runtime.errors import BackgroundJobNotFoundError
from jiuwenbox.server.runtime.firecracker_manager import network
from jiuwenbox.server.runtime.firecracker_manager import store as fc_store
from jiuwenbox.server.runtime.firecracker_manager.firecracker import (
    FirecrackerVm,
    VmPaths,
    sparse_copy,
)

logger = logging.getLogger(__name__)

GUEST_VSOCK_PORT = 52
_BOOT_TIMEOUT_SECONDS = float(os.getenv("JIUWENBOX_FIRECRACKER_BOOT_TIMEOUT_SECONDS", "10"))
_STOP_WAIT_SECONDS = 5.0

_NET_ENABLED = os.getenv("JIUWENBOX_FIRECRACKER_NET_ENABLED", "1").strip().lower() not in ("0", "false", "no")
_UID_BASE = int(os.getenv("JIUWENBOX_FIRECRACKER_UID_BASE", "10000"))
# network.py's per-VM slot addressing (10.200.<n>.0/30) supports at most 250 concurrent VMs.
_MAX_VMS = min(int(os.getenv("JIUWENBOX_FIRECRACKER_MAX_VMS", "64")), 250)

_DEFAULT_BOOT_ARGS = "console=ttyS0 reboot=k panic=1 pci=off"
if _NET_ENABLED:
    _DEFAULT_BOOT_ARGS += f" ip={network.GUEST_IP}::{network.TAP_IP}:255.255.255.252::eth0:off"


class FirecrackerConfigError(RuntimeError):
    """Raised when the Firecracker/jailer binaries, kernel, or golden rootfs are missing."""


def _env_path(name: str) -> Path | None:
    value = os.getenv(name, "").strip()
    return Path(value) if value else None


def _resolve_firecracker_bin() -> Path:
    return Path(os.getenv("JIUWENBOX_FIRECRACKER_BIN", "/usr/local/bin/firecracker").strip())


def _resolve_jailer_bin() -> Path:
    return Path(os.getenv("JIUWENBOX_FIRECRACKER_JAILER_BIN", "/usr/local/bin/jailer").strip())


def _resolve_kernel_path() -> Path:
    path = _env_path("JIUWENBOX_FIRECRACKER_KERNEL")
    if path is None or not path.is_file():
        raise FirecrackerConfigError(
            "JIUWENBOX_FIRECRACKER_KERNEL must point at a bootable kernel image "
            f"(got {path!r})"
        )
    return path


def _resolve_golden_rootfs_path() -> Path:
    path = _env_path("JIUWENBOX_FIRECRACKER_ROOTFS")
    if path is None or not path.is_file():
        raise FirecrackerConfigError(
            "JIUWENBOX_FIRECRACKER_ROOTFS must point at the golden guest rootfs "
            f"ext4 image with guest-agent baked in (got {path!r})"
        )
    return path


def _resolve_workdir_root() -> Path:
    value = os.getenv("JIUWENBOX_FIRECRACKER_WORKDIR", "").strip()
    return Path(value) if value else Path("/var/lib/jiuwenbox/firecracker")


async def _vsock_request(
    uds_path: Path,
    guest_port: int,
    req: dict[str, Any],
    *,
    timeout: float = 30.0,
) -> dict[str, Any]:
    """Host-initiated vsock call: CONNECT handshake, then one JSON round-trip.

    Speaks jiuwenbox's own ad hoc op-based guest-agent protocol (unchanged;
    see the module docstring and port design doc §5.4) -- not agent-core's
    guest agent, which was not ported.
    """
    reader, writer = await asyncio.wait_for(
        asyncio.open_unix_connection(path=str(uds_path)), timeout=min(timeout, 5.0)
    )
    try:
        writer.write(f"CONNECT {guest_port}\n".encode())
        await writer.drain()
        ack = await asyncio.wait_for(reader.readline(), timeout=min(timeout, 5.0))
        if not ack.startswith(b"OK"):
            raise RuntimeError(f"vsock connect refused: {ack!r}")

        writer.write(json.dumps(req).encode() + b"\n")
        await writer.drain()
        line = await asyncio.wait_for(reader.readline(), timeout=timeout)
        if not line:
            raise RuntimeError("guest-agent closed the connection without a response")
        return json.loads(line)
    finally:
        writer.close()


@dataclass
class _FirecrackerBackgroundJobCache:
    """Last-known view of a guest-side background job (source of truth is the guest)."""

    job_id: str
    command: list[str]
    workdir: str | None


@dataclass
class _FirecrackerSandbox:
    sandbox_id: str
    vm: FirecrackerVm
    index: int
    uid: int
    rootfs_path: Path  # sparse copy outside the jailer chroot (source for checkpoint/fork)
    jobs: dict[str, _FirecrackerBackgroundJobCache] = field(default_factory=dict)
    paused: bool = False


class FirecrackerRuntime(RuntimeAdapter):
    """Runtime adapter backed by one jailer-launched Firecracker microVM per sandbox."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._sandboxes: dict[str, _FirecrackerSandbox] = {}
        self._store = fc_store.SessionStore(_resolve_workdir_root() / "state.db")
        self._jailer_base = _resolve_workdir_root() / "jl"

    def _allocate_index_locked(self) -> int:
        """A free netns/uid slot (1..max_vms); caller must hold ``self._lock``."""
        used = {
            rec.vm_index
            for rec in self._store.list()
            if rec.state in fc_store.LIVE_STATES and rec.vm_index
        }
        for candidate in range(1, _MAX_VMS + 1):
            if candidate not in used:
                return candidate
        raise FirecrackerConfigError(f"no free Firecracker VM slots (max {_MAX_VMS})")

    async def create(
        self,
        sandbox_id: str,
        policy_path: Path,
        env: dict[str, str] | None = None,
        stdout: str = "",
        stderr: str = "",
    ) -> int | None:
        del policy_path, env  # Firecracker sizing/policy mapping is a later phase.
        if stdout or stderr:
            raise ValueError("Firecracker does not support host stdout/stderr redirects")
        async with self._lock:
            if sandbox_id in self._sandboxes:
                raise RuntimeError(f"Firecracker sandbox {sandbox_id} already has an active handle")
            index = self._allocate_index_locked()
            # Claim the slot immediately so a concurrent create() can't pick the same index
            # before this one finishes booting.
            placeholder = fc_store.SessionRecord(
                session_id=sandbox_id, owner_user_id="default", state=fc_store.CREATING,
                vm_id=sandbox_id, vm_index=index, agent_port=0, cdp_port=0,
                guest_token="", vcpus=0, mem_mib=0,
            )
            self._store.put(placeholder)

        kernel_path = _resolve_kernel_path()
        golden_rootfs = _resolve_golden_rootfs_path()
        boot_args = os.getenv("JIUWENBOX_FIRECRACKER_BOOT_ARGS", _DEFAULT_BOOT_ARGS)
        mem_mib = int(os.getenv("JIUWENBOX_FIRECRACKER_MEM_MIB", "256"))
        vcpus = int(os.getenv("JIUWENBOX_FIRECRACKER_VCPUS", "1"))
        uid = _UID_BASE + index

        workdir = _resolve_workdir_root() / sandbox_id
        await asyncio.to_thread(workdir.mkdir, parents=True, exist_ok=True)
        rootfs_copy = workdir / "rootfs.ext4"

        vm = FirecrackerVm(VmPaths(self._jailer_base, sandbox_id), uid=uid)

        try:
            await asyncio.to_thread(sparse_copy, golden_rootfs, rootfs_copy)
            # jailer's --netns is mandatory regardless of guest network access, so the
            # per-VM namespace is always created; _NET_ENABLED only gates the eth0/tap
            # wiring inside it (an isolated netns with no interfaces is harmless).
            await network.create_vm_network(index)
            pid = await vm.spawn(
                _resolve_jailer_bin(), _resolve_firecracker_bin(), network.netns_path(index), mem_mib, vcpus,
            )
            rootfs_in_chroot = await asyncio.to_thread(vm.place, rootfs_copy, "rootfs.ext4")
            kernel_in_chroot = await asyncio.to_thread(vm.place, kernel_path, "vmlinux")
            await self._configure_and_boot(
                vm, kernel_in_chroot, rootfs_in_chroot, vcpus, mem_mib, boot_args, sandbox_id,
            )
            await self._wait_for_guest_agent(vm.paths.vsock_uds)
        except Exception:
            await self._force_kill_vm(vm)
            await network.teardown_vm_network(index)
            await asyncio.to_thread(shutil.rmtree, workdir, True)
            async with self._lock:
                self._store.delete(sandbox_id)
            raise

        rec = fc_store.SessionRecord(
            session_id=sandbox_id, owner_user_id="default", state=fc_store.RUNNING,
            vm_id=sandbox_id, vm_index=index, agent_port=0, cdp_port=0,
            guest_token="", vcpus=vcpus, mem_mib=mem_mib, pid=pid,
        )
        self._store.put(rec)

        sandbox = _FirecrackerSandbox(
            sandbox_id=sandbox_id, vm=vm, index=index, uid=uid,
            rootfs_path=rootfs_copy,
        )
        async with self._lock:
            self._sandboxes[sandbox_id] = sandbox
        return pid

    async def _configure_and_boot(
        self,
        vm: FirecrackerVm,
        kernel_in_chroot: str,
        rootfs_in_chroot: str,
        vcpus: int,
        mem_mib: int,
        boot_args: str,
        sandbox_id: str,
    ) -> None:
        """Boot sequence using jiuwenbox's own boot args (not agent-core's fc-init convention)."""
        await vm.api("PUT", "/machine-config", {"vcpu_count": vcpus, "mem_size_mib": mem_mib, "smt": False})
        await vm.api("PUT", "/boot-source", {"kernel_image_path": kernel_in_chroot, "boot_args": boot_args})
        await vm.api(
            "PUT", "/drives/rootfs",
            {"drive_id": "rootfs", "path_on_host": rootfs_in_chroot, "is_root_device": True, "is_read_only": False},
        )
        if _NET_ENABLED:
            await vm.api(
                "PUT", "/network-interfaces/eth0",
                {"iface_id": "eth0", "host_dev_name": network.TAP_NAME, "guest_mac": network.GUEST_MAC},
            )
        await vm.api("PUT", "/vsock", {"guest_cid": 3, "uds_path": "/v.sock"})
        await vm.api("PUT", "/actions", {"action_type": "InstanceStart"})

    async def _wait_for_guest_agent(self, vsock_uds: Path) -> None:
        deadline = time.monotonic() + _BOOT_TIMEOUT_SECONDS
        last_error: Exception | None = None
        while time.monotonic() < deadline:
            try:
                result = await _vsock_request(vsock_uds, GUEST_VSOCK_PORT, {"op": "ping"}, timeout=1.0)
                if result.get("ok"):
                    return
            except Exception as exc:  # noqa: BLE001
                last_error = exc
            await asyncio.sleep(0.1)
        raise RuntimeError(
            f"guest-agent did not become reachable within {_BOOT_TIMEOUT_SECONDS}s"
            f"{f': {last_error}' if last_error else ''}"
        )

    async def stop(self, sandbox_id: str, timeout: float = 10.0) -> None:
        sandbox = await self._require_sandbox(sandbox_id)
        proc = sandbox.vm.proc
        if proc is None or proc.returncode is not None:
            return
        proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()

    async def is_running(self, sandbox_id: str) -> bool:
        sandbox = await self._get_sandbox(sandbox_id)
        if sandbox is None:
            return False
        return sandbox.vm.proc is not None and sandbox.vm.proc.returncode is None

    async def cleanup(self, sandbox_id: str) -> None:
        async with self._lock:
            sandbox = self._sandboxes.pop(sandbox_id, None)
        if sandbox is not None:
            await self._force_kill_vm(sandbox.vm)
            await network.teardown_vm_network(sandbox.index)
            await asyncio.to_thread(shutil.rmtree, sandbox.vm.paths.vm_dir, True)
            await asyncio.to_thread(shutil.rmtree, _resolve_workdir_root() / sandbox_id, True)
        # A PERSISTED sandbox has no live handle above (its VM was already killed
        # by checkpoint(resume_after=False)) but still owns a checkpoint directory
        # on disk -- reclaim it here so destroying a persisted sandbox doesn't
        # leak its snapshot forever.
        rec = self._store.get(sandbox_id)
        if rec is not None and rec.state == fc_store.PERSISTED and rec.checkpoint_ref:
            await asyncio.to_thread(
                shutil.rmtree, _resolve_workdir_root() / "checkpoints" / rec.checkpoint_ref, True,
            )
        self._store.delete(sandbox_id)

    async def _force_kill_vm(self, vm: FirecrackerVm) -> None:
        try:
            await asyncio.wait_for(vm.kill(), timeout=_STOP_WAIT_SECONDS)
        except asyncio.TimeoutError:
            logger.warning("firecracker VM %s did not exit after SIGKILL", vm.paths.vm_id)
        except Exception:  # noqa: BLE001
            logger.exception("error killing firecracker VM %s", vm.paths.vm_id)

    # ------------------------------------------------------------------
    # pause/resume (design D-20261123-1054 §8 step 4)
    # ------------------------------------------------------------------

    def _set_state(self, rec: fc_store.SessionRecord, state: str) -> None:
        rec.state = state
        rec.state_since_ts = time.time()
        self._store.put(rec)

    async def pause(self, sandbox_id: str) -> None:
        """Freeze the VM's vCPUs in place without destroying it (near-instant)."""
        sandbox = await self._require_sandbox(sandbox_id)
        if sandbox.paused:
            return
        await sandbox.vm.pause()
        sandbox.paused = True
        rec = self._store.get(sandbox_id)
        if rec is not None:
            self._set_state(rec, fc_store.PAUSED)

    async def resume(self, sandbox_id: str) -> int | None:
        """Unfreeze a PAUSED VM, or restore a PERSISTED one from its own checkpoint.

        PERSISTED has no live handle in ``self._sandboxes`` (the VM process was
        killed by ``checkpoint(resume_after=False)``), so that case is checked
        against the store *before* requiring one. Returns the sandbox's new pid
        when PERSISTED restore spawned a fresh VM process, so callers can keep
        their own records (e.g. ``SandboxRef.pid``) in sync; ``None`` otherwise,
        since a plain unfreeze keeps the same pid it already had.
        """
        rec = self._store.get(sandbox_id)
        if rec is not None and rec.state == fc_store.PERSISTED:
            return await self._restore_from_checkpoint(sandbox_id, rec)
        sandbox = await self._require_sandbox(sandbox_id)
        if not sandbox.paused:
            return None
        await sandbox.vm.resume()
        sandbox.paused = False
        if rec is not None:
            self._set_state(rec, fc_store.RUNNING)
        return None

    # ------------------------------------------------------------------
    # checkpoint/fork (design D-20261123-1054 §8 step 5)
    # ------------------------------------------------------------------

    async def checkpoint(self, sandbox_id: str, *, resume_after: bool = True) -> str:
        """Snapshot the VM's full state (memory + vCPU + devices) to disk.

        Firecracker's ``/snapshot/load`` on this build has no ``drive_overrides``,
        so the rootfs path baked into the snapshot is whatever the drive points
        at *at snapshot time* -- there is no way to redirect it later. To keep
        the checkpoint durable (independent of the source sandbox's own
        lifecycle) and collision-free (so forks don't fight over the live
        sandbox's still-mutating disk), the drive is hot-swapped to a
        checkpoint-owned frozen copy -- placed inside the jailer chroot, since
        the running (jailed) Firecracker process only ever sees chroot-relative
        paths -- right before snapshotting, then swapped back afterward.

        ``resume_after=False`` is the memory-releasing "persist" tier (see
        ``_destroy_after_persist``): once the snapshot is safely on disk, the
        VM process is killed and its netns/uid slot freed instead of being
        resumed, matching agent-core's ``PERSISTED`` state. The caller must
        use ``resume()`` (handles PERSISTED, see above) to bring it back.
        """
        sandbox = await self._require_sandbox(sandbox_id)
        was_paused = sandbox.paused
        if not was_paused:
            await self.pause(sandbox_id)

        checkpoint_id = f"{sandbox_id}-{secrets.token_hex(6)}"
        checkpoint_dir = _resolve_workdir_root() / "checkpoints" / checkpoint_id
        await asyncio.to_thread(checkpoint_dir.mkdir, parents=True, exist_ok=True)
        frozen_name = f"ckpt-{checkpoint_id}.ext4"
        frozen_host_path = checkpoint_dir / "rootfs.ext4"

        try:
            await asyncio.to_thread(sparse_copy, sandbox.rootfs_path, frozen_host_path)
            frozen_in_chroot = await asyncio.to_thread(sandbox.vm.place, frozen_host_path, frozen_name)
            await sandbox.vm.api("PATCH", "/drives/rootfs", {"drive_id": "rootfs", "path_on_host": frozen_in_chroot})
            state, mem = await sandbox.vm.snapshot_create(state_name=f"{checkpoint_id}.state", mem_name=f"{checkpoint_id}.mem")
            await asyncio.to_thread(shutil.copy2, state, checkpoint_dir / "snap.file")
            await asyncio.to_thread(shutil.copy2, mem, checkpoint_dir / "mem.file")
            # Sized independently of the source record (which may be deleted later): a
            # checkpoint must stay restorable after its source sandbox is destroyed.
            rec = self._store.get(sandbox_id)
            vcpus = rec.vcpus if rec else 1
            mem_mib = rec.mem_mib if rec else 256
            await asyncio.to_thread(
                (checkpoint_dir / "meta.json").write_text,
                f'{{"vcpus": {vcpus}, "mem_mib": {mem_mib}}}',
            )
        except Exception:
            await asyncio.to_thread(shutil.rmtree, checkpoint_dir, True)
            raise
        finally:
            # Always point the live sandbox's drive back at its own file -- harmless even
            # when about to kill the VM below, and required before any resume.
            rootfs_in_chroot = await asyncio.to_thread(sandbox.vm.place, sandbox.rootfs_path, "rootfs.ext4")
            await sandbox.vm.api("PATCH", "/drives/rootfs", {"drive_id": "rootfs", "path_on_host": rootfs_in_chroot})

        if resume_after:
            if not was_paused:
                await self.resume(sandbox_id)
        else:
            await self._destroy_after_persist(sandbox_id, checkpoint_id)

        return checkpoint_id

    async def _destroy_after_persist(self, sandbox_id: str, checkpoint_id: str) -> None:
        """Kill the VM after a successful ``resume_after=False`` checkpoint.

        Frees the VM's memory and its netns/uid slot (mirrors agent-core's
        ``_persist_locked`` tail) while keeping the ``SessionRecord`` and the
        checkpoint files on disk, so a later ``resume()`` can restore from it.
        """
        async with self._lock:
            sandbox = self._sandboxes.pop(sandbox_id, None)
        if sandbox is None:
            return
        await self._force_kill_vm(sandbox.vm)
        await network.teardown_vm_network(sandbox.index)
        await asyncio.to_thread(shutil.rmtree, sandbox.vm.paths.vm_dir, True)
        await asyncio.to_thread(shutil.rmtree, _resolve_workdir_root() / sandbox_id, True)
        rec = self._store.get(sandbox_id)
        if rec is not None:
            rec.checkpoint_ref = checkpoint_id
            rec.pid = None
            rec.vm_index = 0
            self._set_state(rec, fc_store.PERSISTED)

    async def _restore_from_checkpoint(self, sandbox_id: str, rec: fc_store.SessionRecord) -> int:
        """Re-spawn ``sandbox_id`` from its own ``checkpoint_ref`` (set by persist).

        Same snapshot-load sequence as ``fork()``, but restores *into the
        original id* and updates its existing record in place instead of
        creating a new, independent sandbox. Returns the new pid.
        """
        checkpoint_id = rec.checkpoint_ref
        if not checkpoint_id:
            raise RuntimeError(f"sandbox {sandbox_id} is persisted but has no checkpoint_ref")
        checkpoint_dir = _resolve_workdir_root() / "checkpoints" / checkpoint_id
        snapshot_path = checkpoint_dir / "snap.file"
        mem_file_path = checkpoint_dir / "mem.file"
        checkpoint_rootfs = checkpoint_dir / "rootfs.ext4"
        if not snapshot_path.is_file() or not mem_file_path.is_file() or not checkpoint_rootfs.is_file():
            raise RuntimeError(f"checkpoint {checkpoint_id!r} not found at {checkpoint_dir}")

        async with self._lock:
            if sandbox_id in self._sandboxes:
                raise RuntimeError(f"Firecracker sandbox {sandbox_id} already has an active handle")
            index = self._allocate_index_locked()

        vcpus, mem_mib = rec.vcpus or 1, rec.mem_mib or 256
        uid = _UID_BASE + index
        workdir = _resolve_workdir_root() / sandbox_id
        await asyncio.to_thread(workdir.mkdir, parents=True, exist_ok=True)
        rootfs_copy = workdir / "rootfs.ext4"
        await asyncio.to_thread(sparse_copy, checkpoint_rootfs, rootfs_copy)

        vm = FirecrackerVm(VmPaths(self._jailer_base, sandbox_id), uid=uid)
        try:
            await network.create_vm_network(index)
            pid = await vm.spawn(
                _resolve_jailer_bin(), _resolve_firecracker_bin(), network.netns_path(index), mem_mib, vcpus,
            )
            snap_in_chroot = await asyncio.to_thread(vm.place, snapshot_path, "snap.file")
            mem_in_chroot = await asyncio.to_thread(vm.place, mem_file_path, "mem.file")
            rootfs_in_chroot = await asyncio.to_thread(vm.place, rootfs_copy, "rootfs.ext4")
            # Same chroot-relative-path requirement as fork(): the snapshot's device
            # state still points at the checkpoint's frozen file from checkpoint time.
            frozen_name = f"ckpt-{checkpoint_id}.ext4"
            await asyncio.to_thread(vm.place, checkpoint_rootfs, frozen_name)
            load_body: dict[str, Any] = {
                "snapshot_path": snap_in_chroot,
                "mem_backend": {"backend_type": "File", "backend_path": mem_in_chroot},
                "resume_vm": False,
            }
            if _NET_ENABLED:
                load_body["network_overrides"] = [{"iface_id": "eth0", "host_dev_name": network.TAP_NAME}]
            await vm.api("PUT", "/snapshot/load", load_body, timeout=600)
            await vm.api("PATCH", "/drives/rootfs", {"drive_id": "rootfs", "path_on_host": rootfs_in_chroot})
            await vm.resume()
            await self._wait_for_guest_agent(vm.paths.vsock_uds)
        except Exception:
            await self._force_kill_vm(vm)
            await network.teardown_vm_network(index)
            await asyncio.to_thread(shutil.rmtree, workdir, True)
            raise

        rec.pid = pid
        rec.vm_index = index
        self._set_state(rec, fc_store.RUNNING)

        sandbox = _FirecrackerSandbox(
            sandbox_id=sandbox_id, vm=vm, index=index, uid=uid, rootfs_path=rootfs_copy,
        )
        async with self._lock:
            self._sandboxes[sandbox_id] = sandbox
        return pid

    async def fork(self, checkpoint_id: str, new_sandbox_id: str) -> int | None:
        """Restore ``checkpoint_id`` into a brand-new, independent microVM.

        Loads the snapshot paused (``resume_vm: false``), hot-swaps the
        rootfs drive to a fresh per-fork copy before any guest code can run,
        then resumes -- so no two forks (or a fork and its source) ever share
        a writable disk file. Each fork also gets its own network namespace
        (``network.create_vm_network``), unlike the pre-jailer adapter's
        shared-host-netns taps.

        Guest-side fork safety (token reset / RNG reseeding so a forked VM
        doesn't share randomness or identity with its source) is **not**
        implemented here -- it lived in agent-core's guest agent, which was
        not ported (port design doc §5.4). This fork is VM/disk-level only;
        do not expose it as a user-facing feature without addressing that
        gap first (tracked as Phase M6 in the port design doc).
        """
        async with self._lock:
            if new_sandbox_id in self._sandboxes:
                raise RuntimeError(f"Firecracker sandbox {new_sandbox_id} already has an active handle")
            index = self._allocate_index_locked()
            placeholder = fc_store.SessionRecord(
                session_id=new_sandbox_id, owner_user_id="default", state=fc_store.CREATING,
                vm_id=new_sandbox_id, vm_index=index, agent_port=0, cdp_port=0,
                guest_token="", vcpus=0, mem_mib=0, forked_from=checkpoint_id,
            )
            self._store.put(placeholder)

        checkpoint_dir = _resolve_workdir_root() / "checkpoints" / checkpoint_id
        snapshot_path = checkpoint_dir / "snap.file"
        mem_file_path = checkpoint_dir / "mem.file"
        checkpoint_rootfs = checkpoint_dir / "rootfs.ext4"
        meta_path = checkpoint_dir / "meta.json"
        if not snapshot_path.is_file() or not mem_file_path.is_file() or not checkpoint_rootfs.is_file():
            async with self._lock:
                self._store.delete(new_sandbox_id)
            raise RuntimeError(f"checkpoint {checkpoint_id!r} not found at {checkpoint_dir}")
        meta = json.loads(meta_path.read_text()) if meta_path.is_file() else {}
        vcpus, mem_mib = int(meta.get("vcpus") or 1), int(meta.get("mem_mib") or 256)

        uid = _UID_BASE + index
        workdir = _resolve_workdir_root() / new_sandbox_id
        await asyncio.to_thread(workdir.mkdir, parents=True, exist_ok=True)
        rootfs_copy = workdir / "rootfs.ext4"
        await asyncio.to_thread(sparse_copy, checkpoint_rootfs, rootfs_copy)

        vm = FirecrackerVm(VmPaths(self._jailer_base, new_sandbox_id), uid=uid)
        try:
            await network.create_vm_network(index)
            pid = await vm.spawn(
                _resolve_jailer_bin(), _resolve_firecracker_bin(), network.netns_path(index), mem_mib, vcpus,
            )
            snap_in_chroot = await asyncio.to_thread(vm.place, snapshot_path, "snap.file")
            mem_in_chroot = await asyncio.to_thread(vm.place, mem_file_path, "mem.file")
            rootfs_in_chroot = await asyncio.to_thread(vm.place, rootfs_copy, "rootfs.ext4")
            # The snapshot's device state has the drive's backing path baked in as whatever
            # it was at checkpoint time (checkpoint()'s frozen_name) -- restore needs a file
            # at that exact chroot-relative path to exist before /snapshot/load, even though
            # it's swapped out for the fork's own rootfs_copy immediately after.
            frozen_name = f"ckpt-{checkpoint_id}.ext4"
            await asyncio.to_thread(vm.place, checkpoint_rootfs, frozen_name)
            load_body: dict[str, Any] = {
                "snapshot_path": snap_in_chroot,
                "mem_backend": {"backend_type": "File", "backend_path": mem_in_chroot},
                "resume_vm": False,
            }
            if _NET_ENABLED:
                load_body["network_overrides"] = [{"iface_id": "eth0", "host_dev_name": network.TAP_NAME}]
            await vm.api("PUT", "/snapshot/load", load_body, timeout=600)
            # No drive_overrides on this Firecracker build: hot-swap the drive to this
            # fork's own copy while still paused (loaded but not yet resumed), so no
            # guest code ever observes the checkpoint's shared frozen file as its live disk.
            await vm.api("PATCH", "/drives/rootfs", {"drive_id": "rootfs", "path_on_host": rootfs_in_chroot})
            await vm.resume()
            await self._wait_for_guest_agent(vm.paths.vsock_uds)
        except Exception:
            await self._force_kill_vm(vm)
            await network.teardown_vm_network(index)
            await asyncio.to_thread(shutil.rmtree, workdir, True)
            async with self._lock:
                self._store.delete(new_sandbox_id)
            raise

        rec = fc_store.SessionRecord(
            session_id=new_sandbox_id, owner_user_id="default", state=fc_store.RUNNING,
            vm_id=new_sandbox_id, vm_index=index, agent_port=0, cdp_port=0,
            guest_token="", vcpus=vcpus, mem_mib=mem_mib, pid=pid, forked_from=checkpoint_id,
        )
        self._store.put(rec)

        sandbox = _FirecrackerSandbox(
            sandbox_id=new_sandbox_id, vm=vm, index=index, uid=uid,
            rootfs_path=rootfs_copy,
        )
        async with self._lock:
            self._sandboxes[new_sandbox_id] = sandbox
        return pid

    # ------------------------------------------------------------------
    # exec / background jobs -- unchanged guest protocol (port design doc §5.4)
    # ------------------------------------------------------------------

    async def exec(
        self,
        sandbox_id: str,
        request: RuntimeExecRequest,
    ) -> ExecResult:
        sandbox = await self._require_sandbox(sandbox_id)
        if sandbox.paused:
            raise RuntimeError(f"Firecracker sandbox {sandbox_id} is paused; call resume first")
        if not request.command:
            raise ValueError("command must not be empty")
        req: dict[str, Any] = {
            "op": "exec",
            "command": shlex.join(request.command),
            "workdir": request.workdir,
            "env": {k: v for k, v in (request.env or {}).items() if v is not None},
        }
        if request.timeout is not None:
            req["timeout"] = request.timeout
        if request.stdin_data is not None:
            req["stdin_b64"] = base64.b64encode(request.stdin_data).decode("ascii")

        result = await _vsock_request(
            sandbox.vm.paths.vsock_uds, GUEST_VSOCK_PORT, req,
            timeout=(request.timeout or 30.0) + 5.0,
        )
        return ExecResult(
            exit_code=int(result.get("exit_code", -1)),
            stdout=result.get("stdout", ""),
            stderr=result.get("stderr", ""),
        )

    async def exec_background(
        self,
        sandbox_id: str,
        request: RuntimeBackgroundExecRequest,
    ) -> BackgroundExecResult:
        sandbox = await self._require_sandbox(sandbox_id)
        if sandbox.paused:
            return BackgroundExecResult(
                started=False, command=list(request.command),
                error_message=f"Firecracker sandbox {sandbox_id} is paused; call resume first",
            )
        if not request.command:
            return BackgroundExecResult(started=False, command=[], error_message="command must not be empty")

        req: dict[str, Any] = {
            "op": "exec_background",
            "command": shlex.join(request.command),
            "job_id": request.job_id,
            "workdir": request.workdir,
            "env": {k: v for k, v in (request.env or {}).items() if v is not None},
        }
        result = await _vsock_request(sandbox.vm.paths.vsock_uds, GUEST_VSOCK_PORT, req, timeout=10.0)
        if not result.get("started"):
            return BackgroundExecResult(
                started=False,
                command=list(request.command),
                job_id=request.job_id,
                error_message=result.get("error") or "guest-agent failed to start job",
            )

        async with self._lock:
            sandbox.jobs[request.job_id] = _FirecrackerBackgroundJobCache(
                job_id=request.job_id,
                command=list(request.command),
                workdir=request.workdir,
            )
        return BackgroundExecResult(
            started=True,
            job_id=request.job_id,
            pid=result.get("pid"),
            command=list(request.command),
            running=True,
            exit_code=None,
        )

    async def get_background_job(
        self,
        sandbox_id: str,
        job_id: str,
    ) -> BackgroundJobStatus:
        sandbox = await self._require_sandbox(sandbox_id)
        cache = await self._require_job_cache(sandbox, job_id)
        result = await _vsock_request(
            sandbox.vm.paths.vsock_uds, GUEST_VSOCK_PORT, {"op": "bg_status", "job_id": job_id}, timeout=10.0,
        )
        if result.get("error") == "not_found":
            raise BackgroundJobNotFoundError(f"Background job '{job_id}' not found in sandbox '{sandbox_id}'")
        return self._job_status(sandbox_id, cache, result)

    async def list_background_jobs(
        self,
        sandbox_id: str,
        *,
        running_only: bool = False,
    ) -> list[BackgroundJobSummary]:
        sandbox = await self._require_sandbox(sandbox_id)
        result = await _vsock_request(sandbox.vm.paths.vsock_uds, GUEST_VSOCK_PORT, {"op": "bg_list"}, timeout=10.0)
        summaries = []
        for job in result.get("jobs", []):
            summaries.append(
                BackgroundJobSummary(
                    job_id=job["job_id"],
                    pid=job.get("pid"),
                    command=(await self._get_job_cache(sandbox, job["job_id"])) or [job["command"]],
                    running=job["running"],
                    exit_code=job.get("exit_code"),
                    started_at=_epoch_to_datetime(job["started_at"]),
                    finished_at=_epoch_to_datetime(job.get("finished_at")),
                )
            )
        if running_only:
            summaries = [item for item in summaries if item.running]
        summaries.sort(key=lambda item: item.started_at, reverse=True)
        return summaries

    async def kill_background_job(
        self,
        sandbox_id: str,
        job_id: str,
        signum: int = 15,
    ) -> KillBackgroundJobResult:
        sandbox = await self._require_sandbox(sandbox_id)
        await self._require_job_cache(sandbox, job_id)
        result = await _vsock_request(
            sandbox.vm.paths.vsock_uds, GUEST_VSOCK_PORT,
            {"op": "bg_kill", "job_id": job_id, "signal": signum}, timeout=10.0,
        )
        status = await _vsock_request(
            sandbox.vm.paths.vsock_uds, GUEST_VSOCK_PORT, {"op": "bg_status", "job_id": job_id}, timeout=10.0,
        )
        exit_code = status.get("exit_code") if status.get("error") != "not_found" else None
        return KillBackgroundJobResult(
            job_id=job_id,
            killed=bool(result.get("killed")),
            reason=result.get("reason", "unknown"),
            exit_code=exit_code,
        )

    async def _get_sandbox(self, sandbox_id: str) -> _FirecrackerSandbox | None:
        async with self._lock:
            return self._sandboxes.get(sandbox_id)

    async def _require_sandbox(self, sandbox_id: str) -> _FirecrackerSandbox:
        sandbox = await self._get_sandbox(sandbox_id)
        if sandbox is None:
            raise RuntimeError(f"Firecracker sandbox {sandbox_id} is not active")
        return sandbox

    async def _get_job_cache(self, sandbox: _FirecrackerSandbox, job_id: str) -> list[str] | None:
        async with self._lock:
            cache = sandbox.jobs.get(job_id)
        return list(cache.command) if cache else None

    async def _require_job_cache(
        self, sandbox: _FirecrackerSandbox, job_id: str,
    ) -> _FirecrackerBackgroundJobCache:
        async with self._lock:
            cache = sandbox.jobs.get(job_id)
        if cache is None:
            raise BackgroundJobNotFoundError(
                f"Background job '{job_id}' not found in sandbox '{sandbox.sandbox_id}'"
            )
        return cache

    @staticmethod
    def _job_status(
        sandbox_id: str,
        cache: _FirecrackerBackgroundJobCache,
        result: dict[str, Any],
    ) -> BackgroundJobStatus:
        return BackgroundJobStatus(
            job_id=cache.job_id,
            sandbox_id=sandbox_id,
            command=list(cache.command),
            pid=result.get("pid"),
            running=bool(result.get("running")),
            exit_code=result.get("exit_code"),
            started_at=_epoch_to_datetime(result.get("started_at")) or datetime.now(timezone.utc),
            finished_at=_epoch_to_datetime(result.get("finished_at")),
            workdir=cache.workdir,
        )


def _epoch_to_datetime(value: float | None) -> datetime | None:
    if value is None:
        return None
    return datetime.fromtimestamp(value, tz=timezone.utc)
