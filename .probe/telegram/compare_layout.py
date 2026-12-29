"""Compare a held key across a layout switch in the same offline Linux Telegram binary."""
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
CLIENT = "d967cb3006b0dec0180770b0358b1970e74dbaba"
BASE = "634dcf17663bde9374bef203a6ad44b768241d48"
PIN = "b0459f8e71d4158a9f16756f32743f3c06c06c99"
IOS = "21b24371dfa974b65acda91691c2acdcbd637d48"
BRANCH = "verify/wayland-held-release-d967cb30-29"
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
    "offline-run/run.py": "3efcb8bb076ab490d3d6be8231afd291b5867691742efb7b4ef8f539ac822cbb",
    "sample-export/check.py": "d8f7b0b89c35050ec593bfb47e7330647cc910b9e424ffcc5d9c62948db7b583",
    "sample-input/driver.py": "3e4852b52be11ad56ca2ffd5ccd4dfcb01d92a007d48621dfbc5a229154ec361",
    "sample-input/observer.py": "81498093c73b3fab64412f159577e84c0915f361c750e49ec9f332070f78255c",
    "sway-final/.probe/wayland-sway/keyboard.c": "5a7c7f5adbe17f6cdcc04f42a115130cb2e60b2a9cffd61566f8f9f114a448ef"
}
HOST = {
    "tools/engine/stage.py": "249d94786d3de609946a64ddc920c0334fcc837b",
    "packages/TelegramHost/build.py": "444f625b61c207ead62c2fa20bb80dc59d59ab91",
    "packages/TelegramHost/package.json": "da8a28578b94d39d47433912d24f5c5bfcb7d6d6",
    "tools/package-app/package.py": "7bc4fdc448cae0cd67b35fb1b8e94614dbe016ca",
    "rust/window/Cargo.toml": "2a044c301fd1a9b85f38c1c86a961ad9559f9c66",
    "packages/Loom/Devkit/gpui/Cargo.toml": "097dbc2ff0c5dfed3d3c332dace5072c8dd549e3",
    "packages/Loom/Devkit/gpui/Cargo.lock": "49af01ee8502d8f6650d0a74ef8a92212437cd79"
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


def prepare(client, core, xml):
    source_checks()
    modules(client)
    require(sha(xml) == XML_SHA, "unexpected protocol")
    require(git(client,"rev-parse","HEAD:packages/Loom") == BASE, "wrong engine")
    require(git(core,"rev-parse","HEAD") == PIN and not git(core,"status","--porcelain"), "original gpui required")
    require(blob((core / BACKEND).read_bytes()) == "901cf43fde3fd4c097a603a7202f68f0e5d1fe53", "unexpected backend")
    git(core, "apply", "--check", "--whitespace=error-all", str(PATCH))
    for path, expected in HOST.items():
        f = client / path
        require(f.resolve() == f and blob(f.read_bytes()) == expected, "source mismatch " + path)
    target = client / WINDOW
    target.write_bytes(initial_manifest(target.read_bytes(), core))
    announce("inputs", gpui=PIN, telegram=CLIENT, engine=BASE, tested=sha(PATCH), window=sha(target))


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


def patched_window(client, core, work, stock):
    manifest = client / WINDOW
    lock = manifest.with_name("Cargo.lock")
    locked = sha(lock)
    platform = core / "crates/gpui_platform_linux/Cargo.toml"
    kit = client / LOOM
    lib = kit / "target/release" / LIB
    require(elf(lib) == stock and not git(core, "diff", "--name-only"), "baseline changed")
    deps = needed(lib)
    source_checks()
    git(core, "apply", "--whitespace=error-all", str(PATCH))
    require(blob((core / BACKEND).read_bytes()) == "8841f3d8d7af28073fe923b37920acf681c323dd",
            "wrong client edit")
    note = core / "release_notes/fixed/wayland-stop-repeat-on-key-release.md"
    require(git(core, "diff", "--name-only") == BACKEND and
            blob(note.read_bytes()) == "2509ef333698a1a75e31516803e451d2fa9dce1c", "unexpected changes")
    git(core, "diff", "--check")
    monitor("library", ["cargo", "rustc", "--frozen", "--release", "--lib", "--jobs", "4",
            "--manifest-path", manifest, "--target-dir", kit / "target", "--message-format=json-render-diagnostics"],
            kit, work, 3900)
    changed = set()
    output = False
    with (work / "library.log").open(errors="replace") as records:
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
    require(str(platform) in changed and output and locked == sha(lock), "build provenance")
    require(needed(lib) == deps and elf(lib) != stock and stat.S_ISREG(lib.lstat().st_mode), "library mismatch")
    target = work / LIB
    with lib.open("rb") as f, target.open("xb") as g:
        shutil.copyfileobj(f, g)
    target.chmod(0o644)
    require(sha(target) == sha(lib), "incomplete library")
    return target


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
            flags = re.findall(rb"^probe-[AB]-(?:exit|seed-seen|auxiliary)=[0-9]{1,3}$", reply.stderr, re.M)
            announce("diagnostic", script=script, code=reply.returncode, markers=[s.decode() for s in flags])
            raise ValueError("inconclusive " + script)
        return reply.stdout
    result = phase("offline-run/run.py", image, bundle, lib, xml, tg, a, b).decode("ascii").splitlines()
    require(len(result) == 3 and result[0] == "image=" + image, "missing sample results")
    for line, mode, value in zip(result[1:], ("A", "B"), (a, b), strict=True):
        prefix = f"{mode} sample=confirmed Telegram={tg} GPUI={value} "
        row = re.fullmatch(re.escape(prefix) + r"held=(\d{1,3}),(\d{1,3}) slashes_before=(\d{1,3}) slashes_after=(\d{1,3}) growth_2x500ms=\((\d{1,3}), (\d{1,3})\) "
                           r"ordinary_2x500ms=\(0, 0\) auxiliary=[01]", line)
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
    work.mkdir()
    client, core, xml = root / "client", root / "core", root / "protocol/protocol/virtual-keyboard-unstable-v1.xml"
    require(client.resolve() == client and core.resolve() == core and xml.resolve() == xml, "wrong path")
    prepare(client, core, xml)
    require(shutil.disk_usage(root).free >= 26 * (1 << 30), "insufficient space")
    image = image_id(work)
    engine = work / "engine"
    monitor("stage", ["python3", "-B", "tools/engine/stage.py", engine, "--jobs", "4"], client, work, 1800)
    require((engine / "Package.swift").is_file() and (engine / "native/Cargo.toml").is_file(), "incomplete engine")
    last = monitor("telegram", ["python3", "-B", "-u", "packages/TelegramHost/build.py",
                   "--engine", engine, "--configuration", "debug", "--jobs", "4"], client, work, 13200)
    app = Path(last)
    require(app.name == "Telegram" and app.is_absolute() and app.resolve().is_relative_to(client / "packages/TelegramHost/.build"),
            "wrong product")
    verify_link(client, core)
    raw = elf(app)
    before = elf(client / LOOM / "target/release" / LIB)
    announce("products", raw=raw, initial=before)
    bundle = work / "bundle"
    tg = package(client, app, engine, bundle, before)
    replacement = patched_window(client, core, work, before)
    require(elf(app) == raw and sha(bundle / "lib" / LIB) == before, "baseline overwritten")
    exercise(work, bundle, replacement, xml, image, tg, before)


if __name__ == "__main__":
    run()
