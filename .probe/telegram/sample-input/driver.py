"""Offline Linux CI only. Compare a focused Telegram sample field with client keyboard events."""

from contextlib import ExitStack
import hashlib
import importlib.util
import io
import os
from pathlib import Path
import queue
import re
import select
import socket
import stat
import struct
import subprocess as sp
import sys
import tempfile
import threading
import time


BASE = Path(__file__).resolve().parents[1]
CLEAN = {"CI": "true", "LANG": "C.UTF-8", "PATH": "/usr/bin:/bin"}
OBSERVER = BASE / "sample-input/observer.py"
SOURCE = BASE / "sway-final/.probe/wayland-sway/keyboard.c"
OBS_SHA = "81498093c73b3fab64412f159577e84c0915f361c750e49ec9f332070f78255c"
KEY_SHA = "5a7c7f5adbe17f6cdcc04f42a115130cb2e60b2a9cffd61566f8f9f114a448ef"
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
    # The sole change inside this child is a private stderr pipe on its own Telegram.
    check(all(stat.S_ISFIFO(os.fstat(fd).st_mode) for fd in (0, 1, 2)), "private pipes required")
    check((binary is None or binary.name == "Telegram") and digest(OBSERVER) == OBS_SHA, "observer version")
    spec = importlib.util.spec_from_file_location("private_observer", OBSERVER)
    obs = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(obs)
    spawn = obs.spawn

    def traced(stack, cmd, env):
        if cmd[0] != str(binary):
            return spawn(stack, cmd, env)
        check("WAYLAND_DISPLAY" in env and env["XDG_RUNTIME_DIR"] == str(root), "private display")
        app = sp.Popen(cmd, env=dict(env, WAYLAND_DEBUG="client"), cwd=root,
                       stdin=sp.DEVNULL, stdout=sp.DEVNULL, stderr=2, close_fds=True)
        stack.callback(obs.stop, app)
        return app

    obs.spawn = traced
    sys.argv = [str(OBSERVER), "--services-only" if binary is None else str(binary), str(root)]
    return obs.main()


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
    if status in range(41, 49):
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


# libwayland traces from only this Telegram, never retained or forwarded verbatim.
EVENT = re.compile(rb"(?:\[ *[0-9]+\.[0-9]{3}\] +)?wl_keyboard[@#]([1-9][0-9]*)\.(\w+)\(([^()\r\n]*)\)\s*$")
START = {"keymap", "enter", "repeat_info", "modifiers"}


OFFLINE = b"OfflineAccountSeed: switched to the offline account"


def uints(args, size):
    check(len(args) == size and all(re.fullmatch(rb"[0-9]{1,10}", v) for v in args),
          "wrong keyboard arguments")
    numbers = tuple(map(int, args))
    check(all(v <= 0xffffffff for v in numbers), "invalid keyboard integer")
    return numbers


def decode_event(line):
    # libwayland logs discarded events for destroyed proxies before skipping dispatch.
    m = EVENT.fullmatch(line)
    if not m:
        check(not re.search(rb"wl_keyboard[@#]\d+\.", line), "unknown keyboard event format")
        return None
    device, name, data = m.groups()
    name = name.decode("ascii")
    args = [item.strip() for item in data.split(b",")]
    if name == "keymap":
        check(len(args) == 3 and args[0] == b"1" and re.fullmatch(rb"fd [0-9]+", args[1])
              and uints(args[2:], 1)[0] > 0, "XKB map")
        state = ()
    elif name == "enter":
        check(len(args) == 3 and re.fullmatch(rb"wl_surface[@#][1-9][0-9]*", args[1])
              and args[2] == b"array[0]", "unexpected surface or keys at focus")
        uints(args[:1], 1)
        state = ()
    elif name == "repeat_info":
        state = uints(args, 2)
    elif name == "key":
        # wl_keyboard.key(serial, time, key, state)
        state = uints(args, 4)[2:]
        check(state[1] in (0, 1), "unexpected key state")
    elif name == "modifiers":
        # wl_keyboard.modifiers(serial, depressed, latched, locked, group)
        state = uints(args, 5)[1:]
    else:
        raise Invalid("keyboard left or changed")
    return int(device), name, state


# GPUI calls get_text_input on the same wl_seat just after get_keyboard.
# Loom's layout and activation observers may each bind another keyboard.
# The process trace does not identify connections. Reject ambiguous object
# numbers, extra text bindings and all invalid or unregistered keyboard events.
OUT = rb"(?:\[ *[0-9]+\.[0-9]{3}\] +)? *-> +"
KB_BIND = re.compile(OUT + rb"wl_seat[@#]([1-9]\d*)\.get_keyboard\(new id wl_keyboard[@#]([1-9]\d*)\)\s*$")
TI_BIND = re.compile(OUT + rb"zwp_text_input_manager_v3[@#][1-9]\d*\.get_text_input\("
                     rb"new id zwp_text_input_v3[@#][1-9]\d*, wl_seat[@#]([1-9]\d*)\)\s*$")


class KeyboardRoute:
    def __init__(self):
        self.seats = {}
        self.main = None
        self.pending = []
        self.auxiliary_seen = False
        self.map_size = None
        self.primary_start = set()
        self.additional = 0
        self.pairs = 0
        self.pair_pending = False

    def feed(self, line):
        if b".get_keyboard(" in line:
            m = KB_BIND.fullmatch(line)
            check(m, "keyboard binding format")
            seat, device = uints(m.groups(), 2)
            check(len(self.seats) < 4 and device not in self.seats and seat not in self.seats.values(),
                  "ambiguous keyboard binding")
            if self.main is not None and "enter" not in self.primary_start:
                self.additional += 1
            self.seats[device] = seat
            return ()
        if b".get_text_input(" in line:
            m = TI_BIND.fullmatch(line)
            check(m, "text input binding format")
            seat, = uints(m.groups(), 1)
            check(self.main is None and seat in self.seats.values(), "ambiguous text input seat")
            self.main = next(k for k, v in self.seats.items() if v == seat)
            saved, self.pending = self.pending, []
            return tuple(msg for msg in saved if self.relevant(msg))
        event = decode_event(line)
        if event is None:
            return ()
        check(event[0] in self.seats, "unbound keyboard")
        if event[1] == "keymap":
            # Only the declared map size, never the keymap or descriptor.
            size = int(EVENT.fullmatch(line)[3].rsplit(b",", 1)[1])
            check(self.map_size in (None, size), "XKB map")
            self.map_size = size
        if self.main is None:
            check(len(self.pending) < 32 and event[1] in START, "invalid before text input")
            self.pending.append(event)
            return ()
        return (event,) if self.relevant(event) else ()

    def relevant(self, event):
        if event[0] == self.main:
            _, kind, state = event
            # When adding another keyboard wlroots can replay the map and
            # repeat settings to the first one. No resets after focus.
            if self.pair_pending:
                check((kind, state) == ("repeat_info", (10, 300)), "unpaired keyboard startup")
                self.pair_pending = False
                self.pairs += 1
                return False
            if (kind == "keymap" and self.pairs < self.additional and
                    self.primary_start == {"keymap", "repeat_info"}):
                self.pair_pending = True
                return False
            self.primary_start.add(kind)
            return True
        # A second observer can never satisfy a step of the primary trace.
        device, kind, state = event
        check(device in self.seats and kind in START | {"key"}, "unknown observer")
        if kind == "key":
            check(state[0] == 43, "unexpected observer key")
        self.auxiliary_seen = True
        return False


def filter_events(stream, events, seeded, faults, route):
    reader = io.BufferedReader(stream)
    try:
        for line in reader:
            if line.rstrip().endswith(OFFLINE):
                check(not seeded.is_set(), "sample account restarted")
                seeded.set()
            for event in route.feed(line):
                events.put(event)
    except (Invalid, ValueError, OSError) as exc:
        if faults is not None:
            # No log data, device numbers, key values or exception text leave this thread.
            if isinstance(exc, Invalid):
                faults.append({
                    "keyboard binding format": 96,
                    "text input binding format": 97,
                    "ambiguous keyboard binding": 98,
                    "ambiguous text input seat": 99,
                    "unbound keyboard": 100,
                    "invalid before text input": 101,
                    "unexpected observer key": 102,
                    "unpaired keyboard startup": 105,
                    "sample account restarted": 62,
                    "unknown keyboard event format": 63,
                    "keyboard left or changed": 64,
                    "XKB map": 65,
                    "unexpected surface or keys at focus": 66,
                }.get(str(exc), 67))
            else:
                faults.append(68)
    finally:
        events.put(None)
        # Report the failure immediately. Keep the writer alive for its own
        # bounded shutdown, discarding all subsequent bytes without parsing.
        try:
            while reader.read(8192):
                pass
        except (OSError, ValueError):
            pass


def readiness_exit(trace, exc):
    # Only after the empty field was confirmed. All checks still fail closed.
    reason = str(exc)
    if reason == "lost keyboard, focus or protocol trace":
        return trace.faults[0] if trace.faults else 61
    if reason == "missing client keyboard event":
        if trace.route.main is None:
            return 103 if trace.route.seats else 104
        flags = ("keymap", "enter", "repeat_info", "modifiers")
        return 80 + sum(1 << i for i, name in enumerate(flags) if name not in trace.seen)
    if reason == "unexpected initial keyboard state":
        return {"key": 71, "repeat_info": 72, "modifiers": 73}.get(trace.last_kind, 74)
    return {
        "no offline sample account confirmation": 60,
        "keyboard changed": 69,
        "keyboard reset": 70,
        "unexpected client keyboard event": 75,
    }.get(reason, 35)


class ClientTrace:
    def __init__(self, observer):
        self.events = queue.Queue(maxsize=128)
        self.seeded = threading.Event()
        self.faults = []
        self.route = KeyboardRoute()
        self.last_kind = None
        threading.Thread(target=filter_events, args=(observer.stderr, self.events, self.seeded, self.faults, self.route),
                         daemon=True).start()
        self.device = None
        self.seen = set()
        self.group = 0

    def next(self, until):
        try:
            event = self.events.get(timeout=max(0, until - time.monotonic()))
        except queue.Empty:
            raise Invalid("missing client keyboard event") from None
        check(event is not None, "lost keyboard, focus or protocol trace")
        device, name, state = event
        self.last_kind = name
        if self.device is None:
            self.device = device
        check(device == self.device, "keyboard changed")
        return name, state

    def ready(self):
        check(self.seeded.wait(4), "no offline sample account confirmation")
        self.expect_keyboard()

    def expect_keyboard(self):
        deadline = time.monotonic() + 3
        expected = {"keymap": (), "enter": (), "repeat_info": (10, 300), "modifiers": (0, 0, 0, 0)}
        while self.seen != START:
            name, state = self.next(deadline)
            check(expected.get(name) == state, "unexpected initial keyboard state")
            check(name not in self.seen or name == "modifiers", "keyboard reset")
            self.seen.add(name)
        self.quiet()

    def unchanged(self, event):
        return event == ("modifiers", (0, 0, 0, self.group))

    def quiet(self):
        while not self.events.empty():
            check(self.unchanged(self.next(0)), "unexpected client keyboard event")

    def step(self, vk, target):
        self.quiet()
        check(vk.poll() is None and vk.stdin.write(b"\n") == 1, "keyboard unavailable")
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            event = self.next(deadline)
            if event == target:
                if target[0] == "modifiers":
                    self.group = target[1][-1]
                return
            check(self.unchanged(event), "client keyboard events out of order")
        raise Invalid("no keyboard acknowledgement")


def cpu_point(pid):
    # Only the previously verified Telegram process, including its threads.
    begin = time.monotonic_ns()
    line = Path(f"/proc/{pid}/stat").read_bytes()
    end = time.monotonic_ns()
    check(end - begin <= 25_000_000 and line.startswith(f"{pid} (".encode()), "CPU snapshot")
    fields = line.rsplit(b") ", 1)[1].split()  # field 3, then utime=14, stime=15, starttime=22
    return (begin + end) // 2, int(fields[11]) + int(fields[12]), int(fields[19])


def capture_pair(observer, trace, count, mode, root):
    # Two fixed attempts. Refuse an unsuitable frame, never wait for a better one.
    previous = None
    for slot in ("crop1", "crop2"):
        before = count()
        if mode == "B":
            check(3 <= before <= 8 and (previous is None or before == previous[0]),
                  "unstable stopped repeat")
        cmd = slot.encode("ascii") + b"\n"
        check(observer.stdin.write(cmd) == 6 and response(observer, 4) == b"crop\n", "no field image")
        trace.quiet()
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


def measure(observer, vk, trace, pid, mode, root):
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
        trace.quiet()
        return int(line.split()[1])

    def press(*, first=False):
        before = count()
        check(not first or before == 0, "field changed before the first key")
        trace.step(vk, ("key", (43, 1)))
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

    initial = press(first=True)
    samples = []
    for event in [("modifiers", (0, 0, 0, 1)), ("key", (43, 0)), ("modifiers", (0, 0, 0, 0))]:
        samples.append(count())  # Same focused field before each protocol step.
        trace.step(vk, event)
    stale, after = interval()
    before = samples[0]  # Before US to Neo, then the last sample after returning to US.
    check(initial <= before and before + sum(stale) <= after, "inconsistent field counts")
    stale_cpu = idle()
    # Only after trace.ready(), both stale intervals and the CPU sample.
    capture_pair(observer, trace, count, mode, root)
    fresh = press()
    trace.step(vk, ("key", (43, 0)))
    control, _ = interval()
    normal_cpu = idle()
    trace.quiet()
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
                            stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.PIPE, close_fds=True, bufsize=0)
        stack.callback(close_observer, observer)
        trace = ClientTrace(observer)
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
        try:
            confirm_empty(observer)
            stage = 35
            try:
                trace.ready()
            except Invalid as exc:
                stage = readiness_exit(trace, exc)
                raise
        except Exception:
            print("seed-seen=1" if trace.seeded.is_set() else "seed-seen=0", flush=True)
            raise
        print(f"auxiliary={int(trace.route.auxiliary_seen)}", flush=True)
        stage = 36
        loaded = loaded_library(observer, binary, library_sha)
        stage = 37
        initial, stale, fresh, control, before, after, cpu = measure(observer, vk, trace, loaded[0], mode, root)
        stage = 38
        check(loaded_library(observer, binary, library_sha) == loaded and digest(binary) == telegram_sha,
              "client or library changed")
        trace.quiet()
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
