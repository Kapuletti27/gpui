"""Bound one unprivileged phase on the same disposable GitHub VM."""
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time

RESERVE = 1024 ** 3
LIMIT = 330 * 60


def phase(work):
    # Only fixed names from flow/run.py and bootstrap.py. Never print log contents.
    job = work.parent / "tg3576-flow"
    for name in ("export", "sample", "pair", "bundle", "stock", "services", "image"):
        if (job / (name + ".log")).is_file():
            if name == "stock":
                for step in ("verify", "client", "rust", "engine", "sources", "preflight"):
                    if (job / "stock/logs" / (step + ".log")).is_file():
                        return "stock/" + step
            return name
    return "setup"


def exited(pid):
    # Keep the leader waitable until the last group signal. Even an exited
    # leader then reserves its PID, so its group ID cannot be recycled.
    info = os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
    return info is not None and info.si_pid == pid


def finish(proc):
    pid = proc.pid
    if pid <= 1 or pid == os.getpgrp():
        raise RuntimeError("invalid private process group")
    # Popen(start_new_session=True) made this child the session and group leader.
    # Check ownership again before issuing signals. Do not call poll() or wait()
    # between signals, even if the leader is already dead.
    exited(pid)
    try:
        os.killpg(pid, signal.SIGTERM)
        time.sleep(1.5)
        os.killpg(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    return proc.wait(timeout=3)


def supervise(argv, limit):
    cancelled = 0

    def cancel(signum, _frame):
        nonlocal cancelled
        if not cancelled:
            cancelled = 128 + signum

    # This single-threaded CLI is the only waiter for its child.
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)
    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, cancel)
    code = limit()
    if code or cancelled:
        return cancelled or code
    check_at = time.monotonic() + 10
    proc = subprocess.Popen(argv, start_new_session=True)
    try:
        while not cancelled and not exited(proc.pid):
            if time.monotonic() >= check_at:
                code = limit()
                if code:
                    break
                check_at = time.monotonic() + 10
            time.sleep(0.25)
    finally:
        status = finish(proc)
    return cancelled or code or (128 - status if status < 0 else status)


def main(argv):
    if not (argv and sys.platform == "linux" and os.geteuid() != 0
            and os.getenv("RUNNER_ENVIRONMENT") == "github-hosted"
            and os.getenv("GITHUB_REPOSITORY") == "Kapuletti27/gpui"
            and os.getenv("GITHUB_ACTOR") == "Kapuletti27"
            and os.getenv("REPOSITORY_PRIVATE") == "false"):
        sys.exit("expected a command in the prepared public job")
    work = Path(os.environ["RUNNER_TEMP"]) / "tg3576-tools"
    start = int((work / "start").read_text(encoding="ascii"))
    ready = int((work / "ready").read_text(encoding="ascii"))
    if not start <= ready <= time.time():
        sys.exit("invalid preparation timestamps")
    end = time.monotonic() + start + LIMIT - time.time()
    os.environ["PATH"] = str(work / "bin") + os.pathsep + os.environ["PATH"]

    last, next_report = None, 0

    def limit():
        nonlocal last, next_report
        free = shutil.disk_usage(work).free
        step = phase(work)
        if last != step or time.monotonic() >= next_report:
            print(f"phase={step} seconds={int(time.time())-start} free_bytes={free}", flush=True)
            last, next_report = step, time.monotonic() + 300
        if free < RESERVE:
            print(f"guard disk low free_bytes={free} reserve_bytes={RESERVE}", file=sys.stderr)
            return 75
        if time.monotonic() >= end:
            print("guard time limit", file=sys.stderr)
            return 124
        with (work / "space.tsv").open("a", encoding="ascii") as log:
            print(int(time.time()), free, sep="\t", file=log)
        return 0

    try:
        code = supervise(argv, limit)
    except (OSError, RuntimeError, subprocess.TimeoutExpired):
        print("guard monitoring or cleanup failed", file=sys.stderr)
        code = 125
    if code:
        print(f"guard exit={code} last_phase={phase(work)}", file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
