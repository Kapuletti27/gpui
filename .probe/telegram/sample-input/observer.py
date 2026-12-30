"""Observe an empty-fixture Telegram sample on a disposable Linux runner."""

from contextlib import ExitStack
import json
import os
from pathlib import Path
import re
import signal
import socket
import stat
import struct
import subprocess
import sys
import time


class Refused(Exception):
    """All failure descriptions are fixed strings. Never report field contents."""


class NoText(Refused):
    pass


def require(ok, reason):
    if not ok:
        raise Refused(reason)


def count_backslashes(text, previous):
    require(isinstance(text, str) and len(text) < 256, "invalid or saturated field")
    require(text == "\\" * len(text), "unexpected field contents")
    require(len(text) >= previous, "text disappeared")
    return len(text)


def address_path(address, root):
    match = re.fullmatch(r"unix:path=([A-Za-z0-9_./-]+)(?:,guid=[0-9a-f]{32})?", address)
    require(match is not None, "AT-SPI bus is not a private filesystem socket")
    path = Path(match[1])
    require(path.is_absolute() and path.is_relative_to(root) and ".." not in path.parts,
            "AT-SPI bus escaped the test directory")
    return path


def own_socket(path, pid=None):
    info = path.lstat()
    require(path.resolve(strict=True) == path and stat.S_ISSOCK(info.st_mode)
            and info.st_uid == os.getuid(), "unsafe socket")
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(1)
        client.connect(str(path))
        peer, uid, _ = struct.unpack("3i", client.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
    require(peer > 0 and uid == os.getuid() and (pid is None or pid == peer), "wrong socket peer")
    return info.st_dev, info.st_ino, peer


def wait_for(probe, reason, seconds=15):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        result = probe()
        if result is not None:
            return result
        time.sleep(0.04)
    raise Refused(reason)


def stop(child):
    if child.poll() is not None:
        return
    child.terminate()
    try:
        child.wait(timeout=4)
    except subprocess.TimeoutExpired:
        child.kill()
        child.wait()


def spawn(stack, command, env):
    child = subprocess.Popen(command, env=env, cwd=env["HOME"], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True)
    stack.callback(stop, child)
    return child


def private_bus(stack, root, env):
    path = root / "session"
    address = "unix:path=" + str(path)
    bus = spawn(stack, ["/usr/bin/dbus-daemon", "--session", "--nofork", "--nopidfile",
                        "--address=" + address], env)
    wait_for(lambda: True if path.is_socket() else None, "private session did not start")
    identity = own_socket(path, bus.pid)
    # Import GI only inside this dedicated process with a fresh session address.
    env["DBUS_SESSION_BUS_ADDRESS"] = address
    os.environ.clear()
    os.environ.update(env)
    import gi
    gi.require_version("Atspi", "2.0")
    from gi.repository import Gio, GLib

    connection = Gio.bus_get_sync(Gio.BusType.SESSION)

    def call(interface, method, arguments):
        return connection.call_sync("org.a11y.Bus", "/org/a11y/bus", interface, method, arguments,
                                    None, Gio.DBusCallFlags.NONE, 5000, None)

    call("org.freedesktop.DBus.Properties", "Set",
         GLib.Variant("(ssv)", ("org.a11y.Status", "IsEnabled", GLib.Variant("b", True))))
    a11y = call("org.a11y.Bus", "GetAddress", None).unpack()[0]
    access_path = address_path(a11y, root)
    access_identity = own_socket(access_path)
    require(access_path != path and access_identity != identity, "missing private accessibility bus")
    env["AT_SPI_BUS_ADDRESS"] = os.environ["AT_SPI_BUS_ADDRESS"] = a11y
    from gi.repository import Atspi
    require(Atspi.init() == 0, "AT-SPI initialization failed")
    stack.callback(Atspi.exit)

    def check():
        require(bus.poll() is None, "session ended")
        context = GLib.MainContext.default()
        for _ in range(16):
            if not context.iteration(False):
                break
        for name, expected in ((path, identity), (access_path, access_identity)):
            info = name.lstat()
            require(name.resolve(strict=True) == name and (info.st_dev, info.st_ino) == expected[:2],
                    "a private bus socket changed")
    return Atspi, check


def focused_client(tree, pid):
    windows, todo = [], [tree]
    while todo:
        node = todo.pop()
        if node.get("pid") is not None:
            windows.append((node["pid"], node.get("shell"), node.get("focused")))
        todo.extend(node.get("nodes", []))
        todo.extend(node.get("floating_nodes", []))
    return windows == [(pid, "xdg_shell", True)]


def current_tree(ipc, sway_pid):
    # Read-only Sway IPC GET_TREE. No commands or simulated input.
    with socket.socket(socket.AF_UNIX) as channel:
        channel.settimeout(1)
        channel.connect(str(ipc))
        pid, uid, _ = struct.unpack("3i", channel.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
        require(pid == sway_pid and uid == os.getuid(), "Sway IPC peer changed")
        channel.sendall(struct.pack("=6sII", b"i3-ipc", 0, 4))
        with channel.makefile("rb") as stream:
            magic, length, opcode = struct.unpack("=6sII", stream.read(14))
            require(magic == b"i3-ipc" and opcode == 4 and 0 < length <= 2**20, "invalid tree reply")
            return json.loads(stream.read(length))


def compositor(stack, root, env):
    config = root / "sway.conf"
    config.write_text("xwayland disable\nseat seat0 fallback true\n"
                      "output HEADLESS-1 resolution 1000x2600\n"
                      "input type:keyboard repeat_delay 300\ninput type:keyboard repeat_rate 10\n")
    sway = spawn(stack, ["/usr/bin/sway", "-c", str(config)],
                 dict(env, WLR_BACKENDS="headless", WLR_HEADLESS_OUTPUTS="1",
                      WLR_LIBINPUT_NO_DEVICES="1", WLR_RENDERER="pixman"))

    def display():
        require(sway.poll() is None, "Sway stopped")
        matches = [path for path in root.glob("wayland-*") if path.is_socket()]
        require(len(matches) <= 1, "ambiguous Wayland display")
        return matches[0] if matches else None

    path = wait_for(display, "missing private display")
    identity = own_socket(path, sway.pid)

    ipc = root / f"sway-ipc.{os.getuid()}.{sway.pid}.sock"
    wait_for(lambda: True if ipc.is_socket() else None, "missing Sway IPC")
    ipc_identity = own_socket(ipc, sway.pid)

    def check(pid=None):
        require(display() == path, "display changed")
        for name, expected in ((path, identity), (ipc, ipc_identity)):
            info = name.lstat()
            require(name.resolve(strict=True) == name and (info.st_dev, info.st_ino) == expected[:2],
                    "private compositor socket changed")
        if pid is None:
            return None
        return True if focused_client(current_tree(ipc, sway.pid), pid) else None

    def client_area(pid):
        require(check(pid), "unfocused compositor")
        tree = current_tree(ipc, sway.pid)
        require(focused_client(tree, pid), "foreign window")
        nodes, todo = [], [tree]
        while todo:
            item = todo.pop()
            nodes.append(item)
            todo.extend(item.get("nodes", []) + item.get("floating_nodes", []))
        screen, = [n for n in nodes if n.get("type") == "output" and n.get("name") != "__i3"]
        require(screen["name"] == "HEADLESS-1" and screen.get("scale", 1) == 1 and
                screen["rect"] == dict(x=0, y=0, width=1000, height=2600), "not single headless output")
        win, = [n for n in nodes if n.get("pid") == pid]
        r, w = win["rect"], win["window_rect"]
        return r["x"] + w["x"], r["y"] + w["y"], w["width"], w["height"]

    return path.name, check, client_area


def find_owned(desktop, pid, label, roles):
    # Do not walk trees or read labels belonging to any other process.
    if desktop is None:
        return None
    applications = []
    for index in range(desktop.get_child_count()):
        app = desktop.get_child_at_index(index)
        if app is not None and app.get_process_id() == pid:
            applications.append(app)
    require(len(applications) < 2, "ambiguous application")
    if not applications:
        return None
    app = applications[0]
    app.clear_cache()
    roots = [app.get_child_at_index(i) for i in range(app.get_child_count())]
    roots = [node for node in roots if node is not None]
    require(len(roots) <= 1, "unexpected second window")
    todo, remaining, found = roots, 4096, None
    while todo:
        node = todo.pop()
        require(node.get_process_id() == pid, "foreign accessibility node")
        node.clear_cache()
        if node.get_role_name() in roles and label in (node.get_name(), node.get_description()):
            require(found is None, "ambiguous control")
            found = node
        count = node.get_child_count()
        remaining -= count
        require(count >= 0 and remaining >= 0, "unexpected accessibility tree")
        for i in range(count):
            child = node.get_child_at_index(i)
            if child is not None:
                todo.append(child)
    return found


class SearchActions:
    BUTTON = {"push button", "button", "list item"}
    FIELD = {"entry", "search box", "text"}

    def __init__(self, atspi, pid, guard):
        self.atspi, self.pid, self.guard = atspi, pid, guard
        self.previous = 0

    def owned(self, node):
        self.guard()
        node.clear_cache()
        require(node.get_process_id() == self.pid, "control owner changed")

    def locate(self, label, roles, seconds, need_action=False):
        # A rebuild can retire AT-SPI objects in the middle of a walk. A new
        # read must start at the root. Never repeat an activation or a focus.
        from gi.repository import GLib
        stable = None
        errors = 0

        def probe():
            nonlocal errors, stable
            self.guard()
            try:
                node = find_owned(self.atspi.get_desktop(0), self.pid, label, roles)
                if node is None:
                    stable = None
                    return None
                info = node.get_action_iface() if need_action else None
                if need_action:
                    actions = info.get_n_actions() if info is not None else 0
                    require(actions in (0, 1), "ambiguous Add Shortcut action")
                    if not actions:
                        stable = None
                        return None
                role = node.get_role_name()
                require(role in roles and label in (node.get_name(), node.get_description()),
                        "control changed")
            except GLib.Error:
                errors += 1
                require(errors <= 3, "accessibility tree unavailable")
                stable = None
                return None
            if stable != role:
                stable = role
                return None
            return node, info

        return wait_for(probe, "missing or unstable control", seconds)

    def focused(self):
        self.owned(self.field)
        return self.field.get_state_set().contains(self.atspi.StateType.FOCUSED)

    def ready(self):
        global stage
        stage = 45
        button, action = self.locate("Add Shortcut", self.BUTTON, 40, need_action=True)
        stage = 51
        self.owned(button)
        require(button.get_role_name() in self.BUTTON and
                "Add Shortcut" in (button.get_name(), button.get_description()), "button changed")
        require(action is not None and action.get_n_actions() == 1, "ambiguous Add Shortcut action")
        stage = 52
        require(action.do_action(0), "Add Shortcut refused")
        stage = 46
        self.field, _ = self.locate("Search Actions", self.FIELD, 15)
        stage = 53
        self.owned(self.field)
        component = self.field.get_component_iface()
        if not self.focused():
            require(component is not None and component.grab_focus(), "field refused focus")
        wait_for(lambda: True if self.focused() else None, "field not focused")
        stage = 54
        deadline = time.monotonic() + 2
        missing = False
        while True:
            self.check_field()
            if time.monotonic() >= deadline:
                require(missing, "could not verify the field in time")
                raise NoText("text interface unavailable")
            interface = self.field.get_text_iface()
            remaining = deadline - time.monotonic()
            require(remaining >= 0, "text interface request timed out")
            if interface is not None:
                break
            missing = True
            time.sleep(min(.04, remaining))
        # No possible repeat yet. Even a torn first snapshot is inconclusive.
        text = self.atspi.Text
        require(text.get_character_count(interface) == 0, "field was not empty")
        require(text.get_text(interface, 0, -1) == "", "field was not empty")
        require(text.get_character_count(interface) == 0, "field changed")
        self.check_field()

    def check_field(self):
        require(self.focused(), "field lost focus")
        require(self.field.get_role_name() in self.FIELD, "control role changed")
        require(self.field.get_name() == "Search Actions" or
                self.field.get_description() == "Search Actions", "wrong field")

    def read(self):
        self.check_field()
        interface = self.field.get_text_iface()
        require(interface is not None, "field has no accessible text")
        # A repeat may arrive between two AT-SPI calls. Retry a torn sample,
        # never accept a length without checking its actual string.
        for _ in range(5):
            before = self.atspi.Text.get_character_count(interface)
            require(0 <= before < 256, "invalid or saturated field")
            text = self.atspi.Text.get_text(interface, 0, -1)
            current = count_backslashes(text, self.previous)
            after = self.atspi.Text.get_character_count(interface)
            if before == after == current:
                require(self.focused(), "field lost focus")
                self.previous = current
                return current
        raise Refused("no consistent field snapshot")


def sample_command(binary, sample):
    return [str(binary), "--sample", str(sample), "--day",
            "--open", "settings.shortcuts", "--size", "900x2400"]


def profile_is_private(root):
    # StartFolder creates telegram.folder in its new Application Support directory.
    markers = [p for base in (root / "data", root / ".local/share")
               for p in base.glob("*/telegram.folder")]
    if len(markers) != 1:
        return False
    path = markers[0]
    return (path.resolve(strict=True) == path and path.is_file()
            and path.stat().st_uid == os.getuid() and path.parent.stat().st_uid == os.getuid()
            and stat.S_IMODE(path.parent.stat().st_mode) == 0o700)


def session(binary, root, pipe, output, prepare):
    global stage
    require(sys.platform == "linux" and os.geteuid() == os.getuid() != 0
            and sys.flags.isolated and os.environ.get("CI") == "true", "isolated Linux CI only")
    require(set(os.environ) <= {"CI", "PATH", "LANG", "LC_ALL", "LC_CTYPE"}, "use a clean environment")
    require(all(name == "lo" for _, name in socket.if_nameindex()), "offline job required")
    if binary is not None:
        require(binary.is_absolute() and binary.resolve(strict=True) == binary
                and binary.name == "Telegram" and binary.is_file()
                and os.access(binary, os.X_OK), "expected Telegram executable")
    require(re.fullmatch(r"/tmp/[A-Za-z0-9_-]{6,32}", str(root)) and root.resolve(strict=True) == root,
            "expected a short private directory under /tmp")
    owner = root.stat()
    require(owner.st_uid == os.getuid() and stat.S_IMODE(owner.st_mode) == 0o700
            and not any(root.iterdir()), "expected an empty private directory")
    os.umask(0o077)
    env = dict(PATH="/usr/bin:/bin", LANG="C.UTF-8", HOME=str(root), TMPDIR=str(root),
               XDG_RUNTIME_DIR=str(root), XDG_SESSION_TYPE="wayland",
               XDG_CONFIG_HOME=str(root / "config"), XDG_DATA_HOME=str(root / "data"),
               XDG_CACHE_HOME=str(root / "cache"), GSETTINGS_BACKEND="memory",
               DBUS_SYSTEM_BUS_ADDRESS="unix:path=" + str(root / "no-system-bus"))
    with ExitStack() as stack:
        stage = 41
        atspi, check_bus = private_bus(stack, root, env)
        stage = 42
        name, check_sway, client_area = compositor(stack, root, env)
        # The caller maps the one test keyboard on our private Sway before ready.
        require(pipe.readline(8) == b"ready\n", "expected ready")
        check_bus()
        check_sway()
        if binary is None:
            require(atspi.get_desktop(0) is not None, "missing isolated accessibility registry")
            require(os.access("/usr/bin/grim", os.X_OK), "missing grim")
            print("services ready", file=output, flush=True)
            require(pipe.readline(8) == b"", "unexpected input")
            return
        # The fixtures directory is separate from HOME and the profile.
        sample = root / "fixtures"
        sample.mkdir(mode=0o700)
        require(sample.resolve(strict=True) == sample and sample.stat().st_uid == os.getuid()
                and stat.S_IMODE(sample.stat().st_mode) == 0o700 and not any(sample.iterdir()),
                "sample fixtures must be private and empty")
        stage = 43
        app = spawn(stack, sample_command(binary, sample),
                    dict(env, WAYLAND_DISPLAY=name, GPUI_RENDERER="cpu"))

        def guard():
            check_bus()
            require(check_sway(app.pid), "Telegram lost window focus")
            require(app.poll() is None and Path(f"/proc/{app.pid}/exe").samefile(binary),
                    "child process changed")

        wait_for(lambda: check_sway(app.pid), "Telegram did not receive window focus", 30)
        stage = 44
        wait_for(lambda: True if profile_is_private(root) else None, "missing private profile", 5)
        # The private profile exists before the offline account is populated.
        # Do not traverse a login screen that the account switch will replace.
        stage = 50
        require(prepare is not None, "missing sample readiness check")
        still_seeded = prepare(app.pid, check_bus)

        def verify():
            guard()
            still_seeded()

        verify()
        field = SearchActions(atspi, app.pid, verify)
        def bounds():
            require(field.read() > 0 and field.field.get_process_id() == app.pid, "unverified search")
            require("Search Actions" in (field.field.get_name(), field.field.get_description()), "wrong field")
            x, y, width, height = client_area(app.pid)
            node = field.field
            for _ in range(32):
                field.owned(node)
                parent = node.get_parent()
                require(parent and parent.get_process_id() == app.pid, "foreign node")
                if parent.get_role() == atspi.Role.APPLICATION:
                    break
                node = parent
            else:
                raise Refused("no single root")
            def box(obj):
                r = obj.get_component_iface().get_extents(atspi.CoordType.WINDOW)
                return r.x, r.y, r.width, r.height
            require(box(node) == (0, 0, width, height), "ambiguous window coordinates")
            a, b, w, h = box(field.field)
            require(0 <= a < a + w <= width and 0 <= b < b + h <= height and
                    0 <= x <= 1000 - width and 0 <= y <= 2600 - height and
                    60 <= w <= 900 and 14 <= h <= 72, "ambiguous field geometry")
            return x + a + 2, y + b + 2, min(w - 4, 320), h - 4

        def capture(slot):
            require(binary == Path("/app/Telegram") and os.getuid() == 65033 and
                    Path("/.dockerenv").exists() and profile_is_private(root), "private container required")
            x, y, w, h = bounds()
            data = subprocess.run(["/usr/bin/grim", "-s", "1", "-g", f"{x},{y} {w}x{h}", "-t", "ppm", "-"],
                                  cwd=root, env=dict(env, WAYLAND_DISPLAY=name), timeout=2, check=True,
                                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout
            require(bounds() == (x, y, w, h), "field moved")
            header = f"P6\n{w} {h}\n255\n".encode()
            require(data.startswith(header) and len(data) == len(header) + w*h*3, "unexpected frame")
            with (root / slot).open("xb") as dst:
                dst.write(data)
        report(field, pipe, output, capture)


def report(field, pipe, output, capture):
    global stage
    field.ready()
    stage = 47
    print("ready 0", file=output, flush=True)
    while command := pipe.readline(8):
        if command in (b"crop1\n", b"crop2\n"):
            stage = 48
            capture(command[:5].decode())
            stage = 47
            print("crop", file=output, flush=True)
            continue
        require(command == b"read\n", "expected read")
        print("read", field.read(), file=output, flush=True)


def main(prepare=None):
    global stage
    stage = 2
    def interrupted(*_):
        raise Refused("observer interrupted")
    try:
        require(len(sys.argv) == 3 and sys.platform == "linux", "expected Telegram and private directory")
        require(all(stat.S_ISFIFO(os.fstat(handle.fileno()).st_mode) for handle in (sys.stdin, sys.stdout)),
                "use a child with private pipes")
        signal.signal(signal.SIGTERM, interrupted)
        signal.signal(signal.SIGALRM, interrupted)
        signal.alarm(120)
        binary = None if sys.argv[1] == "--services-only" else Path(sys.argv[1])
        session(binary, Path(sys.argv[2]), sys.stdin.buffer, sys.stdout, prepare)
        return 0
    except NoText:
        print("no-text", flush=True)
        return 49
    except Refused as exc:
        print("observer:", exc, file=sys.stderr)
    except Exception:
        print("observer: platform or accessibility failure", file=sys.stderr)
    return stage


if __name__ == "__main__":
    sys.exit(main())
