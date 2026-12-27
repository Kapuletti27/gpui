"""Linux-only BKSL regression check. The only seat belongs to a new headless Sway."""
from contextlib import ExitStack
from pathlib import Path
from hashlib import sha256
import os
import select
import shlex
import signal
import socket
import struct
import subprocess as sp
import sys
import tempfile
import time


def require(ok, message):
    if not ok:
        print("INCONCLUSIVE: " + message, file=sys.stderr)
        raise SystemExit(2)


def stop(child):
    if child.poll() is None:
        child.terminate()
        try:
            child.wait(3)
        except sp.TimeoutExpired:
            child.kill()
            child.wait()


def check_trace(rows, kb, first, fresh):
    down, release, up = [f"key {kb} 43 {s}" for s in ("Pressed US", "Released Neo", "Released US")]
    neo, us = f"group {kb} 1", f"group {kb} 0"
    require(down in rows, "no initial US press")
    start = rows.index(down)
    require(not any(s.startswith(("key ", "timer ", "arm ", "text ")) for s in rows[:start]),
            "unexpected input before the first press")
    snapshots = [s for s in rows[:start] if s.startswith(("group ", "modifiers "))]
    require(snapshots and snapshots[-1] == us, "initial US group or zero masks not confirmed")
    edits = [s for s in rows if s.startswith("text ")]
    require(edits == [f"text {i+1} true" for i in range(len(edits))],
            "unexpected edit in the empty buffer")

    # Duplicate snapshots of the current group do not change the keyboard or focus.
    group = us
    flow, blocks = [], []
    for row in rows[start:]:
        if row in (neo, us):
            if row == group:
                continue
            group = row
        if row.startswith(("arm ", "timer ", "text ")):
            blocks[-1].append("text" if row.startswith("text ") else row)
        else:
            flow.append(row)
            blocks.append([])
    require(flow == [down, neo, release, us, down, up],
            f"keymap, focus or key sequence changed: {flow}")
    initial, held_neo, released_neo, restored, control, after_up = blocks
    require(first.isdecimal() and fresh.isdecimal() and int(fresh) == int(first) + 1,
            "the fresh press did not start the next timer")

    def ticks(block, seq, inserts):
        # Linux delivers replace_text_in_range synchronously inside handle_input.
        timer = f"timer {kb} 43 {seq}"
        tick = [f"{timer} active"] + (["text"] if inserts else []) + [f"{timer} done"]
        count = block.count(tick[0])
        require(block == tick * count, f"unexpected callbacks for timer {seq}: {block}")
        return count

    # On the broken build a still-active timer is superseded by the fresh press.
    # It must not be counted as the fresh timer or as a successful key release.
    stopped = released_neo + restored == [f"timer {kb} 43 {first} drop true"]
    if not stopped:
        require(control[2:3] == [f"timer {kb} 43 {first} drop false"],
                "stale timer did not expire after the fresh press")
        control = control[:2] + control[3:]
    for block, seq in ((initial, first), (control, fresh)):
        require(block[:2] == [f"arm {kb} 43 {seq}", "text"], f"missing press for timer {seq}")
        require(ticks(block[2:], seq, True) >= 2, f"missing active repeats for timer {seq}")
    ticks(held_neo, first, False)
    require(after_up == [f"timer {kb} 43 {fresh} drop true"],
            "fresh timer did not stop on ordinary release")

    # The old timer can expire on either side of the switch back to US.
    if stopped:
        stale = 0
    else:
        ticks(released_neo, first, False)
        stale = ticks(restored, first, True)
        require(stale > 0, "no old timer cancellation or stale insertion before the fresh press")
    print(" -> ".join(flow))
    print(f"extra backslashes after release: {stale}")
    return 10 if stale else 0


def run(root, stack, example, xml):
    require(not any(os.environ.get(v) for v in (
        "DISPLAY", "WAYLAND_DISPLAY", "WAYLAND_SOCKET", "SWAYSOCK", "I3SOCK", "XAUTHORITY",
        "DBUS_SESSION_BUS_ADDRESS", "DBUS_SYSTEM_BUS_ADDRESS")), "ambient display or bus")
    require(root.stat().st_uid == os.getuid() and root.stat().st_mode & 0o777 == 0o700,
            "runtime directory must be private")
    work = Path(__file__).resolve().parent.parent
    require(work.stat().st_uid == os.getuid() and work.stat().st_mode & 0o777 == 0o700,
            "package tree must have a private parent")
    usr = work / "overlay/usr"
    lib = usr / "lib/x86_64-linux-gnu"
    scanner = usr / "bin/wayland-scanner"
    compositor = usr / "bin/sway"
    for tool in (scanner, compositor):
        require(tool.resolve(strict=True) == tool and os.access(tool, os.X_OK),
                "missing local executable or unexpected symlink")
    require(example == work / "target/debug/examples/input", "unexpected client")
    fonts = root / "fonts.conf"
    fonts.write_text(f"<fontconfig><dir>{usr}/share/fonts</dir>"
                     f"<cachedir>{root}/font-cache</cachedir></fontconfig>")
    # Both bus addresses deliberately point at an absent private socket.
    bus = f"unix:path={root}/no-bus"
    env = dict(PATH="/usr/bin:/bin", HOME=str(root), XDG_RUNTIME_DIR=str(root),
               XDG_CONFIG_HOME=str(root / "cfg"), XDG_CACHE_HOME=str(root / "cache"),
               XDG_DATA_DIRS=str(usr / "share"), XDG_CONFIG_DIRS=str(root / "cfg"),
               DBUS_SESSION_BUS_ADDRESS=bus, DBUS_SYSTEM_BUS_ADDRESS=bus,
               LD_LIBRARY_PATH=str(lib), LIBRARY_PATH=str(lib),
               CPATH=f"{usr}/include:{usr}/include/x86_64-linux-gnu",
               PKG_CONFIG_PATH=f"{lib}/pkgconfig:{usr}/share/pkgconfig",
               XKB_CONFIG_ROOT=str(usr / "share/X11/xkb"), FONTCONFIG_FILE=str(fonts),
               XDG_SESSION_TYPE="wayland", LANG="C.UTF-8")
    children = []

    def start(args, **kwargs):
        kwargs.setdefault("stdin", sp.DEVNULL)
        child = sp.Popen(args, env=kwargs.pop("env", env), cwd=root, **kwargs)
        stack.callback(stop, child)
        children.append(child)
        return child

    def live():
        for child in children:
            require(child.poll() is None, f"{child.args[0]} exited ({child.returncode})")

    def until(test, name):
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            live()
            if test():
                return
            time.sleep(0.03)
        require(False, "timeout waiting for " + name)

    for kind, name in [("client-header", "virtual.h"), ("private-code", "virtual.c")]:
        sp.run([scanner, kind, xml, root / name], env=env, check=True)
    flags = sp.check_output(["pkg-config", "--cflags", "--libs", "wayland-client", "xkbcommon"],
                            env=env, text=True)
    source = Path(__file__).resolve().with_name("keyboard.c")
    sp.run(["cc", "-std=c11", "-I.", source, "virtual.c", "-o", "keyboard", *shlex.split(flags)],
           cwd=root, env=env, check=True)
    (root / "config").write_text("xwayland disable\nseat seat0 fallback true\n"
                                 "input type:keyboard repeat_rate 10\ninput type:keyboard repeat_delay 300\n")
    sway = start([compositor, "-c", str(root / "config")], env=dict(
        env, WLR_BACKENDS="headless", WLR_HEADLESS_OUTPUTS="1", WLR_RENDERER="pixman"))
    sockets = lambda: [p for p in root.glob("wayland-*") if p.is_socket()]
    until(sockets, "private Wayland socket")
    require(len(sockets()) == 1, "ambiguous Wayland socket")
    display = sockets()[0]
    require(display.resolve(strict=True) == display and display.stat().st_uid == os.getuid(),
            "unexpected Wayland socket path or owner")
    identity = display.stat()

    def private_display():
        live()
        require(not display.is_symlink() and display.is_socket()
                and os.path.samestat(identity, display.stat()) and sockets() == [display],
                "the private Wayland socket changed")

    private_display()
    with socket.socket(socket.AF_UNIX) as sock:
        sock.connect(str(display))
        pid, uid, _ = struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        require((pid, uid) == (sway.pid, os.getuid()), "socket does not belong to this Sway")
        vk = start(["./keyboard", str(sock.fileno()), str(pid)], pass_fds=(sock.fileno(),),
                   stdin=sp.PIPE, stdout=sp.PIPE)
    require(select.select([vk.stdout], [], [], 8)[0] and vk.stdout.readline() == b"mapped\n",
            "cannot load one repeating US/Neo BKSL map or virtual keyboard protocol missing")
    trace = root / "probe.log"
    log = stack.enter_context(trace.open("wb"))
    private_display()
    start([example], env=dict(env, WAYLAND_DISPLAY=display.name, GPUI_RENDERER="cpu"), stderr=log)

    def events():
        private_display()
        lines = trace.read_bytes().split(b"\n")[:-1]
        return [line[4:].decode("ascii") for line in lines if line.startswith(b"NEO ")]

    def step():
        private_display()
        vk.stdin.write(b"\n")
        vk.stdin.flush()

    until(lambda: "ready" in events() and any(s.startswith("enter ") for s in events()), "focus")
    kb = next(s.split()[1] for s in reversed(events()) if s.startswith("enter "))
    until(lambda: f"map {kb}" in events() and any(s.startswith(f"rate {kb} ") for s in events()),
          "keymap and repeat rate")
    rate = [s.split() for s in events() if s.startswith(f"rate {kb} ")]
    require(rate and int(rate[-1][2]) >= 5, "missing or slow repeat")
    down, release, up = [f"key {kb} 43 {s}" for s in ("Pressed US", "Released Neo", "Released US")]
    neo, us = f"group {kb} 1", f"group {kb} 0"

    def press(label):
        start = len(events())
        step()
        until(lambda: down in events()[start:], label + " down")
        index = events().index(down, start)
        arm = f"arm {kb} 43 "
        until(lambda: any(s.startswith(arm) for s in events()[index:]), label + " timer")
        seq = next(s[len(arm):] for s in events()[index:] if s.startswith(arm))
        until(lambda: events()[index:].count(f"timer {kb} 43 {seq} done") >= 2, label + " repeats")
        require(sum(s.startswith("text ") for s in events()[index:]) >= 3,
                label + " did not insert three backslashes")
        return seq

    first = press("initial US")
    step()
    until(lambda: neo in events()[events().index(down):], "group Neo")
    step()
    until(lambda: release in events(), "BKSL released as ISO_Level3_Shift")
    released = events().index(release)
    step()
    until(lambda: us in events()[released:], "US restored")
    restored = events().index(us, released)
    until(lambda: f"timer {kb} 43 {first} drop true" in events()[released:]
          or f"timer {kb} 43 {first} done" in events()[restored:], "old timer after release")
    time.sleep(1)
    fresh = press("fresh US")
    step()
    until(lambda: up in events(), "normal US release")
    normal = events().index(up)
    until(lambda: f"timer {kb} 43 {fresh} drop true" in events()[normal:], "fresh timer cancellation")
    time.sleep(1)
    return check_trace(events(), kb, first, fresh)


if __name__ == "__main__":
    require(sys.platform == "linux" and os.geteuid() != 0 and len(sys.argv) == 3,
            "run.py PATH/TO/examples/input PATH/TO/virtual-keyboard-unstable-v1.xml as a Linux user")
    binary, protocol = (Path(arg).resolve(strict=True) for arg in sys.argv[1:])
    require(binary.name == "input" and binary.parent.name == "examples", "use the GPUI input example")
    require(sha256(protocol.read_bytes()).hexdigest() == "7ad7870003ecd592cae47dc19d277a609b7f18fd7b7be012623cf3225a7294f5",
            "use the pinned virtual-keyboard XML with LF line endings")

    def terminated(signum, _frame):
        raise SystemExit(128 + signum)

    signal.signal(signal.SIGTERM, terminated)
    with tempfile.TemporaryDirectory(prefix="gpui-neo-", dir="/tmp") as tmp:
        root = Path(tmp)
        try:
            with ExitStack() as stack:
                sys.exit(run(root, stack, binary, protocol))
        finally:
            trace = root / "probe.log"
            if trace.is_file():
                for line in trace.read_bytes().splitlines():
                    if line.startswith(b"NEO "):
                        print(line.decode("ascii", "replace"), flush=True)
