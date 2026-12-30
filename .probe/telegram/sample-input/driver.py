"""Offline Linux CI only. Measure the focused Telegram sample field after fixed compositor round trips."""

from contextlib import ExitStack
import hashlib
import importlib.util
import os
from pathlib import Path
import re
import select
import socket
import stat
import struct
import subprocess as sp
import sys
import tempfile
import time


BASE = Path(__file__).resolve().parents[1]
CLEAN = {"CI": "true", "LANG": "C.UTF-8", "PATH": "/usr/bin:/bin"}
OBSERVER = BASE / "sample-input/observer.py"
SOURCE = BASE / "sway-final/.probe/wayland-sway/keyboard.c"
OBS_SHA = "777407b27352a9b049566d84abdbde2792f9ca5da5c05decacf1a549391a20bf"
KEY_SHA = "4bd8d969dc2c4c93939598622f8f8fc7ac6ebf19653effdefbf70da2362fbf30"
XML_SHA = "7ad7870003ecd592cae47dc19d277a609b7f18fd7b7be012623cf3225a7294f5"


class Invalid(Exception):
    pass


def check(ok, reason):
    if not ok:
        raise Invalid(reason)


def digest(path):
    check(path.is_absolute() and path.resolve(strict=True) == path and path.is_file(), "artifact path")
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def observe(binary, root):
    # Keep observer.main and its isolation, ownership, focus and character checks.
    # Ask only this private --sample run for a completion marker, never inspect debug logs.
    check(all(stat.S_ISFIFO(os.fstat(fd).st_mode) for fd in (0, 1)) and
          os.path.samestat(os.fstat(2), os.stat(os.devnull)), "private pipes required")
    check((binary is None or binary.name == "Telegram") and digest(OBSERVER) == OBS_SHA, "observer version")
    spec = importlib.util.spec_from_file_location("private_observer", OBSERVER)
    obs = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(obs)
    spawn = obs.spawn

    def sample(stack, cmd, env):
        if cmd[0] != str(binary):
            return spawn(stack, cmd, env)
        check("WAYLAND_DISPLAY" in env and env["XDG_RUNTIME_DIR"] == str(root), "private display")
        check(env.get("HOME") == str(root) and not os.path.lexists(root / "sample-ready"),
              "unexpected sample directory")
        check(cmd == [str(binary), "--sample", str(root / "fixtures"), "--day",
                      "--open", "settings.shortcuts", "--size", "900x2400"], "sample route")
        app = sp.Popen(cmd, env=dict(env, TG_TEST_SEARCH_OFFLINE="1"), cwd=root,
                       stdin=sp.DEVNULL, stdout=sp.DEVNULL, stderr=sp.DEVNULL, close_fds=True)
        stack.callback(obs.stop, app)
        return app

    def prepare(pid, pump):
        marker = verify_account(root, pid, 15, pump)
        def current():
            check(verify_account(root, pid, 0) == marker, "sample changed")
        return current

    obs.spawn = sample
    sys.argv = [str(OBSERVER), "--services-only" if binary is None else str(binary), str(root)]
    return obs.main(prepare)


def build_keyboard(work, xml):
    check(digest(SOURCE) == KEY_SHA and digest(xml) == XML_SHA, "keyboard sources")
    (work / "keyboard.c").write_bytes(SOURCE.read_bytes())
    (work / "virtual.xml").write_bytes(xml.read_bytes())
    env = dict(CLEAN, HOME=str(work), TMPDIR=str(work))

    def build(*args):
        sp.run(args, cwd=work, env=env, check=True, timeout=20,
               stdin=sp.DEVNULL, stdout=sp.DEVNULL, stderr=sp.DEVNULL)

    for mode, dest in (("client-header", "virtual.h"), ("private-code", "virtual.c")):
        build("/usr/bin/wayland-scanner", mode, "virtual.xml", dest)
    build("/usr/bin/cc", "-std=c11", "-I.", "keyboard.c", "virtual.c", "-o", "keyboard",
          "-lwayland-client", "-lxkbcommon")
    return work / "keyboard"


def child_pid(observer, program):
    check(observer.poll() is None, "observer stopped")
    children = Path(f"/proc/{observer.pid}/task/{observer.pid}/children").read_text().split()
    pids = [int(p) for p in children if Path(f"/proc/{p}/exe").samefile(program)]
    check(len(pids) == 1, "missing or ambiguous child")
    return pids[0]


def loaded_library(observer, binary, library_sha):
    pid = child_pid(observer, binary)
    maps = Path(f"/proc/{pid}/maps").read_text().splitlines()
    path = Path("/app/lib/libloom_gpui.so")
    check(path.resolve(strict=True) == path, "GPUI path")
    executable = False
    with path.open("rb") as image:
        st = os.fstat(image.fileno())
        check(stat.S_ISREG(st.st_mode), "GPUI file")
        for row in maps:
            if "/libloom_gpui.so" in row:
                _, perms, _, dev, inode, name = row.split(None, 5)
                check(name == str(path) and re.fullmatch(r"[r-][w-][x-][ps]", perms),
                      "unknown or deleted GPUI image")
                device = os.makedev(*(int(d, 16) for d in dev.split(":")))
                check((device, int(inode)) == (st.st_dev, st.st_ino), "ambiguous GPUI image")
                executable |= perms[2] == "x"
        check(executable, "missing executable GPUI mapping")
        check(hashlib.file_digest(image, "sha256").hexdigest() == library_sha, "wrong loaded GPUI image")
    return pid, st.st_dev, st.st_ino


def close_child(child):
    # EOF before "ready" makes a live observer exit with 42 during cleanup.
    status = child.poll()
    if status is None:
        try:
            child.stdin.close()
            child.wait(timeout=6)
        except (OSError, sp.TimeoutExpired):
            child.terminate()
            try:
                child.wait(timeout=6)
            except sp.TimeoutExpired:
                child.kill()
                child.wait()
    return status


def close_observer(child):
    global stage
    status = close_child(child)
    if status in range(41, 49) or status in range(50, 55):
        stage = status


def response(child, seconds):
    check(select.select([child.stdout], [], [], seconds)[0], "child response timeout")
    line = child.stdout.readline(32)
    check(line.endswith(b"\n"), "child did not confirm the operation")
    return line


def confirm_empty(observer):
    global stage
    check(observer.stdin.write(b"ready\n") == 6, "no observer")
    deadline = time.monotonic() + 85
    reply = response(observer, 85)
    if reply == b"no-text\n":
        # Do not promote a timeout, EOF, arbitrary exit code or malformed reply to 49.
        left = deadline - time.monotonic()
        check(left > 0 and observer.wait(timeout=left) == 49 and time.monotonic() <= deadline
              and observer.stdout.read(1) == b"",
              "unconfirmed missing interface")
        stage = 49
        raise Invalid("text interface unavailable")
    check(reply == b"ready 0\n" and time.monotonic() <= deadline, "no focused empty Search Actions field")


def attach_keyboard(stack, root, observer, keyboard):
    deadline = time.monotonic() + 25
    while True:
        check(observer.poll() is None and time.monotonic() < deadline, "Sway unavailable")
        displays = [p for p in root.glob("wayland-*") if p.is_socket()]
        check(len(displays) <= 1, "multiple displays")
        if displays and any(root.glob("sway-ipc.*.sock")):
            break
        time.sleep(.04)
    path = displays[0]
    info = path.lstat()
    check(path.resolve(strict=True) == path and stat.S_ISSOCK(info.st_mode)
          and info.st_uid == os.getuid(), "private socket required")
    pid = child_pid(observer, "/usr/bin/sway")
    with socket.socket(socket.AF_UNIX) as sock:
        sock.connect(str(path))
        peer, uid, _ = struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        check((peer, uid) == (pid, os.getuid())
              and os.path.samestat(info, path.lstat()), "display owner changed")
        fd = sock.fileno()
        vk = sp.Popen([str(keyboard), str(fd), str(pid)], pass_fds=(fd,), cwd=keyboard.parent,
                      env=dict(CLEAN, HOME=str(keyboard.parent)), stdin=sp.PIPE, stdout=sp.PIPE,
                      stderr=sp.DEVNULL, bufsize=0)
    stack.callback(close_child, vk)
    check(response(vk, 8) == b"mapped\n", "no confirmed US/Neo map")
    return vk


def verify_account(root, pid, timeout, pump=None):
    # This file is made by the completion callback of OfflineAccountSeed.run.
    # It lives only in the fresh private fixture's HOME and identifies this process.
    ready = root / "sample-ready"
    limit = time.monotonic() + timeout
    while not os.path.lexists(ready):
        check(time.monotonic() < limit, "sample is not ready")
        if pump is not None:
            pump()
        time.sleep(.025)
    info = ready.lstat()
    expected = f"search-sample-{pid}".encode("ascii")
    check(stat.S_ISREG(info.st_mode) and info.st_uid == os.getuid() and info.st_nlink == 1
          and not info.st_mode & 0o022 and info.st_size == len(expected)
          and ready.resolve(strict=True) == ready and ready.read_bytes() == expected,
          "wrong sample confirmation")
    return info.st_dev, info.st_ino, info.st_mtime_ns


class SampleSteps:
    # The single-purpose US/Neo fixture can send only these six operations.
    # An acknowledgement means the compositor processed a round trip, not that
    # the client reacted. Only the actual focused field verifies the latter.
    sequence = (("key", (43, 1)), ("modifiers", (0, 0, 0, 1)), ("key", (43, 0)),
                ("modifiers", (0, 0, 0, 0)), ("key", (43, 1)), ("key", (43, 0)))

    def __init__(self, vk, root, pid, marker):
        self.vk, self.root, self.pid, self.marker = vk, root, pid, marker
        self.sent = 0

    def check_alive(self):
        check(self.vk.poll() is None, "test keyboard ended early")

    def send(self, expected):
        global stage
        self.check_alive()
        check(self.sent < len(self.sequence) and self.sequence[self.sent] == expected, "unexpected step")
        stage = 81 + self.sent
        check(self.vk.stdin.write(b"\n") == 1, "keyboard unavailable")
        check(response(self.vk, 3) == f"sent {self.sent + 1}\n".encode("ascii"), "wrong acknowledgement")
        self.sent += 1
        stage = 70 + self.sent

    def finish(self):
        self.check_alive()
        check(self.sent == len(self.sequence), "incomplete keyboard steps")
        check(verify_account(self.root, self.pid, 0) == self.marker, "sample changed")


def cpu_point(pid):
    # Only the previously verified Telegram process, including its threads.
    begin = time.monotonic_ns()
    line = Path(f"/proc/{pid}/stat").read_bytes()
    end = time.monotonic_ns()
    check(end - begin <= 25_000_000 and line.startswith(f"{pid} (".encode()), "CPU snapshot")
    fields = line.rsplit(b") ", 1)[1].split()  # field 3, then utime=14, stime=15, starttime=22
    return (begin + end) // 2, int(fields[11]) + int(fields[12]), int(fields[19])


def capture_pair(observer, steps, count, mode, root):
    # Two fixed attempts. Refuse an unsuitable frame, never wait for a better one.
    previous = None
    for slot in ("crop1", "crop2"):
        before = count()
        if mode == "B":
            check(3 <= before <= 8 and (previous is None or before == previous[0]),
                  "unstable stopped repeat")
        cmd = slot.encode("ascii") + b"\n"
        check(observer.stdin.write(cmd) == 6 and response(observer, 4) == b"crop\n", "no field image")
        steps.check_alive()
        after = count()
        check(mode == "A" or after == before, "repeat changed during capture")

        # The observer removes two pixels on each side and caps width at 320.
        # Check the actual PPM before accepting this pair. The exporter still checks the pixels.
        path = root / slot
        check(path.resolve(strict=True) == path and path.is_file(), "unverified field frame")
        with path.open("rb") as frame:
            header = frame.read(14)
        match = re.fullmatch(rb"P6\n([1-9][0-9]{2}) ([1-9][0-9])\n255\n", header)
        check(match is not None, "unusable field header")
        w, h = map(int, match.groups())
        check(140 <= w <= 320 and 20 <= h <= 68 and path.stat().st_size == len(header) + w*h*3,
              "unusable field size")
        check(previous is None or previous[1:] == (w, h), "field size changed")
        previous = (before, w, h)
        if slot == "crop1":
            time.sleep(.75)


def measure(observer, vk, steps, pid, mode, root):
    def idle():
        # No AT-SPI polling, CPU profiler or keyboard activity during the sample.
        before = count()
        start, ticks, birth = cpu_point(pid)
        time.sleep(8)
        end, final, born = cpu_point(pid)
        growth = count() - before
        check(birth == born and ticks <= final and 8_000_000_000 <= end-start <= 8_500_000_000,
              "invalid CPU interval")
        return final - ticks, end - start, growth

    def count():
        check(vk.poll() is None and observer.stdin.write(b"read\n") == 5, "observer unavailable")
        line = response(observer, 3)
        check(re.fullmatch(rb"read [0-9]{1,3}\n", line), "invalid observer reply")
        steps.check_alive()
        return int(line.split()[1])

    def press(*, first=False):
        before = count()
        check(not first or before == 0, "field changed before the first key")
        steps.send(("key", (43, 1)))
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            held = count() - before
            if held >= 3:
                return held
            time.sleep(.05)
        raise Invalid("no sustained US repeat")

    def interval():
        # A fixed drain interval avoids waiting for the bug to become quiet.
        released = time.monotonic()
        time.sleep(.25)
        start = time.monotonic()
        check(start - released <= .35, "late first sample")
        values = []
        for i in range(21):
            target = start + i * .05
            time.sleep(max(0, target - time.monotonic()))
            values.append(count())
            check(time.monotonic() - target < .1, "slow AT-SPI sample")
        return (values[10] - values[0], values[20] - values[10]), values[20]

    global stage
    initial = press(first=True)
    samples = []
    for event in [("modifiers", (0, 0, 0, 1)), ("key", (43, 0)), ("modifiers", (0, 0, 0, 0))]:
        samples.append(count())  # Same focused field before each protocol step.
        steps.send(event)
    stage = 77
    stale, after = interval()
    before = samples[0]  # Before US to Neo, then the last sample after returning to US.
    check(initial <= before and before + sum(stale) <= after, "inconsistent field counts")
    stage = 78
    stale_cpu = idle()
    # The first four compositor round trips and the CPU sample have finished.
    stage = 79
    capture_pair(observer, steps, count, mode, root)
    stage = 80
    fresh = press()
    steps.send(("key", (43, 0)))
    control, _ = interval()
    stage = 87
    normal_cpu = idle()
    steps.check_alive()
    return initial, stale, fresh, control, before, after, (os.sysconf('SC_CLK_TCK'), *stale_cpu, *normal_cpu)


def run(mode, binary, library_sha, xml):
    global stage
    if mode == "--services-only":
        check(binary is None and library_sha is None, "unexpected application")
    else:
        check(mode in ("A", "B") and re.fullmatch("[0-9a-f]{64}", library_sha), "invalid variant or SHA")
        check(binary.name == "Telegram" and os.access(binary, os.X_OK), "Telegram required")
        telegram_sha = digest(binary)
    with ExitStack() as stack:
        def directory():
            return Path(stack.enter_context(tempfile.TemporaryDirectory(dir="/tmp", prefix="tgci_")))

        stage = 31
        keyboard = build_keyboard(directory(), xml)
        root = directory()
        stage = 32
        operation = "--observe-services" if binary is None else "--observe"
        observer = sp.Popen(["/usr/bin/python3", "-I", "-B", str(Path(__file__).resolve()),
                             operation, str(binary) if binary is not None else "-", str(root)], env=CLEAN, cwd=root,
                            stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.DEVNULL, close_fds=True, bufsize=0)
        stack.callback(close_observer, observer)
        vk = attach_keyboard(stack, root, observer, keyboard)
        if binary is None:
            stage = 33
            check(observer.stdin.write(b"ready\n") == 6 and response(observer, 12) == b"services ready\n",
                  "service preflight failed")
            check(vk.poll() is None, "virtual keyboard unavailable")
            # No key events. The keyboard is still waiting for the first newline.
            vk.stdin.close()
            check(vk.wait(timeout=4) == 4, "unexpected keyboard state")
            observer.stdin.close()
            check(observer.wait(timeout=12) == 0, "service shutdown failed")
            print("services ready")
            return
        stage = 34
        confirm_empty(observer)
        stage = 36
        loaded = loaded_library(observer, binary, library_sha)
        stage = 60
        marker = verify_account(root, loaded[0], 8)
        steps = SampleSteps(vk, root, loaded[0], marker)
        stage = 37
        initial, stale, fresh, control, before, after, cpu = measure(observer, vk, steps, loaded[0], mode, root)
        stage = 38
        check(loaded_library(observer, binary, library_sha) == loaded and digest(binary) == telegram_sha,
              "client or library changed")
        steps.finish()
        frames = []
        for slot in ("crop1", "crop2"):
            path = root / slot
            check(path.resolve(strict=True) == path and path.is_file() and path.stat().st_size <= 65536,
                  "unverified field frame")
            frames.append(path.read_bytes())
        vk.stdin.close()
        check(vk.wait(timeout=4) == 0, "keyboard did not finish")
        observer.stdin.close()
        check(observer.wait(timeout=12) == 0, "observer did not finish")
    print("sample-ready=1 compositor-steps=6")
    print(f"{mode} sample=confirmed Telegram={telegram_sha} GPUI={library_sha} held={initial},{fresh} slashes_before={before} slashes_after={after} "
          f"growth_2x500ms={stale} ordinary_2x500ms={control}")
    print("cpu", *cpu)
    import base64
    check(stat.S_ISFIFO(os.fstat(1).st_mode), "expected private capture pipe")
    for frame in frames:
        print("field", base64.b64encode(frame).decode("ascii"))
    check(control == (0, 0), "normal release did not stop repeat")
    check(min(stale) >= 2 if mode == "A" else stale == (0, 0), "variant not confirmed")


def main():
    check(sys.platform == "linux" and sys.flags.isolated and os.getuid() == os.geteuid() != 0,
          "isolated unprivileged Linux CI required")
    check(os.environ.get("CI") == "true" and set(os.environ) <= {*CLEAN, "LC_CTYPE", "LC_ALL"}
          and all(name == "lo" for _, name in socket.if_nameindex()), "clean offline CI required")
    os.umask(0o077)
    if len(sys.argv) == 4 and sys.argv[1] == "--observe":
        return observe(Path(sys.argv[2]), Path(sys.argv[3]))
    if len(sys.argv) == 4 and sys.argv[1:3] == ["--observe-services", "-"]:
        return observe(None, Path(sys.argv[3]))
    if len(sys.argv) == 3 and sys.argv[1] == "--services-only":
        run("--services-only", None, None, Path(sys.argv[2]))
        return 0
    check(len(sys.argv) == 5, "expected A|B /path/Telegram GPUI_SHA256 /path/virtual.xml")
    run(sys.argv[1], Path(sys.argv[2]), sys.argv[3], Path(sys.argv[4]))
    return 0


if __name__ == "__main__":
    stage = 2
    try:
        sys.exit(main())
    except Invalid as exc:
        print("inconclusive:", exc, file=sys.stderr)
    except Exception:
        print("inconclusive: missing dependency, startup or private protocol failure", file=sys.stderr)
    sys.exit(stage)
