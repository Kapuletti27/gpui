"""Compare a released physical key in the same Linux Telegram debug build on two Wayland sessions."""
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
CLIENT = "6884dfa840d54df5a4e3afb10adeebb278990d31"
BASE = "0632493b11fe8f18b3ade96536981f67b4f494f7"
PIN = "b0459f8e71d4158a9f16756f32743f3c06c06c99"
IOS = "ab2c2ee06f717e6dbec69c5429e68085cc60f389"
BRANCH = "verify/wayland-seed-before-shortcuts-6884-29"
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


def network_jail():
    require(os.getuid() > 0 and os.getgid() > 0, "runner account required")
    return ["/usr/bin/sudo", "-n", "/usr/bin/unshare", "--net", "--", "/usr/bin/setpriv",
            "--reuid=" + str(os.getuid()), "--regid=" + str(os.getgid()), "--clear-groups", "--no-new-privs",
            "--", "/usr/bin/env", "-i", "PATH=/usr/bin:/bin", "LANG=C.UTF-8", "/usr/bin/python3", "-I", "-B"]


def isolate_check():
    script = """import os,socket,sys
status = dict(line.split(':',1) for line in open('/proc/self/status') if ':' in line)
ok = (os.readlink('/proc/self/ns/net') != sys.argv[1] and os.getuid() == int(sys.argv[2]) > 0
      and {n for _,n in socket.if_nameindex()} == {'lo'} and int(status['NoNewPrivs']) == 1
      and int(status['CapEff'],16) == 0)
sys.exit(0 if ok else 1)
"""
    sp.run(network_jail() + ["-c", script, os.readlink("/proc/self/ns/net"), str(os.getuid())], check=True, timeout=20)
    announce("isolation", net="loopback only", elevated=False)


RICH_TEXT = "submodules/TelegramCore/Sources/SyncCore/SyncCore_RichText.swift"
RICH_SCHEMA = "submodules/TelegramCore/FlatSerialization/Models/RichText.fbs"
READER = "packages/InstantPageRendering/Sources/InstantPageCore/Article/InstantPageSuspiciousSender.swift"
AUTH_UI = "packages/AuthUI/Sources/AuthUI/SignInRequests.swift"
AUTH_CORE = "submodules/TelegramCore/Sources/Authorization.swift"
SHORTCUTS = "packages/SettingsUI/Sources/SettingsUI/Loom/settings.shortcuts.loom"


def check_sources(reader, model, schema, caller, auth, shortcuts):
    # These sources built together in run 52475830884. Check both interfaces
    # before building even the engine. Do not patch the client or its model.
    require(b".textCustomEmoji" in reader and b".textCustom(" not in reader and
            b"case textCustomEmoji(fileId:" in model and b"table RichText_CustomEmoji" in schema,
            "InstantPage reader and RichText from different clients")
    require(b"AuthorizationCodeRequestError" in caller and b"enum AuthorizationCodeRequestError" in auth and
            b"simRefused" not in caller and b"simRefused" not in auth, "unexpected authorization sources")
    require(b'Row(id: "add_shortcut")' in shortcuts and
            b'SearchRow(text: $query, id: "command_search"' in shortcuts, "different shortcuts UI")
    pins = dict(reader=blob(reader), model=blob(model), schema=blob(schema), auth_ui=blob(caller),
                auth_core=blob(auth), screen=blob(shortcuts))
    require(pins == {
        "reader": "6db5fe192ceb8fb64d8670d2d1e62c4dcaae7b00",
        "model": "68a8d89398fa652205e900fb0b289f6c92e0c2c9",
        "schema": "67227df4abd0b3d107d071d28ce15c4738ecfd6c",
        "auth_ui": "d4f65de82cbb71b7f581039b7f2334916e41e090",
        "auth_core": "91a5afa865e05452250369a24d60e90f51b99274",
        "screen": "561feecbcd5df1ee95ac84ee37d5d1b8a58ffd37",
    }, "inputs differ from the working Telegram revisions")
    return pins


def preflight(client):
    ios = client / "submodules/telegram-ios"
    require(git(client, "rev-parse", "HEAD:submodules/telegram-ios") == "b323687a33714854e1fe4186471813edaa1d0f30",
            "changed client dependency")
    require(git(ios, "rev-parse", "HEAD^") == "3ec0d2221d9118cce803cb671f78641b72295d86", "changed mirror parent")
    pins = check_sources((client / READER).read_bytes(), (ios / RICH_TEXT).read_bytes(),
                         (ios / RICH_SCHEMA).read_bytes(), (client / AUTH_UI).read_bytes(),
                         (ios / AUTH_CORE).read_bytes(), (client / SHORTCUTS).read_bytes())
    announce("compatible", **pins, mirror=IOS)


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


LIB = "libloom_gpui.so"
BACKEND = "crates/gpui_platform_linux/src/linux/wayland/client.rs"
PATCH = HERE / "common-release.diff"
XML_SHA = "7ad7870003ecd592cae47dc19d277a609b7f18fd7b7be012623cf3225a7294f5"
IMAGE = "ubuntu@sha256:2cdbdced2e493da98397988c0b9d4da21e8d4e4294a9bda51ee17d2df95e246a"
DOCKER = ["/usr/bin/docker", "--host", "unix:///var/run/docker.sock"]
CHECKS = {
    "debug-bundle/pack.py": "61c6e344e54d753decff2c4fd6df04d068259d6e5150b95edc92a34545b29a9f",
    "offline-run/Dockerfile": "98b679d42ecb44d0aac0538edf87912ba3116138455e9befafafd19c11fda805",
    "offline-run/run.py": "9a6c6bb607e72a4dbe0fe7490623c672c5891347c14a01ff3190b758574d4e88",
    "sample-export/check.py": "d8f7b0b89c35050ec593bfb47e7330647cc910b9e424ffcc5d9c62948db7b583",
    "sample-input/driver.py": "17e397f94d7162defff125fcc38d1186a5efa285a0a98262114014ba3345fa3e",
    "sample-input/observer.py": "777407b27352a9b049566d84abdbde2792f9ca5da5c05decacf1a549391a20bf",
    "sway-final/.probe/wayland-sway/keyboard.c": "4bd8d969dc2c4c93939598622f8f8fc7ac6ebf19653effdefbf70da2362fbf30"
}
SEED = "packages/TelegramHelpers/Sources/TelegramHelpers/OfflineAccountSeed.swift"
SEED_GATE = br"""            #if os(Linux)
            if ProcessInfo.processInfo.environment["TG_TEST_SEARCH_OFFLINE"] == "1",
               let root = ProcessInfo.processInfo.environment["HOME"],
               fixtures == root + "/fixtures",
               CommandLine.arguments.dropFirst().elementsEqual(["--sample", fixtures, "--day",
                   "--open", "settings.shortcuts", "--size", "900x2400"]) {
                let pid = ProcessInfo.processInfo.processIdentifier
                let path = URL(fileURLWithPath: root).appendingPathComponent("sample-ready")
                try? Data("search-sample-\(pid)".utf8).write(to: path, options: .atomic)
            }
            #endif
"""
HOST = {
    SEED: "9d2d6391cf3821e9a911a345b50735093b45ef7e",
    "tools/engine/stage.py": "91990189857a6546bbd8acaa7e352d41a34f3e6d",
    "packages/TelegramHost/build.py": "15e9f8e751ca77194d83ff36d78ff35921e2eaaf",
    "packages/TelegramHost/package.json": "da8a28578b94d39d47433912d24f5c5bfcb7d6d6",
    "tools/package-app/package.py": "c5d266d8e1f7c5a61b2402342f5fc4fc364742c9",
    "rust/window/Cargo.toml": "2a044c301fd1a9b85f38c1c86a961ad9559f9c66",
    "packages/Loom/Devkit/gpui/Cargo.toml": "097dbc2ff0c5dfed3d3c332dace5072c8dd549e3",
    "packages/Loom/Devkit/gpui/Cargo.lock": "772f5bd9947e2f2528bb25be6ff3341ce91be46c"
}


def source_checks():
    require(sha(PATCH) == "237ffa574f08daeceabc0965423d8a6938694ab1cd22c595a0c66a4b9f5dd64f", "unexpected test patch")
    for name, want in CHECKS.items():
        source = HERE / name
        require(source.is_file() and source.resolve() == source and sha(source) == want, "unverified " + name)
        if source.suffix == ".py":
            compile(source.read_bytes(), name, "exec")


def initial_manifest(window, core):
    require(blob(window) == HOST[WINDOW] and b"[patch." not in window, "unexpected window manifest")
    patch = '\n[patch."https://github.com/TelegramMessenger/gpui"]\n'
    for name in CRATES:
        patch += name + " = { path = " + json.dumps(str(core / "crates" / name)) + " }\n"
    return window + patch.encode()


def mark_seed(source):
    # In an isolated sample only. Both Wayland runs use this same client.
    heading = b'            NSLog("OfflineAccountSeed: switched to the offline account")\n'
    require(blob(source) == HOST[SEED] and source.count(heading) == 1, "unexpected sample callback")
    result = source.replace(heading, SEED_GATE + heading)
    require(blob(result) == "5b1082b478c0431ee0ab89266574fb7d5abaf936", "unexpected confirmation code")
    return result


def prepare(client, core, xml):
    source_checks()
    modules(client)
    preflight(client)
    require(sha(xml) == XML_SHA, "unexpected protocol")
    require(git(client,"rev-parse","HEAD:packages/Loom") == BASE, "wrong engine")
    require(git(core,"rev-parse","HEAD") == PIN and not git(core,"status","--porcelain"), "original gpui required")
    require(blob((core / BACKEND).read_bytes()) == "901cf43fde3fd4c097a603a7202f68f0e5d1fe53", "unexpected backend")
    git(core, "apply", "--check", "--whitespace=error-all", str(PATCH))
    for path, expected in HOST.items():
        f = client / path
        require(f.resolve() == f and blob(f.read_bytes()) == expected, "source mismatch " + path)
    # The seed completion record never goes into the packaged binary's directory.
    # It is made inside the one-use private profile of the offline test.
    seed = client / SEED
    marked_seed = mark_seed(seed.read_bytes())
    seed.write_bytes(marked_seed)
    sp.run(["swiftc", "-frontend", "-parse", "-D", "DEBUG", str(seed)], cwd=client, check=True, timeout=60)
    require(seed.read_bytes() == marked_seed, "seed marker changed")
    target = client / WINDOW
    patched = initial_manifest(target.read_bytes(), core)
    target.write_bytes(patched)
    require(target.read_bytes() == patched, "wrong window manifest")
    announce("sample-inputs", client=CLIENT, engine=BASE, gpui=PIN,
             seed_view=blob(marked_seed), sample_manifest=blob(patched))
    announce("inputs", gpui=PIN, telegram=CLIENT, engine=BASE, tested=sha(PATCH), window=sha(client / WINDOW))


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


def patched_window(client, core, work, record):
    stock = record["initial"]
    require(elf(client / LOOM / "target/release" / LIB) == stock and not git(core, "status", "--porcelain"),
            "baseline changed")
    platform = core / "crates/gpui_platform_linux/Cargo.toml"
    source_checks()
    git(core, "apply", "--whitespace=error-all", str(PATCH))
    try:
        require(blob((core / BACKEND).read_bytes()) == "8841f3d8d7af28073fe923b37920acf681c323dd",
                "wrong client edit")
        note = core / "release_notes/fixed/wayland-stop-repeat-on-key-release.md"
        require(git(core, "diff", "--name-only") == BACKEND and
                blob(note.read_bytes()) == "2509ef333698a1a75e31516803e451d2fa9dce1c", "unexpected changes")
        git(core, "diff", "--check")
        lib = rebuild("library", client, work, [platform], record["lock"], record["deps"], stock)
        target = work / LIB
        with lib.open("rb") as f, target.open("xb") as g:
            shutil.copyfileobj(f, g)
        target.chmod(0o644)
        require(sha(target) == sha(lib), "incomplete library")
        return target
    finally:
        # Undo only this exact patch. The packaged baseline and copied .so are independent.
        git(core, "apply", "--reverse", "--check", str(PATCH))
        git(core, "apply", "--reverse", str(PATCH))
        require(not git(core, "status", "--porcelain") and
                blob((core / BACKEND).read_bytes()) == "901cf43fde3fd4c097a603a7202f68f0e5d1fe53", "restore failed")


def image_id(work):
    iid = work / "image.id"
    clean = {"HOME": str(work), "PATH": "/usr/bin:/bin", "LANG": "C.UTF-8"}
    with (HERE / "offline-run/Dockerfile").open("rb") as source, (work / "image.log").open("xb") as log:
        sp.run([*DOCKER, "build", "--platform=linux/amd64", "--build-arg", "UBUNTU=" + IMAGE, "--iidfile", iid, "-"],
               cwd=work, env=clean, stdin=source, stdout=log, stderr=sp.STDOUT, timeout=700, check=True)
    answer = iid.read_text().strip()
    require(re.fullmatch("sha256:[a-f0-9]{64}", answer), "image not identified")
    announce("image", id=answer)
    return answer


def exercise(work, bundle, lib, xml, image, tg, a):
    source_checks()
    b = sha(lib)
    require(elf(bundle / "Telegram.bin") == tg and sha(bundle / "lib" / LIB) == a and a != b, "bundle changed")
    announce("comparison", telegram=tg, before=a, after=b, patch=sha(PATCH))
    temp = Path(os.environ["RUNNER_TEMP"]).resolve(strict=True)
    env = {k:os.environ[k] for k in ("RUNNER_TEMP", "GITHUB_ACTIONS", "RUNNER_OS", "RUNNER_ENVIRONMENT",
           "GITHUB_REPOSITORY", "GITHUB_ACTOR", "REPOSITORY_PRIVATE")}
    env.update(HOME=str(work), LANG="C.UTF-8", PATH="/usr/bin:/bin")
    def phase(script, *args):
        command = ["/usr/bin/python3", "-I", "-B", "-X", "utf8", HERE / script, *args]
        reply = sp.run(command, cwd=work, env=env, stdin=sp.DEVNULL, capture_output=True, timeout=475)
        if reply.returncode:
            flags = re.findall(rb"^probe-[AB]-(?:exit|verified)=[0-9]{1,3}$", reply.stderr, re.M)
            announce("diagnostic", script=script, code=reply.returncode, markers=[s.decode() for s in flags])
            raise ValueError("inconclusive " + script)
        return reply.stdout
    result = phase("offline-run/run.py", image, bundle, lib, xml, tg, a, b).decode("ascii").splitlines()
    require(len(result) == 3 and result[0] == "image=" + image, "missing sample results")
    for line, mode, value in zip(result[1:], ("A", "B"), (a, b), strict=True):
        prefix = f"{mode} sample=confirmed Telegram={tg} GPUI={value} "
        row = re.fullmatch(re.escape(prefix) + r"held=(\d{1,3}),(\d{1,3}) slashes_before=(\d{1,3}) slashes_after=(\d{1,3}) growth_2x500ms=\((\d{1,3}), (\d{1,3})\) "
                           r"ordinary_2x500ms=\(0, 0\) sample-ready=1 compositor-steps=6", line)
        require(row is not None, "unexpected sample result")
        first, second, before, after, left, right = map(int, row.groups())
        require(first <= before and before + left + right <= after <= 255 - second
              and (mode == "A" or after <= 8), "invalid field counts")
        require(min(first, second) >= 3 and first + second + left + right <= 255
              and (min(left, right) >= 2 if mode == "A" else left == right == 0), "invalid sample growth")
    print("\n".join(result), flush=True)
    output = phase("sample-export/check.py", image, tg, a, b)
    images = json.loads(output)
    require(set(images) == {"A.png", "B.png"}, "wrong image list")
    for mode in ("A", "B"):
        name = mode + ".png"
        require(sha(temp / "tg3576-verified" / name) == images[name], "unverified output")
    for mode in ("A", "B"):
        name = mode + ".png"
        print(f"{mode} sample_field_sha256={images[name]}")
        data = json.loads((temp / "tg3576-evidence" / (mode + ".json")).read_bytes())
        for kind in ("ordinary", "switched"):
            m = data["samples"][kind]
            print(f"{mode} condition={kind} ticks_per_sec={int(data['hz'])} "
                  f"cpu_ticks={int(m['ticks'])} elapsed_ns={int(m['ns'])} "
                  f"growth={int(m['growth'])} cpu_one_core_pct={float(m['cpu_one_core_pct']):.3f}")


def build(client, core, xml, work):
    work.mkdir()
    prepare(client, core, xml)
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
    record = dict(app=str(app), raw=raw, initial=elf(lib), deps=needed(lib),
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


def wayland(client, core, xml, work):
    app, record = original(client, core, work)
    require(sha(xml) == XML_SHA, "unexpected protocol")
    before = record["initial"]
    image = image_id(work)
    bundle = work / "bundle"
    tg = package(client, app, work / "engine", bundle, before)
    replacement = patched_window(client, core, work, record)
    require(elf(app) == record["raw"] and sha(bundle / "lib" / LIB) == before, "baseline overwritten")
    exercise(work, bundle, replacement, xml, image, tg, before)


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
    work = Path(env["RUNNER_TEMP"]).resolve(strict=True) / "held-release"
    client, core, xml = root / "client", root / "core", root / "protocol/protocol/virtual-keyboard-unstable-v1.xml"
    require(client.resolve() == client and core.resolve() == core and xml.resolve() == xml, "wrong path")
    require(len(sys.argv) == 2 and sys.argv[1] in ("build", "wayland"), "unknown phase")
    if sys.argv[1] == "build":
        build(client, core, xml, work)
    else:
        wayland(client, core, xml, work)


if __name__ == "__main__":
    run()
