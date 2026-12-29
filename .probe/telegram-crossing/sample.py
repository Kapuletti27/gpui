"""Measure only the one disposable Telegram process in a separate offline X session."""
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess as sp
import sys
import tempfile
import time

PERIOD = 60
WINDOWS = 1
STEP = 10
PEER = "7770002"
MARK = b"offline-history-7770002"
PHASES = ("chat", "minimized")
LABELS = ("before", "after", "inspect")


def require(value, message):
    if not value:
        raise ValueError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def put(path, data):
    with path.open("xb") as f:
        f.write(json.dumps(data, sort_keys=True, separators=(",", ":")).encode())


def isolated(inside=False):
    import resource
    import socket
    require(sys.platform == "linux" and sys.flags.isolated and os.getuid() == os.geteuid() > 0, "Linux runner required")
    status = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines() if ":" in line)
    require({name for _, name in socket.if_nameindex()} == {"lo"} and int(status["CapEff"], 16) == 0
            and int(status["NoNewPrivs"]) == 1 and "WAYLAND_DISPLAY" not in os.environ, "require offline and unprivileged")
    if inside:
        require(re.fullmatch(r":\d+(\.0)?", os.environ.get("DISPLAY", "")) and "DBUS_SESSION_BUS_ADDRESS" in os.environ,
                "require dedicated display and bus")
    else:
        require(not {"DISPLAY", "DBUS_SESSION_BUS_ADDRESS"} & os.environ.keys(), "unexpected desktop")
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))


def private_env(home, label):
    env = {"HOME": str(home), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8", "LOOM_OFFLINE_IDLE": "1",
           "GPUI_RENDERER": "cpu", "GPUI_SAMPLE_ARM": label, "LIBGL_ALWAYS_SOFTWARE": "1", "GDK_BACKEND": "x11", "XDG_RUNTIME_DIR": str(home)}
    for name in ("CACHE", "CONFIG", "DATA"):
        folder = home / name.lower()
        folder.mkdir()
        env["XDG_" + name + "_HOME"] = str(folder)
    for name in ("empty", "profile"):
        (home / name).mkdir()
    return env


def command(app, home):
    return [str(app), "--root", str(home / "profile"), "--sample", str(home / "empty"),
            "--open", "chat.screen", "--peer", PEER, "--day", "--size", "1200x780", "--scale", "1"]


def run(*args, optional=False):
    result = sp.run(args, stdout=sp.PIPE, stderr=sp.DEVNULL, stdin=sp.DEVNULL, timeout=9)
    require(not result.returncode or optional, "display tool " + args[0])
    return result.stdout if not result.returncode else b""


def check_app(app, pid):
    require(app.poll() is None and app.pid == pid, "Telegram exited")


def window_state(info, wm, visible):
    match = re.search(rb"Map State:\s+(\w+)", info)
    require(match, "map state missing")
    mapped = match[1].lower()
    hidden = b"_NET_WM_STATE_HIDDEN" in wm or b"window state: iconic" in wm.lower()
    if visible:
        require(mapped == b"isviewable" and not hidden, "inactive chat")
    else:
        require(mapped in (b"isunmapped", b"isunviewable") and hidden, "no minimized window")
    width, height = (int(re.search(key + rb":\s+(\d+)", info)[1]) for key in (b"Width", b"Height"))
    require(700 <= width <= 1440 and 400 <= height <= 960, "window size")
    return width, height


def state(window, visible):
    info = run("xwininfo", "-id", window)
    wm = run("xprop", "-id", window, "WM_STATE", "_NET_WM_STATE")
    shape = window_state(info, wm, visible)
    if visible:
        require(run("xdotool", "getactivewindow").strip() == window.encode(), "lost active chat")
    return shape


def locate(app, home):
    end = time.monotonic() + 73
    while time.monotonic() < end:
        check_app(app, app.pid)
        marker = home / "chat-ready"
        if marker.is_file() and marker.read_bytes() == MARK:
            for option, value in (("--pid", str(app.pid)), ("--class", "Telegram|gpui"), ("--name", "Telegram")):
                found = run("xdotool", "search", "--onlyvisible", option, value, optional=True)
                for wid in found.decode().split():
                    require(wid.isdecimal(), "invalid id")
                    pid = run("xdotool", "getwindowpid", wid, optional=True).strip()
                    if pid and pid not in (b"0", str(app.pid).encode()):
                        continue
                    geom = run("xdotool", "getwindowgeometry", "--shell", wid, optional=True)
                    size = dict(re.findall(rb"(WIDTH|HEIGHT)=(\d+)", geom))
                    if int(size.get(b"WIDTH", 0)) >= 700 and int(size.get(b"HEIGHT", 0)) >= 400:
                        run("xdotool", "windowactivate", "--sync", wid)
                        run("xdotool", "mousemove", "1438", "958")
                        return wid, "pid" if pid == str(app.pid).encode() else "private-display"
        time.sleep(0.4)
    raise ValueError("missing chat marker or visible window")


def pixels(window):
    width, height = state(window, True)
    raw = run("import", "-silent", "-window", window, "-depth", "8", "gray:-")
    require(len(raw) == width * height and max(raw) - min(raw) > 32, "incomplete image")
    return digest(raw)


def fields(raw):
    # The executable name may contain parentheses. The trailing tokens start at field 3.
    f = raw.rsplit(b") ", 1)[1].split()
    require(f[0] not in (b"Z", b"X", b"x") and len(f) >= 22, "unusable process")
    return tuple(int(f[i]) for i in (11, 12, 13, 14, 17, 19, 21))


def sample(process):
    stat = fields((process / "stat").read_bytes())
    total = Path("/proc/stat").read_bytes().splitlines()[0].split()
    require(total[0] == b"cpu" and len(total) >= 9, "host accounting")
    ticks = [int(v) for v in total[1:9]]
    return [time.monotonic_ns(), *stat, sum(ticks), ticks[3] + ticks[4]]


def analyze(data, hz):
    require(type(hz) is int and 0 < hz <= 10000, "clock rate")
    require(len(data) == WINDOWS * PERIOD // STEP + 1, "duration")
    for i, row in enumerate(data):
        require(len(row) == 10 and all(type(n) is int and n >= 0 for n in row), "invalid sample")
        require(row[5] >= 1 and row[7] > 0 and row[6] == data[0][6], "lost process")
        if i:
            last = data[i-1]
            require(8 < (row[0] - last[0]) / 1e9 < 12, "sample jitter")
            require(all(row[k] >= last[k] for k in (1,2,3,4,8,9)), "ticks reversed")
            require(0 <= row[9] - last[9] <= row[8] - last[8] and row[8] > last[8], "host ticks")
    def span(a, b):
        seconds = (b[0] - a[0]) / 1e9
        own = b[1] - a[1] + b[2] - a[2]
        waited = b[3] - a[3] + b[4] - a[4]
        host = 100 * (1 - (b[9] - a[9]) / (b[8] - a[8]))
        return [round(seconds, 5), own, waited, round(100 * own / (hz * seconds), 6), round(host, 3)]
    per = PERIOD // STEP
    minutes = [span(data[i*per], data[(i+1)*per]) for i in range(WINDOWS)]
    require(all(59.5 <= m[0] <= 60.5 for m in minutes), "minute length")
    whole = span(data[0], data[-1])
    require(abs(whole[0] - WINDOWS * PERIOD) < .5, "whole length")
    return {"all": whole, "minutes": minutes, "thread_range": [min(r[5] for r in data), max(r[5] for r in data)]}


def measure(app, path, window, label, phase, hz):
    process = Path("/proc") / str(app.pid)
    visible = phase == PHASES[0]
    wait = time.monotonic() + 9
    while True:
        try:
            size = state(window, visible)
            break
        except ValueError:
            if time.monotonic() >= wait:
                raise
            time.sleep(.2)
    stamp = pixels(window) if visible else None
    time.sleep(15)
    samples = []
    for i in range(WINDOWS * PERIOD // STEP + 1):
        if i:
            time.sleep(max(0., (samples[0][0] - time.monotonic_ns()) / 1e9 + STEP * i))
        check_app(app, int(process.name))
        require((process / "exe").resolve() == path.resolve(), "executable changed")
        samples.append(sample(process))
        require(size == state(window, visible), "window changed")
    result = analyze(samples, hz)
    print("idle-part", label, phase, json.dumps(result, separators=(",", ":")), flush=True)
    return {"samples": samples, "summary": result, "size": list(size), "frame": stamp, "verified": len(samples) + 1}


def stop(child):
    if child is not None and child.poll() is None:
        child.terminate()
        try:
            child.wait(timeout=6)
        except sp.TimeoutExpired:
            child.kill()
            child.wait(timeout=6)


def events(path):
    raw = path.read_bytes()
    require(len(raw) < 40 << 20, "unexpected trace size")
    rows = []
    for line in re.findall(rb"GPUI_SAMPLE ((?:[0-9]+ ){8}-?[0-9]+)\r?\n", raw):
        n, w, h, age, p, q, old, new, mismatch = map(int, line.split())
        require(0 <= p <= 8 and 0 <= q <= 8 and 0 <= new <= old <= w*h, "invalid region area")
        require(mismatch in (-1, 0) and (old != new or mismatch == -1), "unequal raster")
        rows.append((n, w, h, age, p, q, old, new, mismatch))
    require(len({r[0] for r in rows}) == len(rows), "repeated counter")
    return rows


def details(rows):
    diff = [r for r in rows if r[6] != r[7]]
    nonempty = [r for r in rows if r[6]]
    result = {"frames":len(rows), "painting":len(nonempty), "affected":len(diff),
              "before":sum(r[6] for r in rows), "after":sum(r[7] for r in rows),
              "pixel_matches":sum(r[8] == 0 for r in rows)}
    if diff:
        result["largest_saving"] = list(max(diff, key=lambda r: r[6] - r[7]))
    return result


def exercise(app, window, path, hz, trace):
    width, height = state(window, True)
    pixels(window)
    stats = {"opening":details(events(trace))}
    process = Path("/proc") / str(app.pid)
    def move(x, y):
        run("xdotool","mousemove","--window",window,str(x),str(y))

    def ride(x, y, wheel):
        move(x, y)
        for i in range(44):
            if wheel and i % 3 == 0:
                run("xdotool","click","5" if i % 18 < 9 else "4")
            move(x - 9 * (i % 3), y + (i * 9) % 178)
            time.sleep(.075)

    def compose():
        move(width-236, height-32)
        run("xdotool","click","1")
        run("xdotool","type","--delay","45","Sample draft on a private display")
        time.sleep(.85)
        ride(190, 92, False)
        run("xdotool","key","ctrl+a","BackSpace")

    def pass_once(name, action):
        check_app(app, app.pid)
        state(window, True)
        offset = len(events(trace))
        action()
        time.sleep(.8)
        stats[name] = details(events(trace)[offset:])

    pass_once("hover_list",lambda: ride(180,90,False))
    pass_once("scroll_list",lambda: ride(210,112,True))
    pass_once("scroll_history",lambda: ride(width-34,116,True))
    pass_once("hover_history",lambda: ride(width-145,100,False))
    pass_once("compose_and_hover",compose)
    move(10,10)
    check_app(app, app.pid)
    pixels(window)
    require((process / "exe").resolve() == path.resolve() and hz > 0, "unexpected app")
    all_rows = events(trace)
    require(0 < len(all_rows) < 25000 and {r[0] for r in all_rows} == set(range(len(all_rows))), "missing CPU records")
    total = details(all_rows)
    require(not total["affected"] or total["pixel_matches"], "no raster comparisons")
    return {"all":total, "segments":stats}


def inside(path, label):
    isolated(True)
    home = Path(os.environ["HOME"]).resolve(strict=True)
    require(home == Path.cwd() and home.parent == Path("/tmp") and home.name.startswith("rest-"), "unexpected profile")
    require(os.environ.get("LOOM_OFFLINE_IDLE") == "1" and label in LABELS, "diagnostic only")
    require(path.name == "Telegram" and path.is_file() and path.is_absolute(), "unexpected app")
    hidden = dict(stdin=sp.DEVNULL, stdout=sp.DEVNULL, stderr=sp.DEVNULL)
    wm = sp.Popen(["openbox", "--sm-disable"], **hidden)
    app = None
    try:
        for _ in range(80):
            if b"window id #" in run("xprop", "-root", "_NET_SUPPORTING_WM_CHECK", optional=True):
                break
            time.sleep(.1)
        else:
            raise ValueError("Openbox did not start")
        trace = home / "sample.trace"
        with trace.open("xb") as file:
            app = sp.Popen(command(path, home), **{**hidden, "stderr":file})
        window, matching = locate(app, home)
        hz = os.sysconf("SC_CLK_TCK")
        if label == "inspect":
            time.sleep(2)
            put(home / "timing.json", exercise(app, window, path, hz, trace))
            return
        result = {"label": label, "hz": hz, "match": matching, "peer": PEER, "phases": {}}
        for phase in PHASES:
            if phase == PHASES[1]:
                run("xdotool", "windowminimize", window)
            result["phases"][phase] = measure(app, path, window, label, phase, hz)
        require((home / "chat-ready").read_bytes() == MARK and wm.poll() is None, "lost session")
        check_app(app, app.pid)
        require((b"GPUI_ARM 1" if label == "before" else b"GPUI_ARM 2") in trace.read_bytes(), "wrong renderer")
        validate(result, label)
        put(home / "timing.json", result)
    finally:
        stop(app)
        stop(wm)


def validate(result, label):
    require(label in LABELS and set(result) == {"label","hz","match","peer","phases"}
            and result["label"] == label and result["peer"] == PEER, "unknown result")
    require(result["match"] in ("pid", "private-display") and set(result["phases"]) == set(PHASES), "wrong session")
    chat, mini = (result["phases"][key] for key in PHASES)
    require(re.fullmatch("[a-f0-9]{64}", chat["frame"]) and mini["frame"] is None, "bad window evidence")
    require(chat["size"] == mini["size"] and 700 <= chat["size"][0] <= 1440 and 400 <= chat["size"][1] <= 960, "chat size")
    for phase in (chat, mini):
        require(phase["summary"] == analyze(phase["samples"], result["hz"])
                and phase["verified"] == len(phase["samples"]) + 1, "altered summary")
    previous, next_sample = chat["samples"][-1], mini["samples"][0]
    require(previous[6] == next_sample[6] and next_sample[0] - previous[0] >= 14_000_000_000, "bad session order")
    require(all(next_sample[i] >= previous[i] for i in (1, 2, 3, 4)), "counter reset")


def launch(path, label, target):
    isolated()
    require(label in LABELS and not target.exists() and target.name == label + ".json", "bad destination")
    with tempfile.TemporaryDirectory(prefix="rest-", dir="/tmp") as tmp:
        home = Path(tmp).resolve(strict=True)
        cmd = ["xvfb-run", "-a", "-s", "-screen 0 1440x960x24 -nolisten tcp", "dbus-run-session", "--",
               "/usr/bin/python3", "-I", "-B", str(Path(__file__).resolve()), "session", str(path), label]
        machine = sp.Popen(cmd, cwd=home, env=private_env(home, label), start_new_session=True,
                           stdin=sp.DEVNULL, stderr=sp.PIPE, stdout=sp.PIPE)
        try:
            stdout, stderr = machine.communicate(timeout=267)
        except sp.TimeoutExpired:
            try:
                os.killpg(machine.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            machine.wait(timeout=8)
            raise ValueError("private sample timeout") from None
        if machine.returncode:
            tail = re.findall(rb"(?:ValueError|TimeoutExpired|FileNotFoundError|PermissionError): ([A-Za-z0-9 _.-]{1,74})", stderr)
            print("idle-session-error", label, machine.returncode, digest(stderr),
                  tail[-1].decode() if tail else "see runner state", flush=True)
            raise ValueError("sample process failed")
        result = json.loads((home / "timing.json").read_bytes())
        if label == "inspect":
            require(result["all"]["frames"] > 0, "incomplete trace")
        else:
            require(stdout.count(b"idle-part ") == 2, "partial window data")
            validate(result, label)
        put(target, result)


def selftest():
    def reject(f, *args):
        try:
            f(*args)
        except (ValueError, IndexError, TypeError, AttributeError):
            return
        raise ValueError("accepted invalid sample")
    with tempfile.TemporaryDirectory() as td:
        p = Path(td) / "rows"
        p.write_bytes(b"opening\nGPUI_SAMPLE 0 1024 768 1 1 2 320256 31286 0\nGPUI_SAMPLE 1 1024 768 1 0 0 0 0 -1\n")
        x = details(events(p))
        require(x["pixel_matches"] == x["affected"] == 1 and x["frames"] == 2 and x["before"] == 320256, "counting")
        for invalid in (b"1 2 3 4 0", b"1 9 100 20 0", b"1 2 300 200 6"):
            p.write_bytes(b"GPUI_SAMPLE 0 1024 768 1 " + invalid + b"\n")
            reject(events, p)
    nums = b"11 (Telegram) 2) S " + b" ".join(str(i).encode() for i in range(4, 41))
    require(fields(nums) == (14, 15, 16, 17, 20, 22, 24), "proc fields")
    reject(fields, nums.replace(b") S ", b") Z "))
    info = b"Width: 1200\nHeight: 780\nMap State: IsViewable"
    mini = info.replace(b"IsViewable", b"IsUnMapped")
    require(window_state(info, b"normal", True) == (1200,780), "normal")
    require(window_state(mini, b"window state: Iconic", False) == (1200,780), "iconic")
    require(window_state(mini, b"_NET_WM_STATE_HIDDEN", False) == (1200,780), "hidden")
    for bad in [(info,b"normal",False), (info,b"_NET_WM_STATE_HIDDEN",True), (mini,b"",False), (mini,b"",True)]:
        reject(window_state, *bad)
    series = [[i * 10_000_000_000, i*4,i,0,0,40,9999,8000,i*4000,i*3000] for i in range(7)]
    out = analyze(series, 100)
    require(out["all"] == [60,30,0,.5,25] and out["minutes"] == [[60,30,0,.5,25]], "CPU units")
    for k, value in ((0,1),(1,0),(3,-2),(5,0),(6,0),(7,0),(8,4),(9,9999999)):
        bad = [row[:] for row in series]
        bad[4][k] = value
        reject(analyze, bad, 100)
    reject(analyze, series[:-1], 100)
    reject(analyze, series, 0)
    case = {"label":"before", "peer":PEER, "hz":100, "match":"pid", "phases":{}}
    for i, name in enumerate(PHASES):
        data = [row[:] for row in series]
        for row in data:
            for k in (0,1,2,8,9):
                row[k] += i*(series[-1][k] + (16_000_000_000 if k == 0 else 1))
        case["phases"][name] = {"samples":data,"summary":analyze(data,100),"size":[1200,780],
                                "frame":None if i else "d"*64,"verified":8}
    validate(case, "before")
    reject(validate, case, "after")
    for key, value in (("frame","c"*64),("size",[800,500]),("verified",7),("summary",{})):
        bad = json.loads(json.dumps(case))
        bad["phases"]["minimized"][key] = value
        reject(validate, bad, "before")


if __name__ == "__main__":
    selftest()
    if len(sys.argv) == 4 and sys.argv[1] == "session":
        inside(Path(sys.argv[2]), sys.argv[3])
    elif len(sys.argv) == 5 and sys.argv[1] == "sample":
        launch(Path(sys.argv[2]), sys.argv[3], Path(sys.argv[4]))
    elif sys.argv[1:] != ["selftest"]:
        raise SystemExit(2)
