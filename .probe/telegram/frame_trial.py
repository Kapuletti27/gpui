"""One offline application, two plain renderers and a paired draw diagnostic. No user account."""
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import stat
import shutil
import subprocess as sp
import sys
from time import monotonic

HERE = Path(__file__).resolve().parent
CLIENT = "97cdc4700e357624804dac77bb436b4f2ff71bf2"
BASE = "1be4d1119016d35a259ba3063980c4d4f13bc825"
PIN = "c6f931bb883ef322298628c2870fe50f75e1fe10"
IOS = "d62a89b342c4ab882b6f6fd3515d24b5a45b38d3"
BRANCH = "verify/cpu-damage-stress-97cd-m11-30"
MODULES = ("packages/Loom", "third-party/widget-sandbox", "third-party/twidget", "submodules/tlottie",
           "submodules/tg_owt", "submodules/tgcalls", "submodules/libprisma", "submodules/tinyasr", "tools/agent-harness")
NESTED = ("third-party/mtproto-engine", "third-party/td/td")
WINDOW = "rust/window/Cargo.toml"
LOOM = "packages/Loom/Devkit/gpui"
CRATES = ("gpui", "gpui_platform", "gpui_renderer_cpu", "gpui_renderer_wgpu", "gpui_renderer_metal")

def require(ok, message):
    if not ok:
        raise ValueError(message)


def sha(path):
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def blob(data):
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def git(where, *args):
    return sp.check_output(["git", "--no-optional-locks", "-C", where, *args], text=True).strip()


def announce(name, **fields):
    print(name, json.dumps(fields, sort_keys=True), flush=True)


LIB = "libloom_gpui.so"
PATCH = HERE / "cpu/changes.diff"
OBSERVER = HERE / "cpu/observer.diff"
SCRIPT = HERE / "cpu/capture.py"
IMAGE = "ubuntu@sha256:2cdbdced2e493da98397988c0b9d4da21e8d4e4294a9bda51ee17d2df95e246a"
DOCKER = ["/usr/bin/docker", "--host", "unix:///var/run/docker.sock"]
HOST = {
    "tools/engine/stage.py": "94cde7561e48261967534034e916fdbaae23a697",
    "tools/engine/README.md": "5860c69b336fd7f4fa51d61232a0f54102c7b2ab",
    "tools/package-app/package.py": "32fbe81de989944812eda850eebd86f41cb0c777",
    "packages/TelegramHost/package.json": "da8a28578b94d39d47433912d24f5c5bfcb7d6d6",
    "packages/TelegramHost/build.py": "51a3ae090f61778abc3f2ffc230385e601207017",
    "packages/TelegramHost/Sources/TelegramDesktop/main.swift": "22064383931c7007e4eb135b019e03517f8075db",
    "packages/TelegramHost/Sources/TelegramStart/StartApp.swift": "1dec098fdb6010a735feded4041f0a1029a31a77",
    "packages/TelegramHelpers/Sources/TelegramHelpers/OfflineAccountSeed.swift": "1135062000ccf20febb9439fd7c7e37472240cf3",
    "packages/TelegramHelpers/Sources/TelegramHelpers/OfflineAccountStress.swift": "e75de853300197d355a775999a34ec16ce447c68",
    "rust/window/Cargo.toml": "2a044c301fd1a9b85f38c1c86a961ad9559f9c66",
    "tools/stress-chat/content.json": "53892536222f1131a8bea318ab6ccdbad08a4086",
    "tools/stress-chat/history.json": "0a32411d3550b8ed1404716de863f10a34fc5677",
    "tools/stress-chat/fixtures.py": "b1d5be73be163c3ef758ce85adb23b6794dec267",
    "tools/stress-chat/launcher.py": "4d2b1618956bd7a9639d0119c31b759b88075710",
    "packages/Loom/Devkit/gpui/Cargo.toml": "540c8bc6a67d43e676c98dacc56cc6170ed4bb73",
    "packages/Loom/Devkit/gpui/Cargo.lock": "6c58ab5f19ab91af9f785495294d1238f87921fc",
    "packages/LoomWidgets/Package.swift": "559c61f1968faaee2e0f590c04450a881a860680",
    "packages/LoomWidgets/Sources/LoomWidgets/LoomWidgetSession.swift": "9a729f1be901669edefac2f4135c23e8f48bd98a",
    "tools/engine/Package.swift": "48e84dc7776366cc13c5983faee9b7f4f043677f"
}
CHECKS = {
    "debug-bundle/pack.py": "61c6e344e54d753decff2c4fd6df04d068259d6e5150b95edc92a34545b29a9f",
    "cpu/Dockerfile": "7ca2c0a89e37e0642e4dec8fed3d6220870ead9124ed9de185221301b28b2724",
    "cpu/capture.py": "42203db3a3ef83225452c4fbfa78867d680ba369b2602ab1750cb7fd23f11497",
    "cpu/changes.diff": "b3fafd1e0c241dba169addef0f83537a749c4793c9dff0468fb9891af456f455",
    "cpu/observer.diff": "c9b13e706ee46edb706294f5d719948a3e64faaebe7d2d6f5fb58d6a31f23c2f"
}
PINS = {
    "packages/InstantPageRendering/Sources/InstantPageCore/Article/InstantPageSuspiciousSender.swift": "b57f9131b20cfe5d50abf306e40e4a052b72e961",
    "submodules/TelegramCore/Sources/SyncCore/SyncCore_RichText.swift": "9a7ef98bdf7a7d8b4053b61a2af7f3e7327b7142",
    "submodules/TelegramCore/FlatSerialization/Models/RichText.fbs": "52f3813fcaf1791464c4dc79d1ec9e5e8da8dba9",
    "packages/AuthUI/Sources/AuthUI/SignInRequests.swift": "9e47dedb7be62ea3e461e87360f0254e080bf977",
    "submodules/TelegramCore/Sources/Authorization.swift": "2864a9417aeddd7289b6fd987eb77bad78b62a50",
    "submodules/TelegramCore/Sources/TelegramEngine/Utils/EngineTestStorage.swift": "03af9a5c3cc08e862076b6a2f6d199ec982bf927"
}
ARM = {
    "pin": "c6f931bb883ef322298628c2870fe50f75e1fe10",
    "product_source": "8b50841b500dfd7b86c184d8bbeb3e2ac5002cad",
    "patch": "b3fafd1e0c241dba169addef0f83537a749c4793c9dff0468fb9891af456f455",
    "diagnostic": "c9b13e706ee46edb706294f5d719948a3e64faaebe7d2d6f5fb58d6a31f23c2f",
    "before": {
        "crates/gpui_renderer_cpu/src/shadow.rs": "dc6e217b47a813457635c42e756b082295866fc61d208de140606b2151ac2e12",
        "crates/gpui_renderer_cpu/src/paint.rs": "6b6e73bdfd4518a5c472e24f217dc2d33cb005516e75fa24264b837d41e2656f",
        "crates/gpui_renderer_cpu/src/path.rs": "d888a63da782c3722e7107f2867b56d796217f8787ad7f4de8ca8f79a23bc38d",
        "crates/gpui_renderer_cpu/src/scroll/tests.rs": "ccab53da3a6d44755ec37cf3652bdb373f0ff70ac570f5e53f2d50dc42ea7fcf",
        "crates/gpui_renderer_cpu/src/renderer.rs": "beff0805d83e423b4279412e13179fda7ffc99dbedca4b9d7ac1ea6124fcc08b",
        "crates/gpui_renderer_cpu/build.rs": "3d6a971860f00b3e7b81b08be63feb92af90b632f0cfcba6f19f143909921b9c",
        "crates/gpui_renderer_cpu/src/scroll.rs": "b8565e31e5e30de841444d936380c8e993e91b7862a46e3d378fbc3dd8a0c78e",
        "crates/gpui/src/scene/damage.rs": "09887869cc2fdde1544155337ddc2a4f646538ffce5e8667c815caebf1ff803c",
        "crates/gpui_platform_linux/src/linux/wayland/cpu_surface.rs": "f31675e327b839806cfb68e2c15f1b6fd5a8c1e4010a8ecba18f3b0cd07a1ca6",
        "crates/gpui_renderer_cpu/src/canvas.rs": "859cacf6c6f884b7937f96564e0bfd77dd31836179c7ed6bfc55e56e2fa42c0a",
        "crates/gpui_renderer_cpu/src/frame.rs": "d4caf9754f348bdc91b13ec609a21181bc2b907d68c3e3b25ce614931d8fd8ce"
    },
    "product": {
        "crates/gpui_renderer_cpu/build.rs": "f8be613a55f5576278539b6b1bfb29582d5cef473830c728c62c09e02c5c4cb6",
        "crates/gpui/src/scene/damage.rs": "dd8f44e3b38f9c665857c77816e5ef18b1cdf8228bb878f61283017f9d5a105f",
        "crates/gpui_platform_linux/src/linux/wayland/cpu_surface.rs": "034c992e7c2be9fb11b9730642808c8c4e050753f2b55ffd1c4d60f3363d4e35",
        "crates/gpui_renderer_cpu/src/canvas.rs": "d5725cc498ca44dfc400ada37c2c6ed90e9519429d875a2bb723443263457460",
        "crates/gpui_renderer_cpu/src/frame.rs": "b217d4fa528fb5a8629858bb642a6e5bb84d34d634c346b798ceb4ffe5310eb4",
        "crates/gpui_renderer_cpu/src/paint.rs": "22d69a39855fd94998e2a5ee8d739b20a6d25c4c92bb735a805ce7320922c38c",
        "crates/gpui_renderer_cpu/src/path.rs": "55160bde4f982b70697ec284f57bc7109c4eca439d14dfb06e3c5efc24e7000d",
        "crates/gpui_renderer_cpu/src/renderer.rs": "971f4fe090d97549f200d773f94c8f3ca4fc78f3cbd352c407564aab2b302229",
        "crates/gpui_renderer_cpu/src/scroll.rs": "1370fe498c32147fa46ab3d0a591721eba74b66a9cf3b7dd33b7b35603daf34e",
        "crates/gpui_renderer_cpu/src/shadow.rs": "514bec669b7420cff3d3a8211826b29677c8023f76f76a69bd63d13e6ebe1d0b",
        "crates/gpui_renderer_cpu/src/scroll/tests.rs": "9caeba9b79f2064e3a008206bcb363352b393f19b3107e7ee17d0b542fea58c2",
        "release_notes/fixed/cpu-clipped-colors.md": "ae6120b77b27101c6f2ca4519909d2bd6cd86ee81ae8f4155a1955d60a9c21cc",
        "release_notes/fixed/popup-damage-gap.md": "557557f5ef65688e91fac1e7f42f0358cd792dadad43b46e3daf03bafa6bd30e"
    },
    "instrumented": {
        "crates/gpui_renderer_cpu/build.rs": "f8be613a55f5576278539b6b1bfb29582d5cef473830c728c62c09e02c5c4cb6",
        "crates/gpui/src/scene/damage.rs": "e8aacaa0a24d5bea6bcd6f537ed7eb4bdbfeb3b2ea8c8a548f8059b5b88f2b41",
        "crates/gpui_platform_linux/src/linux/wayland/cpu_surface.rs": "034c992e7c2be9fb11b9730642808c8c4e050753f2b55ffd1c4d60f3363d4e35",
        "crates/gpui_renderer_cpu/src/canvas.rs": "d5725cc498ca44dfc400ada37c2c6ed90e9519429d875a2bb723443263457460",
        "crates/gpui_renderer_cpu/src/frame.rs": "b217d4fa528fb5a8629858bb642a6e5bb84d34d634c346b798ceb4ffe5310eb4",
        "crates/gpui_renderer_cpu/src/paint.rs": "22d69a39855fd94998e2a5ee8d739b20a6d25c4c92bb735a805ce7320922c38c",
        "crates/gpui_renderer_cpu/src/path.rs": "55160bde4f982b70697ec284f57bc7109c4eca439d14dfb06e3c5efc24e7000d",
        "crates/gpui_renderer_cpu/src/renderer.rs": "242f6fedf288c3450b1e110a5e457bf49cd1a79f5a1c230aa66900bb0f5f2d64",
        "crates/gpui_renderer_cpu/src/scroll.rs": "1370fe498c32147fa46ab3d0a591721eba74b66a9cf3b7dd33b7b35603daf34e",
        "crates/gpui_renderer_cpu/src/shadow.rs": "514bec669b7420cff3d3a8211826b29677c8023f76f76a69bd63d13e6ebe1d0b",
        "crates/gpui_renderer_cpu/src/scroll/tests.rs": "9caeba9b79f2064e3a008206bcb363352b393f19b3107e7ee17d0b542fea58c2",
        "release_notes/fixed/cpu-clipped-colors.md": "ae6120b77b27101c6f2ca4519909d2bd6cd86ee81ae8f4155a1955d60a9c21cc",
        "release_notes/fixed/popup-damage-gap.md": "557557f5ef65688e91fac1e7f42f0358cd792dadad43b46e3daf03bafa6bd30e"
    }
}
PLAN_SHA = "e484ce5ededbd671e5351865c0b24ab604647f75f4ea06ef18c1c2cd24432059"


def source_checks():
    for key, digest in CHECKS.items():
        path = HERE / key
        require(path.is_file() and path.resolve() == path and sha(path) == digest, "diagnostic " + key)
        if path.suffix == ".py":
            compile(path.read_bytes(), key, "exec")
    require(PIN == ARM["pin"] and sha(PATCH) == ARM["patch"] and sha(OBSERVER) == ARM["diagnostic"], "wrong patch")


def verify_sources(client, core):
    source_checks()
    ios = client / "submodules/telegram-ios"
    require(git(client,"rev-parse","HEAD:submodules/telegram-ios") == "3424044f5e30f889be71d1c5f54e7dd8f7614a12", "client reference")
    require(git(ios,"rev-parse","HEAD^") == "309663a4e5b7b560b1fcbcca5b5966f09b69410d", "mirror parent")
    require(git(client,"rev-parse","HEAD:packages/Loom") == BASE, "different Loom")
    require(git(core,"rev-parse","HEAD") == PIN and not git(core,"status","--porcelain"), "different GPUI")
    for key, want in {**HOST, **PINS}.items():
        file = (ios if key.startswith("submodules/") else client) / key
        require(file.resolve()==file and blob(file.read_bytes())==want, "source " + key)
    manifest=(client / LOOM / "Cargo.toml").read_text()
    require(manifest.count('git = "https://github.com/TelegramMessenger/gpui", rev = "' + PIN + '"') >= 5, "GPUI pin")
    require('"wayland", "x11"' in manifest and
            '.define("TELEGRAM_PAGE_BLOCK_GROUP_API")' in (client / "tools/engine/Package.swift").read_text(),
            "missing native targets or schema option")
    widgets=(client/"packages/LoomWidgets/Package.swift").read_text()
    require('let portableOnly = true' in widgets and 'portableOnly ? [] : [.product(name: "Loom2D"' in widgets,
            "unexpected platform selection")
    check_core(core, "before")
    git(core, "apply", "--check", "--whitespace=error-all", str(PATCH))
    startup = (client / "packages/TelegramHost/Sources/TelegramStart/StartApp.swift").read_text()
    peer = 'if open(screen, state: peer.map { ["peerId": .int($0)] } ?? [:])'
    main = (client / "packages/TelegramHost/Sources/TelegramDesktop/main.swift").read_text()
    require(peer in startup and 'appendingPathComponent("stress-peer")' in startup and
            'environment["TG_OFFLINE_SEED_STRESS_PEER"] == String(peer)' in startup and
            'take("--peer").flatMap(Int.init)' in main and
            'start.start(first: screen, peer: peer, sample: sample, story: story)' in main, "sample chat marker")


def check_core(core, which):
    required = ARM[which]
    for name,h in required.items():
        path=core / name
        require(path.resolve()==path and sha(path)==h, "wrong source " + name)
    edited={name for name,h in required.items() if name in ARM['before'] and h != ARM['before'][name]}
    new=set(required)-set(ARM['before'])
    require(set(git(core, "diff", "--name-only").splitlines())==edited and
            set(git(core, "ls-files", "--others", "--exclude-standard").splitlines())==new and
            not git(core, "diff", "--cached", "--name-only"), "unexpected edits")
    git(core, "diff", "--check")


def history(content_raw, history_raw):
    # Same order as tools/stress-chat history(60, only=['edits','stream','polls']).
    inputs=[content_raw,history_raw]
    for name,data in zip(["content","history"],inputs):
        require(blob(data)==HOST["tools/stress-chat/"+name+".json"],"different sample history")
    content,records = [json.loads(x) for x in inputs]
    chosen=[r for r in records if r["kind"] in ("edits","stream","polls")]
    require([r["kind"] for r in chosen]==["polls","stream","polls","edits","polls"], "changed scenario")
    rows=[]
    for i in range(60):
        row = dict(chosen[i%len(chosen)],author=i//4%12,reactions=1+i*13%20)
        require(row["kind"]=="polls" or row["kind"] not in content["blocks"] and
                not any(text in row["text"] for text in content["entities"]), "tagged row")
        rows.append(row)
    raw=(json.dumps({"content":content,"rows":rows,"sizes":{}},ensure_ascii=False,indent=1)+"\n").encode("utf8")
    require(hashlib.sha256(raw).hexdigest()==PLAN_SHA, "history export differs")
    return raw


def modules(client):
    require(git(client, "rev-parse", "HEAD") == CLIENT, "wrong client")
    ios = client / "submodules/telegram-ios"
    require(git(ios, "rev-parse", "HEAD") == IOS, "wrong public iOS snapshot")
    versions = {}
    for root, names in [(client, MODULES), (ios, NESTED)]:
        for name in names:
            pin = git(root, "rev-parse", "HEAD:" + name)
            expected = BASE if root == client and name == "packages/Loom" else pin
            require(git(root / name, "rev-parse", "HEAD") == expected, "submodule mismatch " + name)
            versions[name] = pin
    versions["public_ios"] = IOS
    versions["tested_loom"] = BASE
    versions["generator"] = git(ios, "rev-parse", "--verify", "52a7bbfe55^")
    announce("upstream", client=CLIENT, **versions)


def elf(path):
    require(path.is_file() and os.access(path, os.X_OK), "missing product " + path.name)
    with path.open("rb") as f:
        h = f.read(20)
    require(h[:6] == b"\x7fELF\x02\x01" and h[18:20] == b"\x3e\x00", "not an x86-64 ELF")
    return sha(path)


def diagnostic(line):
    line = re.sub(r"\x1b\[[0-9;]*m", "", line).strip()
    if not line or re.search(r"password|secret|auth[=:]|bearer |x-access-token|token=|credential|authorization|key[=:]", line, re.I):
        return ""
    line = re.sub(r"https?://[^ ]+", "[url]", line)
    line = line.replace(os.environ.get("GITHUB_WORKSPACE", "/home/runner/work/gpui/gpui"), "$workspace")
    line = line.replace(os.environ.get("RUNNER_TEMP", "/home/runner/work/_temp"), "$temp")
    return line[:320]


def monitor(name, command, client, temp, limit):
    start = monotonic()
    log = temp / (name + ".log")
    announce("start", stage=name, available_gib=shutil.disk_usage(temp).free >> 30)
    code = -1
    with log.open("xb") as out:
        with sp.Popen(command, cwd=client, stdin=sp.DEVNULL, stdout=out, stderr=sp.STDOUT, start_new_session=True) as proc:
            while proc.poll() is None:
                remaining = start + limit - monotonic()
                if remaining <= 0:
                    import signal
                    os.killpg(proc.pid, signal.SIGTERM)
                    try:
                        proc.wait(timeout=12)
                    except sp.TimeoutExpired:
                        os.killpg(proc.pid, signal.SIGKILL)
                    break
                try:
                    code = proc.wait(timeout=min(remaining, 180))
                except sp.TimeoutExpired:
                    announce("progress", stage=name, seconds=round(monotonic()-start),
                             log_bytes=log.stat().st_size, available_gib=shutil.disk_usage(temp).free >> 30)
            if proc.returncode is not None:
                code = proc.returncode
    from collections import deque
    tail = deque(maxlen=22)
    evidence = []
    errors = []
    last = ""
    with log.open(encoding="utf-8", errors="replace") as src:
        for line in src:
            if line.strip():
                last = line.strip()
            if code:
                value = diagnostic(line)
                if not value:
                    continue
                tail.append(value)
                if len(errors) < 12 and re.search(r"\.swift:\d+:\d+: (?:fatal )?error|^error\[E[0-9]+\]|^error: failed to compile", value):
                    errors.append(value)
                if len(evidence) < 22 and re.search(r"error[:\[]|failed to|not found|not installed|no such|missing|Caused by:|exit status|failed command|command .* returned|Cannot |undefined reference|linker command failed|ld.lld:|fatal:|\.swift:\d+:\d+: (?:fatal )?error", value, re.I):
                    evidence.append(value)
    announce("end", stage=name, code=code, seconds=round(monotonic() - start, 2), sha256=sha(log),
             available_gib=shutil.disk_usage(temp).free >> 30, compiler=errors, evidence=evidence[:5], last_lines=list(tail) if code else [])
    require(code == 0, "stage failed " + name)
    return last


def verify_link(client, core):
    lock = client / "rust/window/Cargo.lock"
    # Match the Linux host build, not an isolated gpui test executable.
    arg = ["cargo","metadata","--format-version","1","--offline","--locked","--filter-platform","host-tuple",
           "--manifest-path", str(client / WINDOW)]
    packages = json.loads(sp.check_output(arg, cwd=client / LOOM, timeout=120))["packages"]
    used = set()
    for package in packages:
        name = package["name"]
        if name in CRATES:
            require(package["source"] is None and Path(package["manifest_path"]) == core / "crates" / name / "Cargo.toml",
                    "unexpected source " + name)
            used.add(name)
    require({"gpui","gpui_platform","gpui_renderer_cpu"}.issubset(used), "missing CPU renderer")
    require(any(k["name"] == "gpui_platform_linux" and k["source"] is None and
                Path(k["manifest_path"]) == core / "crates/gpui_platform_linux/Cargo.toml" for k in packages),
            "missing Linux platform")
    announce("linked-paths", crates=sorted(used), cargo_lock=sha(lock))



def initial_manifest(window, core):
    require(blob(window) == HOST[WINDOW] and b"[patch." not in window, "unexpected window manifest")
    patch = '\n[patch."https://github.com/TelegramMessenger/gpui"]\n'
    for name in CRATES:
        patch += name + " = { path = " + json.dumps(str(core / "crates" / name)) + " }\n"
    return window + patch.encode()



def package(client, app, engine, destination, original):
    require(app.resolve() == (client / "packages/TelegramHost/.build/debug/Telegram").resolve(), "wrong app")
    sys.path.insert(0, str(client / "tools/package-app"))
    import package as pkg
    require(blob(Path(pkg.__file__).read_bytes()) == HOST["tools/package-app/package.py"], "unexpected package tool")
    os.environ.update(TELEGRAM_ENGINE=str(engine), CARGO_NET_OFFLINE="true", RUSTUP_AUTO_INSTALL="0")
    pack = runpy.run_path(str(HERE / "debug-bundle/pack.py"))
    require(not os.path.lexists(destination), "new bundle required")
    # Reuse only the collector and its measured binary hashes. Revision checks are in prepare().
    result = pack["collect"](pkg, client / "packages/TelegramHost", destination, original)
    telegram = destination / "Telegram.bin"
    lib = destination / "lib" / LIB
    require(elf(telegram) == result["telegram_sha256"] and sha(lib) == result["gpui_sha256"] == original,
            "unverified product")
    return result["telegram_sha256"]


def needed(so):
    tags = sp.check_output(["readelf", "-dW", so], timeout=10).decode()
    for raw in re.findall(r"\((?:RPATH|RUNPATH)\).*?\[([^\]]*)\]", tags):
        require(all(p == "$ORIGIN" for p in raw.split(":")), "external library path")
    deps = sorted(re.findall(r"\(NEEDED\).*?\[([^\]]+)\]", tags))
    require(deps and all("/" not in item for item in deps), "wrong dependencies")
    return deps


def rebuild(label, client, work, required, locked, deps, initial):
    manifest = client / WINDOW
    lock = manifest.with_name("Cargo.lock")
    kit = client / LOOM
    lib = kit / "target/release" / LIB
    require(sha(lock) == locked, "lockfile changed")
    monitor(label, ["cargo", "rustc", "--frozen", "--release", "--lib", "--jobs", "4",
            "--manifest-path", manifest, "--target-dir", kit / "target", "--message-format=json-render-diagnostics"],
            kit, work, 3900)
    changed = set()
    output = False
    with (work / (label + ".log")).open(errors="replace") as records:
        for line in records:
            if line.startswith("{"):
                row = json.loads(line)
                if row.get("reason") != "compiler-artifact":
                    continue
                if row.get("fresh") is False:
                    changed.add(row["manifest_path"])
                    if row["manifest_path"] == str(manifest) and any(
                            Path(f).name == LIB and Path(f).samefile(lib) for f in row["filenames"]):
                        output = True
    require({str(path) for path in required}.issubset(changed) and output and locked == sha(lock), "build provenance")
    require(needed(lib) == deps and elf(lib) != initial and stat.S_ISREG(lib.lstat().st_mode), "library mismatch")
    return lib



def image_id(work):
    iid = work / "image.id"
    clean = {"HOME": str(work), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
    with (HERE / "cpu/Dockerfile").open("rb") as source, (work / "image.log").open("xb") as log:
        sp.run([*DOCKER, "build", "--platform=linux/amd64", "--build-arg", "UBUNTU=" + IMAGE, "--iidfile", iid, "-"],
               cwd=work, env=clean, stdin=source, stdout=log, stderr=sp.STDOUT, timeout=700, check=True)
    answer = iid.read_text().strip()
    require(re.fullmatch("sha256:[a-f0-9]{64}", answer), "image not identified")
    announce("image", id=answer)
    return answer



def verified(path, expected, elf=False):
    demand(path.is_file() and path.resolve(strict=True) == path and path.stat().st_mode & 4)
    with path.open("rb") as stream:
        if elf:
            demand(stream.read(6) == b"\x7fELF\x02\x01")
            stream.seek(0)
        demand(hashlib.file_digest(stream, "sha256").hexdigest() == expected)


def bind(source, target):
    demand(source.is_absolute() and source.resolve(strict=True) == source)
    demand(re.fullmatch(r"[/a-zA-Z0-9_.+-]+", str(source)))
    return ["--mount", f"type=bind,src={source},dst={target},readonly,bind-recursive=disabled"]


def bundle_mounts(root, telegram_sha, original_sha):
    # Only an unpacked application. Do not expose a checkout or SwiftPM scratch tree.
    demand(root.is_dir() and root.parent != root and (root / "Info.plist").is_file())
    demand((root / "Telegram").is_file() and (root / "lib").is_dir())
    mounts = bind(root, "/app")
    for directory, names, files in root.walk(on_error=raise_io):
        demand(directory.stat().st_mode & 5 == 5)
        for name in names + files:
            entry = directory / name
            mode = entry.lstat().st_mode
            demand(name not in {".git", ".build", ".ssh", ".env", "telegram.folder", "tdata"})
            demand((stat.S_ISREG(mode) or stat.S_ISDIR(mode)) and not mode & 0o6000)
            demand(name != "libloom_gpui.so" or entry == root / "lib/libloom_gpui.so")
    elf = root / "Telegram.bin"
    if elf.is_file():
        # package.py writes a shell launcher named Telegram. The observer verifies the ELF PID.
        mounts += bind(elf, "/app/Telegram")
    else:
        elf = root / "Telegram"
    verified(elf, telegram_sha, elf=True)
    demand(elf.stat().st_mode & 1)
    verified(root / "lib/libloom_gpui.so", original_sha, elf=True)
    return mounts


def raise_io(error):
    raise error



def demand(ok):
    require(ok,"invalid read-only mount")


def build(client, core, work):
    image = prepare(client, core, work)
    require(shutil.disk_usage(client).free >= 26 * (1 << 30), "insufficient space")
    engine = work / "engine"
    monitor("stage", ["python3", "-B", "tools/engine/stage.py", engine, "--jobs", "4"], client, work, 1800)
    require((engine / "Package.swift").is_file() and (engine / "native/Cargo.toml").is_file(), "incomplete engine")
    last = monitor("telegram", ["python3", "-B", "-u", "packages/TelegramHost/build.py",
                   "--engine", engine, "--configuration", "debug", "--jobs", "4"], client, work, 14580)
    app = Path(last)
    require(app.name == "Telegram" and app.is_absolute() and app.resolve().is_relative_to(client / "packages/TelegramHost/.build"),
            "wrong product")
    verify_link(client, core)
    raw = elf(app)
    lib = client / LOOM / "target/release" / LIB
    record = dict(app=str(app), raw=raw, image=image, initial=elf(lib), deps=needed(lib),
                  lock=sha((client / WINDOW).with_name("Cargo.lock")), run=os.environ["GITHUB_SHA"])
    announce("products", raw=raw, initial=record["initial"], lock=record["lock"])
    with (work / "build.json").open("x") as output:
        json.dump(record, output, sort_keys=True)


def original(client, core, work):
    source_checks()
    require(work.is_dir() and work.resolve() == work and (work / "build.json").resolve() == work / "build.json",
            "unexpected work directory")
    record = json.loads((work / "build.json").read_bytes())
    app = Path(record["app"])
    require(record["run"] == os.environ["GITHUB_SHA"] and
            app.resolve() == (client / "packages/TelegramHost/.build/debug/Telegram").resolve() and
            app.resolve().is_relative_to(client / "packages/TelegramHost/.build") and elf(app) == record["raw"],
            "unrecognized executable")
    require(git(core, "rev-parse", "HEAD") == PIN and not git(core, "status", "--porcelain")
            and git(client / "packages/Loom", "rev-parse", "HEAD") == BASE, "wrong source state")
    require(sha((client / WINDOW).with_name("Cargo.lock")) == record["lock"], "cargo lock changed")
    return app, record


def docker_args(image, mounts, label, expected):
    require(re.fullmatch("sha256:[0-9a-f]{64}",image) and re.fullmatch("[0-9a-f]{64}",expected), "hash")
    require(label in ("preflight","wl-preflight","before","after","stock-live","trial-live","wl-stock","wl-trial","pairs"),"label")
    return [*DOCKER, "run","--pull=never","--rm","--init","--log-driver=none",
        "--network=none","--ipc=private","--read-only","--user=65033:65033",
        "--cap-drop=ALL","--security-opt=no-new-privileges","--pids-limit=384",
        "--ulimit=core=0:0","--shm-size=256m","--memory=4g",
        "--tmpfs=/tmp:exec,nosuid,nodev,size=512m,mode=1777","--workdir=/tmp",
        *mounts, "--entrypoint=/usr/bin/env",image,
        "-i","CI=true","PATH=/usr/bin:/bin","LANG=C.UTF-8",
        "/usr/bin/timeout","--kill-after=8","340","/usr/bin/python3","-I","-B",
        "/probe/capture.py","run",label,expected]


def unique(items):
    require(len(dict(items))==len(items), "duplicate key")
    return dict(items)


def validate_sample(proto, response, sha256, label):
    require(len(response)<12*1024**2,"sample output size")
    values=json.loads(response,object_pairs_hook=unique)
    require(set(values)=={"label","image","result"} and values["label"]==label and values["image"]==sha256,
            "sample tag")
    details=values["result"]
    if label=="preflight":
        require(proto["strict"](details,dict(visible=True,minimized=True)), "display not tested")
    elif label=="wl-preflight":
        require(proto["strict"](details,dict(native=True,size=[1200,780])), "Wayland unavailable")
    elif label in proto["LIVE"]:
        proto["live_review"](details,label)
    else:
        proto["validate"](details,label)
        require(all(set(v)=={"samples","summary","frame","verified","size"} and
                    type(v["size"]) is list and len(v["size"])==2 and all(type(i) is int for i in v["size"])
                    for v in details["phases"].values()), "unexpected idle result")
    return values


def session(work, image, mounts, label, expected):
    source_checks()
    fixture=work/"stress.json"
    verified(SCRIPT,CHECKS["cpu/capture.py"])
    verified(fixture,PLAN_SHA)
    views=[*bind(SCRIPT,"/probe/capture.py"),*bind(fixture,"/probe/stress.json"),*mounts]
    output=work/"evidence"/(label+".json")
    require(not os.path.lexists(output),"duplicate sample")
    proto=runpy.run_path(str(SCRIPT))
    announce("starting-window",mode=label,image=expected)
    outcome=sp.run(docker_args(image,views,label,expected),cwd=work,
                   env={"HOME":"/nonexistent","PATH":"/usr/bin:/bin"},
                   stdin=sp.DEVNULL,capture_output=True,timeout=370)
    if outcome.returncode:
        reasons = re.findall(rb"^sample-error [a-z-]+ -?[0-9]+ [a-f0-9]{64} [a-zA-Z ]{1,52}$",outcome.stderr,re.M)
        announce("window-error",mode=label,code=outcome.returncode,detail=[s.decode() for s in reasons[:1]],
                 diagnostic=hashlib.sha256(outcome.stderr).hexdigest())
        raise ValueError("runtime rejected "+label)
    data=validate_sample(proto,outcome.stdout,expected,label)
    info=data["result"]
    with output.open("x") as f:
        json.dump(data,f,sort_keys=True,separators=(",",":"),allow_nan=False)
    require(proto["strict"](data,validate_sample(proto,output.read_bytes(),expected,label)), "saved data")
    if label in ("before","after"):
        announce("idle",label=label,processor={key:value["summary"]["all"] for key,value in info["phases"].items()},
                 size=info["phases"]["chat"]["size"],report=sha(output))
    elif label in ("stock-live","trial-live","wl-stock","wl-trial"):
        announce("active",label=label,processor=info["processor"]["all"],size=info["size"],report=sha(output))
    elif label=="pairs":
        result=info["comparison"]["results"]
        announce("renderer",label=label,size=info["size"],report=sha(output),totals=result["summary"],
                 wins=result["improved_windows"],both_orders=result["both_orders_faster"],pixels=result["pixels_checked"])
    else:
        announce("display",ready=True,report=sha(output))
    return info


def trial_library(client,core,work,record,phase,previous):
    expected="product" if phase=="library" else "instrumented"
    patch=PATCH if phase=="library" else OBSERVER
    check_core(core,"before" if phase=="library" else "product")
    kit=client / LOOM / "target/release" / LIB
    require(sha(kit)==previous,"unexpected binary")
    source_checks()
    git(core,"apply","--check","--whitespace=error-all",str(patch))
    git(core,"apply","--whitespace=error-all",str(patch))
    check_core(core,expected)
    required=[core/"crates"/name/"Cargo.toml" for name in ("gpui","gpui_renderer_cpu","gpui_platform_linux")]
    library=rebuild(phase,client,work,required,record["lock"],record["deps"],previous)
    check_core(core,expected)
    verify_link(client,core)
    destination=work/phase/LIB
    destination.parent.mkdir()
    with library.open("rb") as source, destination.open("xb") as out:
        shutil.copyfileobj(source,out)
    destination.chmod(0o644)
    stamp=sha(destination)
    verified(destination,stamp,elf=True)
    require(stamp==sha(kit) and stamp not in (previous,record["initial"]), "library was not rebuilt")
    announce("library",phase=phase,binary=stamp,patch=sha(patch))
    return destination,stamp


def prepare(client,core,work):
    source_checks()
    modules(client)
    verify_sources(client,core)
    original=(client/WINDOW).read_bytes()
    content=client/"tools/stress-chat"
    plan=history((content/"content.json").read_bytes(),(content/"history.json").read_bytes())
    work.mkdir()
    (work/"evidence").mkdir()
    with (work/"stress.json").open("xb") as f:
        f.write(plan)
    image=image_id(work)
    session(work,image,[],"preflight","0"*64)
    session(work,image,[],"wl-preflight","0"*64)
    updated=initial_manifest(original,core)
    (client/WINDOW).write_bytes(updated)
    require((client/WINDOW).read_bytes()==updated, "cargo override")
    announce("prepared",manifest=sha(client/WINDOW), profile=PLAN_SHA, original_tree=PIN, app=CLIENT, ios=IOS, loom=BASE)
    return image


def compare_readings(results):
    before=results["before"]["phases"]
    after=results["after"]["phases"]
    idle={name:[step[name]["summary"]["all"][3] for step in (before,after)] for name in ("chat","minimized")}
    live=[results[k] for k in ("stock-live","trial-live","pairs")]
    require(len({tuple(r["size"]) for r in live})==1 and before["chat"]["size"]==after["chat"]["size"]==live[0]["size"],
            "window sizes differ")
    require(len({r["hz"] for r in results.values()})==1,"clock rates differ")
    active=[r["processor"]["all"][3] for r in live[:2]]
    native=[results[k] for k in ("wl-stock","wl-trial")]
    require(native[0]["size"]==native[1]["size"] and all(x["match"]=="pid" for x in native), "Wayland geometry or window")
    wayland=[x["processor"]["all"][3] for x in native]
    frames=live[2]["comparison"]["results"]
    stats=frames["summary"]
    a,b=stats["original_policy"],stats["revised_policy"]
    require(a["painted"]>0 and a["ns"]>0,"no measurable work")
    pct=lambda key:round((b[key]/a[key]-1)*100,4)
    return dict(idle_process_percent=idle,active_process_percent=active,wayland_process_percent=wayland,
                frames=stats["frames"],dirty_pixels_delta_percent=pct("dirty"),
                drawn_pixels_delta_percent=pct("painted"),draw_time_delta_percent=pct("ns"),
                two_orders=frames["both_orders_faster"],improved_intervals=frames["improved_windows"],
                note="One 60s process sample per condition. X11 paired draws compare grouping with identical rounding. Wayland samples use native buffers.")


def observe(client,core,work):
    require((work/"build.json").is_file() and (work/"build.json").resolve()==work/"build.json","no setup")
    app,record=original(client,core,work)
    stock=record["initial"]
    require(sha(client/LOOM/"target/release"/LIB)==stock,"baseline changed")
    require(record["image"]==(work/"image.id").read_text().strip(),"image changed")
    bundle=work/"bundle"
    tg=package(client,app,work/"engine",bundle,stock)
    require(elf(bundle/"Telegram.bin")==tg and sha(bundle/"lib"/LIB)==stock,"baseline mismatch")
    arms={"before":(None,stock)}
    with open(work/"order.txt","x") as f:f.write("before,stock-live,wl-stock,trial-live,wl-trial,after,pairs\n")
    results={}
    errors=[]
    for label in ("before","stock-live","wl-stock","trial-live","wl-trial","after","pairs"):
        if label in ("stock-live","wl-stock"):
            arms[label]=arms["before"]
        elif label=="trial-live":
            arms[label]=trial_library(client,core,work,record,"library",stock)
        elif label in ("after","wl-trial"):
            arms[label]=arms["trial-live"]
        elif label=="pairs":
            arms[label]=trial_library(client,core,work,record,"diagnostic",arms["after"][1])
        override,stamp=arms[label]
        mounts=bundle_mounts(bundle,tg,stock)
        if override is not None:
            verified(override,stamp,elf=True)
            mounts+=bind(override,"/app/lib/"+LIB)
        try:
            results[label]=session(work,record["image"],mounts,label,stamp)
        except (ValueError,sp.TimeoutExpired) as issue:
            errors.append(label)
            announce("inconclusive",label=label,reason=type(issue).__name__)
            # Each trial starts a fresh offline process. Missing data still fails the job.
    require(not errors and len(results)==7,"missing samples "+str(errors))
    check_core(core,"instrumented")
    require(elf(bundle/"Telegram.bin")==tg and sha(bundle/"lib"/LIB)==stock,"changed application")
    summary=compare_readings(results)
    doc=dict(app=tg,linked=record["raw"],base=CLIENT,engine=BASE,public_ios=IOS,core=PIN,
             sample=PLAN_SHA,patch=sha(PATCH),observer=sha(OBSERVER),libraries={k:v[1] for k,v in arms.items()},
             commit=record["run"],image=record["image"],summary=summary,inputs=CHECKS,
             outputs={f.name:sha(f) for f in (work/"evidence").glob("*.json")})
    with (work/"evidence/summary.json").open("x") as f:json.dump(doc,f,indent=2,allow_nan=False)
    announce("observations",app=tg,**summary)


def run():
    env = os.environ
    require(sys.platform == "linux" and sys.flags.isolated and sys.flags.utf8_mode and os.getuid() == os.geteuid() > 0,
            "non-root Linux runner required")
    require(env["GITHUB_ACTIONS"] == "true" and env["RUNNER_ENVIRONMENT"] == "github-hosted"
            and env["GITHUB_REPOSITORY"] == "Kapuletti27/gpui" and env["GITHUB_EVENT_NAME"] == "push"
            and env["GITHUB_RUN_ATTEMPT"] == "1" and env["GITHUB_REF"] == "refs/heads/" + BRANCH
            and env["GITHUB_ACTOR"] == env["GITHUB_TRIGGERING_ACTOR"] == "Kapuletti27"
            and env["REPOSITORY_PRIVATE"] == "false", "dedicated run only")
    root = Path(env["GITHUB_WORKSPACE"]).resolve(strict=True)
    require(HERE == root / "driver/.probe/telegram", "unexpected test driver")
    work = Path(env["RUNNER_TEMP"]).resolve(strict=True) / "cpu-3576"
    client, core = root / "client", root / "core"
    require(client.resolve() == client and core.resolve() == core and work.resolve() == work, "wrong path")
    require(len(sys.argv) == 2 and sys.argv[1] in ("build", "observe"), "unknown phase")
    if sys.argv[1] == "build":
        build(client, core, work)
    else:
        observe(client, core, work)


if __name__ == "__main__":
    run()
