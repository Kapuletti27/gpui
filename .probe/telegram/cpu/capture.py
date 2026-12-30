"""Local diagnostic for GPUI #3576. Run only in a fresh, offline Linux test namespace."""
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess as sp
import sys
import socket
import stat
import struct
import tempfile
import time

PERIOD = 60
WINDOWS = 1
STEP = 10
PEER = '7770002'
GROUP = str((2 << 32) + 7_770_400)
APP = Path('/app/Telegram')
FIXTURE = Path('/probe/stress.json')
FIXTURE_SHA = 'e484ce5ededbd671e5351865c0b24ab604647f75f4ea06ef18c1c2cd24432059'
NATIVE = ('wl-stock','wl-trial')
LIVE = ('stock-live','trial-live','pairs',*NATIVE)
PHASES = ("chat", "minimized")
LABELS = ("before", "after", *LIVE)


def require(value, message):
    if not value:
        raise ValueError(message)


def digest(data):
    return hashlib.sha256(data).hexdigest()


def put(path, data):
    with path.open("xb") as f:
        f.write(json.dumps(data, sort_keys=True, separators=(",", ":")).encode())


def isolated(inside=False,wayland=False):
    import resource
    import socket
    require(sys.platform == "linux" and sys.flags.isolated and os.getuid() == os.geteuid() > 0, "Linux runner required")
    status = dict(line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines() if ":" in line)
    require({name for _, name in socket.if_nameindex()} == {"lo"} and int(status["CapEff"], 16) == 0
            and int(status["NoNewPrivs"]) == 1 and "WAYLAND_DISPLAY" not in os.environ, "require offline and unprivileged")
    if inside and wayland:
        require('DISPLAY' not in os.environ and 'DBUS_SESSION_BUS_ADDRESS' in os.environ,'unexpected X display')
    elif inside:
        require(re.fullmatch(r":\d+(\.0)?", os.environ.get("DISPLAY", "")) and "DBUS_SESSION_BUS_ADDRESS" in os.environ,
                "require dedicated display and bus")
    else:
        require(not {"DISPLAY", "DBUS_SESSION_BUS_ADDRESS"} & os.environ.keys(), "unexpected desktop")
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))



def profile(home, label):
    require(label in LABELS and home.is_absolute() and home.resolve() == home and home.is_dir(), "bad label or folder")
    require(not list(home.iterdir()), "nonempty test home")
    live = label in LIVE
    slot = GROUP if live else PEER
    env = dict(CI='true', PATH='/usr/bin:/bin', LANG='C.UTF-8', GPUI_RENDERER='cpu',
               HOME=str(home), XDG_RUNTIME_DIR=str(home), TMPDIR=str(home),
               TG_OFFLINE_SEED_ONLINE='0', TG_OFFLINE_SEED_STRESS_PEER=slot,
               LIBGL_ALWAYS_SOFTWARE='1', GDK_BACKEND='x11', SWIFT_DETERMINISTIC_HASHING='1')
    if label in NATIVE:env.update(GDK_BACKEND='wayland',XDG_SESSION_TYPE='wayland')
    for name in ('CACHE','CONFIG','DATA'):
        path=home/name.lower()
        path.mkdir()
        env['XDG_'+name+'_HOME']=str(path)
    for name in ('empty','profile'):
        (home/name).mkdir()
    if live:
        env.update(TG_OFFLINE_SEED_STRESS='60', TG_OFFLINE_SEED_STRESS_RATE='10',
                   TG_OFFLINE_SEED_STRESS_GATE=str(home/'arrivals'), TG_OFFLINE_SEED_STRESS_ROOT=str(home),
                   TG_OFFLINE_SEED_STRESS_THEME='classic', TG_RUST_ONLY='1')
        raw = FIXTURE.read_bytes()
        require(digest(raw) == FIXTURE_SHA and FIXTURE.resolve() == FIXTURE, "unverified history")
        with (home/'empty/stress.json').open('xb') as f: f.write(raw)
    if label=='pairs':env['TG_SAMPLE_DAMAGE_3576']='1'
    return env


def command(app,home,label):
    require(app==APP and label in LABELS, "unexpected binary")
    return [str(app),'--root',str(home/'profile'),'--sample',str(home/'empty'),
            '--open','chat.screen','--peer',GROUP if label in LIVE else PEER,'--day','--size','1200x780','--scale','1']


def opened(home,label):
    # TelegramStart/StartApp.swift writes this only after open("chat.screen", state: ...) succeeds.
    mark=home/'profile/stress-peer'
    require(mark.resolve()==mark, "redirected session mark")
    try:
        with mark.open('rb') as f:
            must_be=(GROUP if label in LIVE else PEER).encode('ascii')
            require(f.read(32)==must_be, "wrong sample peer")
            return True
    except FileNotFoundError:
        return False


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
    if isinstance(window,WaylandWindow):
        require(visible, "expected a visible Wayland window")
        return window.size()
    info = run("xwininfo", "-id", window)
    wm = run("xprop", "-id", window, "WM_STATE", "_NET_WM_STATE")
    shape = window_state(info, wm, visible)
    if visible:
        require(run("xdotool", "getactivewindow").strip() == window.encode(), "lost active chat")
    return shape


def locate(app, home, label):
    end = time.monotonic() + 73
    while time.monotonic() < end:
        check_app(app, app.pid)
        if opened(home,label):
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
    raise ValueError("missing profile marker or window")


def pixels(window):
    if isinstance(window,WaylandWindow):return window.stamp()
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


def must(ok, what):
    require(ok, what)


def trace(data,idx):
    cols=data.split()
    must(len(cols)==18 and cols[0]=='GPUI_PAIR_3576','wrong record type or columns')
    must(all(re.fullmatch(r'(?:0|[1-9][0-9]{0,17})',x) for x in cols[1:]),'not a positive counter or zero')
    v=tuple(map(int,cols[1:]))
    j,n,w,h,order,na,nb,da,db,pa,pb,ca,cb,ta,tb,gooda,goodb=v
    must(j==idx and order==(j.bit_count()&1) and n<=idx,'sequence or order mismatch')
    must(1<=w<=2048 and 1<=h<=2600 and max(na,nb)<=8,'invalid target')
    must(max(da,db)<=w*h and (da>0)==(na>0) and (db>0)==(nb>0),'invalid regions')
    for painted,copied,damage in ((pa,ca,da),(pb,cb,db)):
        # Moved pixels can subsequently need overpainting, for example a fixed badge.
        must(max(painted,copied)<=damage<=painted+copied,'invalid copy/paint coverage')
        must(painted+copied-damage<=min(copied,damage//2),'scroll exceeds search budget')
    must(db<=da and pb<=pa,'more damage or paint than baseline')
    must((gooda,goodb)==(1,1),'full render mismatch')
    must(n!=0 or da==db==pa==pb==w*h,'reset did not redraw the whole frame')
    return v
def summarize(rows):
    def arm(k):
        return dict(regions=sum(v[5+k] for v in rows),dirty=sum(v[7+k] for v in rows),
            painted=sum(v[9+k] for v in rows),copied=sum(v[11+k] for v in rows),
            overpaint=sum(v[9+k]+v[11+k]-v[7+k] for v in rows),scroll_frames=sum(v[11+k]>0 for v in rows),ns=sum(v[13+k] for v in rows))
    def counts(group):
        return dict(less=sum(v[9]>v[10] for v in group),same=sum(v[9]==v[10] for v in group),
                    more=sum(v[9]<v[10] for v in group))
    return dict(frames=len(rows),pixels=sum(v[2]*v[3] for v in rows),
        original_policy=arm(0),revised_policy=arm(1),painted=counts(rows),
        per_order=[counts([v for v in rows if v[4]==k]) for k in (0,1)],
        cold=sum(v[1]==0 for v in rows),both_match=True)


def events(raw, closed=True):
    require(len(raw) <= 96*1024*1024, "too much output")
    if not closed:
        raw = raw[:raw.rfind(b"\n")+1]
    hits = [line for line in raw.splitlines() if b"GPUI_PAIR_3576" in line]
    require(0 < len(hits) <= 16000 and len(hits) == raw.count(b"GPUI_PAIR_3576"), "incomplete paired trace")
    result = []
    for i, line in enumerate(hits):
        value = trace(line.decode("ascii"), i)
        require(value[13] > 0 and value[14] > 0, "zero render time")
        result.append(value)
    return result



def strict(value, expected):
    if type(value)!=type(expected):return False
    if type(expected) is dict:return value.keys()==expected.keys() and all(strict(value[k],v) for k,v in expected.items())
    if type(expected) is list:return len(value)==len(expected) and all(strict(a,b) for a,b in zip(value,expected))
    return value==expected


def timings(rows,marks,size):
    require(type(rows) is list and len(rows) <= 16000 and
            all(type(r) is list and len(r)==17 and all(type(x) is int and x>=0 for x in r) for r in rows), "records")
    all_rows=[trace('GPUI_PAIR_3576 '+' '.join(map(str,r)),i) for i,r in enumerate(rows)]
    require(all(r[13]>0 and r[14]>0 and r[8]<=r[7] for r in all_rows), "timing or grouping invariant")
    require(type(marks) is list and len(marks)==7 and all(type(i) is int for i in marks)
            and 0 < marks[0] < marks[-1] == len(rows) and all(a < b for a,b in zip(marks,marks[1:])), "sample boundaries")
    section=all_rows[marks[0]:]
    require(len(section)>=30 and all(r[2:4]==tuple(size) for r in section), "no stable chat")
    require(all(a[1]+1==b[1] for a,b in zip(section,section[1:])), "renderer reset")
    require(all(any(r[7]>0 for r in all_rows[a:b]) for a,b in zip(marks,marks[1:])), "quiet interval")
    by_interval=[summarize(all_rows[a:b]) for a,b in zip(marks,marks[1:])]
    by_order=[summarize([r for r in section if r[4]==seq]) for seq in (0,1)]
    summary=summarize(section)
    def smaller(q,key):return q['revised_policy'][key]<q['original_policy'][key]
    def improves(q):return smaller(q,'ns') and smaller(q,'painted')
    totals=dict(summary=summary,windows=by_interval,order=by_order,
                both_orders_faster=all(improves(q) for q in by_order),
                improved_windows=sum(improves(q) for q in by_interval),
                pixels_checked=sum(r[2]*r[3] for r in all_rows))
    return totals


def render_record(path):
    require(path.is_file() and path.stat().st_size<=96*1024*1024, "sample output too large")
    return events(path.read_bytes(),False)


def live_run(app,home,window,path,trace_path,label,hz,verified):
    proc=Path('/proc')/str(app.pid)
    def check():
        check_app(app,app.pid)
        require((proc/'exe').resolve()==path.resolve() and opened(home,label),'lost process')
        require(state(window,True)==size,'changed window')
    size=state(window,True)
    time.sleep(8)
    check()
    first=pixels(window)
    gate=home/'arrivals'
    require(not os.path.lexists(gate), 'gate opened early')
    with gate.open('xb') as f:f.write(b'go')
    time.sleep(4)
    check()
    second=pixels(window)
    samples=[]
    marks=[]
    rows=[]
    for i in range(PERIOD//STEP+1):
        if i:time.sleep(max(0.,(samples[0][0]-time.monotonic_ns())/1e9 + i*STEP))
        samples.append(sample(proc))
        if label=='pairs':
            rows=render_record(trace_path)
            marks.append(len(rows))
        check()
    end=pixels(window)
    require(second!=end and first!=end, "static group")
    observed=trace_path.read_bytes()
    require(b'StressChat: seeded 60 messages per history, rate 10' in observed, 'stress plan unavailable')
    require((b'GPUI_PAIR_3576' in observed)==(label=='pairs'), 'unexpected observer')
    data=dict(label=label,peer=GROUP,profile=FIXTURE_SHA,hz=hz,size=list(size),match=verified,
              frames=[first,second,end],samples=samples,processor=analyze(samples,hz))
    if label=='pairs':
        values=[list(v) for v in rows]
        data['comparison']=dict(rows=values,marks=marks,results=timings(values,marks,size))
    return data


def live_review(data,label):
    keys={'label','peer','profile','hz','size','match','frames','samples','processor'}
    if label=='pairs':keys.add('comparison')
    require(label in LIVE and set(data)==keys and data['label']==label and data['peer']==GROUP and data['profile']==FIXTURE_SHA, 'different group')
    require(data['match'] in ('pid','private-display') and type(data['size']) is list
            and len(data['size'])==2 and all(type(t) is int for t in data['size']) and
            700<=data['size'][0]<=1440 and 400<=data['size'][1]<=960, 'screen')
    sig=data['frames']
    require(type(sig) is list and len(sig)==3 and all(re.fullmatch('[a-f0-9]{64}',x) for x in sig)
            and sig[0]!=sig[2] and sig[1]!=sig[2], 'group did not change')
    require(strict(data['processor'],analyze(data['samples'],data['hz'])), 'load accounting')
    if label in NATIVE:require(data['match']=='pid' and data['size'][0]<=1200 and data['size'][1]<=780,'native window')
    if label=='pairs':
        c=data['comparison']
        require(set(c)=={'rows','marks','results'} and strict(c['results'],timings(c['rows'],c['marks'],data['size'])), 'paired data')


def library_id(app, expected):
    lines=Path(f"/proc/{app.pid}/maps").read_text().splitlines()
    mapped=[q.split(None,5) for q in lines if "/libloom_gpui.so" in q]
    require(mapped and all(len(q)==6 for q in mapped),"missing GPUI image")
    path=Path(mapped[0][5])
    require(path==Path("/app/lib/libloom_gpui.so") and path.is_absolute() and path.resolve()==path,
            "unexpected renderer path")
    h=hashlib.sha256()
    with path.open("rb") as binary:
        st=os.fstat(binary.fileno())
        for row in mapped:
            dev=os.makedev(*(int(x,16) for x in row[3].split(":")))
            require(row[5]==str(path) and dev==st.st_dev and int(row[4])==st.st_ino, "unverified renderer")
        for chunk in iter(lambda:binary.read(1024*1024),b""):h.update(chunk)
    require(any("x" in q[1] for q in mapped) and h.hexdigest()==expected, "different renderer")


def openbox(home, options):
    # The WM publishes _NET_SUPPORTING_WM_CHECK before it starts mapping
    # new clients. Wait for its startup callback on this private display.
    ready = home / "wm-ready"
    require(home == Path.cwd() and re.fullmatch(r"/tmp/gpui3576-[a-z0-9_]+",str(home))
            and not os.path.lexists(ready), "test directory")
    wm = sp.Popen(["openbox", "--sm-disable", "--startup", "/usr/bin/touch " + str(ready)], **options)
    try:
        for _ in range(150):
            require(wm.poll() is None, "window manager")
            if ready.is_file() and ready.resolve() == ready and ready.stat().st_uid == os.getuid():
                check = run("xprop", "-root", "_NET_SUPPORTING_WM_CHECK", optional=True)
                if re.search(rb"window id # 0x[1-9a-fA-F][0-9a-fA-F]*", check):
                    return wm
            time.sleep(.1)
        raise ValueError("window manager")
    except BaseException:
        stop(wm)
        raise


def inside(path, label, image):
    isolated(True)
    home = Path(os.environ["HOME"]).resolve(strict=True)
    require(home == Path.cwd() and home.parent == Path("/tmp") and home.name.startswith("gpui3576-"), "unexpected profile")
    require(label in LABELS and os.environ.get("TG_OFFLINE_SEED_ONLINE")=="0" and
            (os.environ.get("TG_SAMPLE_DAMAGE_3576") == "1") == (label == "pairs"), "diagnostic only")
    require(path == APP and path.is_file() and path.resolve()==APP, "unexpected app")
    require(os.environ.get("GPUI_RENDERER")=="cpu" and os.environ.get("TG_OFFLINE_SEED_STRESS_PEER")==(GROUP if label in LIVE else PEER), "sample settings")
    if label in LIVE:
        require(os.environ.get("TG_OFFLINE_SEED_STRESS_GATE")==str(home/"arrivals") and digest((home/"empty/stress.json").read_bytes())==FIXTURE_SHA, "group inputs")
    hidden = dict(stdin=sp.DEVNULL, stdout=sp.DEVNULL, stderr=sp.DEVNULL)
    wm = openbox(home, hidden)
    app = None
    try:
        trace = home / "sample.trace"
        with trace.open("xb") as file:
            app = sp.Popen(command(path, home, label), **{**hidden, "stderr":file})
        window, matching = locate(app, home, label)
        library_id(app,image)
        hz = os.sysconf("SC_CLK_TCK")
        if label in LIVE:
            result = live_run(app,home,window,path,trace,label,hz,matching)
            live_review(result,label)
            require(wm.poll() is None, "lost sample")
            library_id(app,image)
            put(home / "timing.json", result)
            return
        result = {"label": label, "hz": hz, "match": matching, "peer": PEER, "phases": {}}
        for phase in PHASES:
            if phase == PHASES[1]:
                run("xdotool", "windowminimize", window)
            result["phases"][phase] = measure(app, path, window, label, phase, hz)
        require(opened(home,label) and wm.poll() is None, "lost session")
        check_app(app, app.pid)
        require(b"GPUI_PAIR_3576" not in trace.read_bytes(), "instrumented idle")
        library_id(app,image)
        validate(result, label)
        put(home / "timing.json", result)
    finally:
        stop(app)
        stop(wm)


def validate(result, label):
    require(label in ("before", "after") and set(result) == {"label","hz","match","peer","phases"}
            and result["label"] == label and result["peer"] == PEER, "unknown result")
    require(result["match"] in ("pid", "private-display") and set(result["phases"]) == set(PHASES), "wrong session")
    chat, mini = (result["phases"][key] for key in PHASES)
    require(re.fullmatch("[a-f0-9]{64}", chat["frame"]) and mini["frame"] is None, "bad window evidence")
    require(chat["size"] == mini["size"] and 700 <= chat["size"][0] <= 1440 and 400 <= chat["size"][1] <= 960, "chat size")
    for phase in (chat, mini):
        require(strict(phase["summary"],analyze(phase["samples"], result["hz"]))
                and phase["verified"] == len(phase["samples"]) + 1, "altered summary")
    previous, next_sample = chat["samples"][-1], mini["samples"][0]
    require(previous[6] == next_sample[6] and next_sample[0] - previous[0] >= 14_000_000_000, "bad session order")
    require(all(next_sample[i] >= previous[i] for i in (1, 2, 3, 4)), "counter reset")



def preflight(home):
    isolated(True)
    require(home==Path.cwd() and home.parent==Path('/tmp') and home.name.startswith("gpui3576-"), "test directory")
    null=dict(stdin=sp.DEVNULL,stdout=sp.DEVNULL,stderr=sp.DEVNULL)
    wm = openbox(home, null)
    box=None
    try:
        box=sp.Popen(['xmessage','-name','check3576','-title','check3576','-geometry','1200x780+60+40','Offline sample test'],**null)
        for _ in range(50):
            ids=run('xdotool','search','--onlyvisible','--name','^check3576$',optional=True).split()
            if ids:break
            time.sleep(.1)
        require(len(ids)==1 and ids[0].isdigit(),'sample window')
        win=ids[0].decode('ascii')
        run('xdotool','windowactivate','--sync',win)
        require(state(win,True)==(1200,780),'geometry')
        pixels(win)
        run('xdotool','windowminimize',win)
        for _ in range(45):
            try:
                state(win,False)
                break
            except ValueError:time.sleep(.1)
        else:raise ValueError('no minimize')
        put(home/'timing.json',dict(visible=True,minimized=True))
    finally:
        stop(box)
        stop(wm)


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



def wayland_geometry(tree, pid):
    """Verify exactly one native client on the private headless output."""
    todo=[tree]
    screens=[]
    windows=[]
    while todo:
        node=todo.pop()
        require(isinstance(node,dict),'invalid tree')
        if node.get('type')=='output' and node.get('name')!='__i3':
            screens.append(node)
        if node.get('pid') is not None:
            windows.append(node)
        for key in ('nodes','floating_nodes'):
            children=node.get(key,[])
            require(type(children) is list,'invalid tree')
            todo.extend(children)
    require(len(screens)==1 and screens[0].get('name')=='HEADLESS-1'
            and screens[0].get('scale',1)==1 and
            screens[0].get('rect')==dict(x=0,y=0,width=1200,height=780),'wrong virtual screen')
    if pid is None:
        require(not windows,'nonempty virtual display')
        return (0,0,1200,780)
    if not windows:return None
    require(len(windows)==1,'unexpected windows')
    win=windows[0]
    require(win.get('pid')==pid and win.get('shell')=='xdg_shell','not a sample Wayland window')
    if win.get('focused') is not True:return None
    outer,inner=win['rect'],win['window_rect']
    require(all(type(r[k]) is int for r in (outer,inner) for k in ('x','y','width','height')),'invalid window geometry')
    x,y=outer['x']+inner['x'],outer['y']+inner['y']
    w,h=inner['width'],inner['height']
    if w<=0 or h<=0:return None
    require(0<=x<=1200-w and 0<=y<=780-h and w>=700 and h>=400,'native geometry')
    return x,y,w,h


class WaylandWindow:
    def __init__(self,root,manager):
        self.wm=manager
        self.pid=None
        self.ipc=root/f'sway-ipc.{os.getuid()}.{manager.pid}.sock'
        self.bounds=None
        limit=time.monotonic()+25
        while time.monotonic()<limit:
            require(manager.poll() is None,'Sway exited')
            displays=[p for p in root.glob('wayland-*') if p.is_socket()]
            require(len(displays)<=1,'multiple displays')
            if displays and self.ipc.is_socket():
                self.display=displays[0]
                self.identity=tuple(own_socket(p,manager.pid) for p in (self.display,self.ipc))
                os.environ['WAYLAND_DISPLAY']=self.display.name
                return
            time.sleep(.15)
        raise ValueError('no private Wayland display')

    def view(self):
        require(self.wm.poll() is None and os.environ.get('WAYLAND_DISPLAY')==self.display.name
                and 'DISPLAY' not in os.environ,'changed Wayland session')
        for path,(dev,ino,pid) in zip((self.display,self.ipc),self.identity,strict=True):
            info=path.lstat()
            require(path.resolve(strict=True)==path and (info.st_dev,info.st_ino)==(dev,ino)
                    and stat.S_ISSOCK(info.st_mode) and info.st_uid==os.getuid() and pid==self.wm.pid,
                    'changed virtual socket')
        tree=json.loads(run('/usr/bin/swaymsg','-s',str(self.ipc),'-r','-t','get_tree'))
        return wayland_geometry(tree,self.pid)

    def size(self):
        require(self.bounds is not None and self.bounds==self.view(),'native window changed')
        return self.bounds[2:]

    def stamp(self):
        w,h=self.size()
        x,y=self.bounds[:2]
        raw=run('/usr/bin/grim','-s','1','-g',f'{x},{y} {w}x{h}','-t','ppm','-')
        require(raw.startswith(b'P6\n') and len(raw)>3*w*h,'bad virtual frame')
        header,body=raw[:-3*w*h],raw[-3*w*h:]
        require(header.split()==[b'P6',str(w).encode(),str(h).encode(),b'255'],'wrong virtual image')
        if self.pid is not None:require(max(body)-min(body)>32,'no visible chat')
        return digest(body)


def wayland_session(label,image):
    isolated(True,wayland=True)
    home=Path(os.environ['HOME']).resolve(strict=True)
    require(home==Path.cwd() and home.parent==Path('/tmp') and home.name.startswith('gpui3576-')
            and os.environ['XDG_RUNTIME_DIR']==str(home) and home.stat().st_mode & 0o077==0
            and os.environ['GDK_BACKEND']=='wayland' and os.environ.get('GPUI_RENDERER')=='cpu'
            and os.environ.get('TG_OFFLINE_SEED_ONLINE')=='0' and 'TG_SAMPLE_DAMAGE_3576' not in os.environ,
            'unexpected Wayland environment')
    require(label in (*NATIVE,'wl-preflight'),'unknown Wayland sample')
    configuration=home/'sway.conf'
    with configuration.open('x') as f:
        f.write('xwayland disable\nseat seat0 fallback true\ndefault_border none\n'
                'output HEADLESS-1 resolution 1200x780\n')
    opts=dict(stdin=sp.DEVNULL,stdout=sp.DEVNULL,stderr=sp.DEVNULL)
    env=dict(os.environ,WLR_BACKENDS='headless',WLR_HEADLESS_OUTPUTS='1',WLR_LIBINPUT_NO_DEVICES='1',WLR_RENDERER='pixman')
    wm=sp.Popen(['/usr/bin/sway','-c',str(configuration)],env=env,**opts)
    app=None
    try:
        screen=WaylandWindow(home,wm)
        time.sleep(.5)
        screen.bounds=screen.view()
        screen.stamp()
        if label=='wl-preflight':
            put(home/'timing.json',{'native':True,'size':list(screen.size())})
            return
        require(APP.is_file() and APP.resolve()==APP and os.environ.get('TG_OFFLINE_SEED_STRESS_PEER')==GROUP
                and os.environ.get('TG_OFFLINE_SEED_STRESS_GATE')==str(home/'arrivals')
                and digest((home/'empty/stress.json').read_bytes())==FIXTURE_SHA,'sample settings')
        trace=home/'sample.trace'
        with trace.open('xb') as f:
            app=sp.Popen(command(APP,home,label),**{**opts,'stderr':f})
        screen.pid=app.pid
        wait=time.monotonic()+72
        while time.monotonic()<wait:
            check_app(app,app.pid)
            if opened(home,label):
                screen.bounds=screen.view()
                if screen.bounds:break
            time.sleep(.3)
        else:
            raise ValueError('no native window')
        library_id(app,image)
        result=live_run(app,home,screen,APP,trace,label,os.sysconf('SC_CLK_TCK'),'pid')
        library_id(app,image)
        live_review(result,label)
        put(home/'timing.json',result)
    finally:
        stop(app)
        stop(wm)



def launch(label,image):
    isolated()
    require(label in (*LABELS,'preflight','wl-preflight') and set(os.environ)<={'PATH','LANG','CI','LC_CTYPE','LC_ALL'}
            and os.environ.get('CI')=='true', "isolated environment")
    with tempfile.TemporaryDirectory(prefix='gpui3576-',dir='/tmp') as name:
        home=Path(name).resolve(strict=True)
        cmd=['xvfb-run','-a','-s','-screen 0 1440x960x24 -nolisten tcp','dbus-run-session','--',
             '/usr/bin/python3','-I','-B',str(Path(__file__).resolve()),'session',label,image]
        selection='before' if label in ('preflight','wl-preflight') else label
        setup=profile(home,selection)
        if label in (*NATIVE,'wl-preflight'):
            cmd=cmd[cmd.index('dbus-run-session'):]
            setup.update(GDK_BACKEND='wayland',XDG_SESSION_TYPE='wayland')
        machine=sp.Popen(cmd,cwd=home,env=setup,
                         start_new_session=True,stdin=sp.DEVNULL,stderr=sp.PIPE,stdout=sp.PIPE)
        try:stdout,stderr=machine.communicate(timeout=305)
        except sp.TimeoutExpired:
            try:os.killpg(machine.pid,signal.SIGKILL)
            except ProcessLookupError:pass
            machine.wait(timeout=8)
            raise ValueError('private session timeout') from None
        if machine.returncode:
            # xvfb-run merges the child's stderr into stdout.
            failure = stdout + b"\n" + stderr
            tail=re.findall(rb'(?:ValueError|TimeoutExpired|FileNotFoundError|PermissionError): ([A-Za-z0-9 _.-]{1,74})',failure)
            # No raw stderr, screenshots, paths, isolated profiles or text leave the container.
            public={b'missing profile marker or window',b'no minimize',b'no stable chat',b'quiet interval',
                    b'lost process',b'window changed',b'unexpected renderer path',b'different renderer',
                    b'incomplete image',b'geometry',b'sample window',b'window manager',b'stress plan unavailable',
                    b'renderer reset',b'no minimized window',b'Telegram exited',b'sample boundaries',
                    b'Sway exited',b'no private Wayland display',b'no native window',b'native window changed',
                    b'not a sample Wayland window',b'wrong virtual screen',b'wrong virtual image',
                    b'bad virtual frame',b'unexpected windows',b'static group',b'different group',b'no active chat',b'missing GPUI image',
                    b'isolated environment',b'full render mismatch',b'changed window'}
            reason=tail[-1].decode('ascii') if tail and tail[-1] in public else 'inconclusive'
            print('sample-error',label,machine.returncode,digest(failure),reason,file=sys.stderr,flush=True)
            raise SystemExit(1)
        result=json.loads((home/'timing.json').read_bytes())
        if label in LIVE:live_review(result,label)
        elif label=='preflight':require(result==dict(visible=True,minimized=True),'display check')
        elif label=='wl-preflight':require(strict(result,dict(native=True,size=[1200,780])),'virtual display check')
        else:
            require(stdout.count(b'idle-part ')==2,'partial window data')
            validate(result,label)
        print(json.dumps(dict(label=label,image=image,result=result),sort_keys=True,separators=(',',':')),flush=True)


def main():
    require(sys.flags.isolated and not sys.flags.optimize and sys.flags.dont_write_bytecode,'isolated interpreter')
    mode,label,image=sys.argv[1:]
    require(mode in ('run','session') and label in (*LABELS,'preflight','wl-preflight')
            and re.fullmatch('[0-9a-f]{64}',image),'arguments')
    if mode=='run':launch(label,image)
    elif label in (*NATIVE,'wl-preflight'):wayland_session(label,image)
    elif label=='preflight':preflight(Path(os.environ['HOME']).resolve(strict=True))
    else:inside(APP,label,image)


if __name__=='__main__':main()
