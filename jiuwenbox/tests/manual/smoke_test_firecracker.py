"""Standalone smoke test for the ported FirecrackerRuntime adapter.

Not a pytest file: run directly inside the jwfc-dev container, which has
jailer/firecracker binaries, the required capabilities, and a built golden
rootfs+kernel. Exercises create -> exec -> exec_background -> pause/resume
-> checkpoint/fork -> checkpoint(resume_after=False)/persist/restore ->
cleanup against the real adapter, end to end.
"""

import asyncio
import sys
import uuid

from jiuwenbox.server.runtime.base import RuntimeBackgroundExecRequest, RuntimeExecRequest
from jiuwenbox.server.runtime.firecracker import FirecrackerRuntime
from jiuwenbox.server.runtime.firecracker_manager import store as fc_store


async def main() -> int:
    runtime = FirecrackerRuntime()
    sandbox_id = f"smoke-{uuid.uuid4().hex[:8]}"
    fork_id = f"{sandbox_id}-fork"

    print(f"[1/11] create({sandbox_id!r}) ...")
    pid = await runtime.create(sandbox_id, policy_path=None)
    print(f"      pid={pid}")
    assert await runtime.is_running(sandbox_id)

    print("[2/11] exec('echo hello-firecracker') ...")
    result = await runtime.exec(sandbox_id, RuntimeExecRequest(command=["echo", "hello-firecracker"]))
    print(f"      exit={result.exit_code} stdout={result.stdout!r}")
    assert result.exit_code == 0
    assert "hello-firecracker" in result.stdout

    print("[3/11] exec_background('sleep 5 && echo done') ...")
    bg = await runtime.exec_background(
        sandbox_id, RuntimeBackgroundExecRequest(command=["bash", "-c", "sleep 2 && echo bg-done"], job_id="job1")
    )
    print(f"      started={bg.started} pid={bg.pid}")
    assert bg.started
    await asyncio.sleep(3)
    status = await runtime.get_background_job(sandbox_id, "job1")
    print(f"      running={status.running} exit_code={status.exit_code}")
    assert not status.running
    assert status.exit_code == 0

    print("[4/11] pause() / resume() ...")
    await runtime.pause(sandbox_id)
    try:
        await runtime.exec(sandbox_id, RuntimeExecRequest(command=["echo", "should-fail"]))
        print("      FAIL: exec succeeded while paused")
        return 1
    except RuntimeError as exc:
        print(f"      exec correctly rejected while paused: {exc}")
    await runtime.resume(sandbox_id)
    result = await runtime.exec(sandbox_id, RuntimeExecRequest(command=["echo", "resumed-ok"]))
    assert "resumed-ok" in result.stdout
    print("      resume verified")

    print("[5/11] checkpoint() ...")
    checkpoint_id = await runtime.checkpoint(sandbox_id)
    print(f"      checkpoint_id={checkpoint_id}")
    result = await runtime.exec(sandbox_id, RuntimeExecRequest(command=["echo", "source-still-alive"]))
    assert "source-still-alive" in result.stdout
    print("      source sandbox still usable after checkpoint")

    print(f"[6/11] fork({checkpoint_id!r}, {fork_id!r}) ...")
    fork_pid = await runtime.fork(checkpoint_id, fork_id)
    print(f"      fork pid={fork_pid}")
    assert await runtime.is_running(fork_id)
    result = await runtime.exec(fork_id, RuntimeExecRequest(command=["echo", "fork-alive"]))
    print(f"      fork exec exit={result.exit_code} stdout={result.stdout!r}")
    assert result.exit_code == 0 and "fork-alive" in result.stdout

    print("[7/11] source sandbox still independent after fork ...")
    result = await runtime.exec(sandbox_id, RuntimeExecRequest(command=["echo", "still-independent"]))
    assert "still-independent" in result.stdout
    print("      verified: source and fork did not interfere with each other")

    print("[8/11] write marker, then checkpoint(resume_after=False) -> PERSISTED ...")
    marker = f"persist-marker-{uuid.uuid4().hex[:8]}"
    result = await runtime.exec(
        sandbox_id, RuntimeExecRequest(command=["bash", "-c", f"echo {marker} > /tmp/persist-marker.txt"])
    )
    assert result.exit_code == 0
    persist_checkpoint_id = await runtime.checkpoint(sandbox_id, resume_after=False)
    print(f"      checkpoint_id={persist_checkpoint_id}")
    assert not await runtime.is_running(sandbox_id), "VM should be killed after resume_after=False"
    rec = runtime._store.get(sandbox_id)
    assert rec is not None and rec.state == fc_store.PERSISTED, f"expected PERSISTED, got {rec and rec.state!r}"
    assert rec.checkpoint_ref == persist_checkpoint_id
    print("      VM killed, SessionRecord is PERSISTED, checkpoint_ref recorded")

    print("[9/11] resume() restores the PERSISTED sandbox from its own checkpoint ...")
    await runtime.resume(sandbox_id)
    assert await runtime.is_running(sandbox_id)
    result = await runtime.exec(sandbox_id, RuntimeExecRequest(command=["cat", "/tmp/persist-marker.txt"]))
    print(f"      restored marker: {result.stdout!r}")
    assert marker in result.stdout, "restored VM did not have the pre-persist disk state"
    result = await runtime.exec(sandbox_id, RuntimeExecRequest(command=["echo", "restored-and-usable"]))
    assert "restored-and-usable" in result.stdout
    print("      restore verified: disk state survived, VM is usable again")

    print("[10/11] cleanup(fork) ...")
    await runtime.cleanup(fork_id)
    assert not await runtime.is_running(fork_id)

    print("[11/11] cleanup(source) ...")
    await runtime.cleanup(sandbox_id)
    assert not await runtime.is_running(sandbox_id)
    assert runtime._store.get(sandbox_id) is None, "cleanup() should remove the PERSISTED-then-destroyed record"

    print("\nALL SMOKE TESTS PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
