"""Recover uncommitted execution attempts without treating their files as receipts."""

import psutil


def process_identity(pid):
    try:
        return {"pid": pid, "created_at": psutil.Process(pid).create_time()}
    except psutil.NoSuchProcess:
        return None


def reconcile(checkpoint):
    pending = checkpoint.get("pending")
    if not pending:
        return checkpoint
    if pending.get("container"):
        # A stopped Docker client does not establish that its container stopped.
        return checkpoint
    identity = pending.get("process")
    if identity:
        try:
            process = psutil.Process(identity["pid"])
            if process.create_time() == identity["created_at"]:
                children = process.children(recursive=True)
                for member in reversed(children):
                    try:
                        member.kill()
                    except psutil.NoSuchProcess:
                        pass
                process.kill()
                _, alive = psutil.wait_procs([process, *children], timeout=3)
                if any(
                    member.status() != psutil.STATUS_ZOMBIE
                    for member in alive
                    if member.is_running()
                ):
                    return checkpoint
        except psutil.NoSuchProcess:
            pass
        except psutil.Error:
            return checkpoint
    elif pending.get("launch_recorded") is not True:
        # The old worker may have launched a process without recording its identity.
        return checkpoint
    recovered = {**checkpoint}
    recovered.pop("pending")
    recovered["seconds"] = checkpoint["seconds"] + pending["reserved_seconds"]
    recovered["crash_charged_seconds"] = (
        checkpoint.get("crash_charged_seconds", 0) + pending["reserved_seconds"]
    )
    return recovered
