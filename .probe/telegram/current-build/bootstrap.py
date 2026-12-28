#!/usr/bin/env python3
"""Stock Telegram Linux bootstrap. Use a fresh, unprivileged Ubuntu 24.04 VM."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import time
import tomllib

APP = "7ec90f09d306fea642d80f18592cf936ec2054a5"
TOP = [
    ("packages/Loom", "TelegramMessenger/Loom", "bb8b3753e1004b69ed38ac8c910c392353699e29"),
    ("third-party/widget-sandbox", "TelegramMessenger/widget-sandbox", "db919c1c0c4f1cb292eba3af17740a08448ada25"),
    ("submodules/tlottie", "dkaraush/tlottie", "92df98dc209bc39b1e567ec74a8c86a0af5239de"),
    ("submodules/tinyasr", "dkaraush/tinyasr", "d3834d1ef2eaee087522bed93b2a01e93cf98518"),
    ("submodules/libprisma", "TelegramMessenger/libprisma", "eabb8296cc65a83929d733afe6265f13da5f6b41"),
    ("submodules/tg_owt", "macosswift/tg_owt", "cb21243c395c3dc28642c19fb7e8d8fd6f01acae"),
    ("submodules/tgcalls", "TelegramMessenger/tgcalls", "910cd523eda3a51a5e46c30f05106fe9d107b415"),
]
IOS = "submodules/telegram-ios"
IOS_ORIGINAL = "15e220fd7dcc1fe8b358e0f2857dbd1ad13aa159"
IOS_PUBLIC = "ab2c2ee06f717e6dbec69c5429e68085cc60f389"
NESTED = [
    ("third-party/mtproto-engine", "TelegramMessenger/mtproto-engine", "21baadcd1cf22e088d8310c0d86767efb5abff77"),
    ("third-party/td/td", "tdlib/td", "e894536b2f46caad93f997448d2daff9431b19dd"),
]
GENERATOR = "8947c9971fd4c494aaa6b864a637ed14a07d5a4a"
GPUI = "b0459f8e71d4158a9f16756f32743f3c06c06c99"
URL = "https://github.com/TelegramMessenger/gpui"
KIT = Path("packages/Loom/Devkit/gpui")


TOOLS = """git curl swift plutil rustup cargo rustc cc clang-18 clang++-18 ld.lld-18
llvm-ar-18 make meson nasm ninja perl cmake gperf pkg-config readelf""".split()
LIBS = """alsa fontconfig freetype2 webkit2gtk-4.1 xkbcommon xkbcommon-x11 xcb zlib
libpulse libpipewire-0.3 glib-2.0 gbm libdrm egl gl x11 xcomposite xdamage xext xfixes
xrandr xtst""".split()
REPOS = {
    "Veykril/async-task": "e91a66cfe9fbdbebe189d86a30d7957cececdc71",
    "TelegramMessenger/gpui": GPUI,
    "dkaraush/tlottie": "92df98dc209bc39b1e567ec74a8c86a0af5239de",
    "zed-industries/xim-rs.git": "16f35a2c881b815a2b6cdfd6687988e84f8447d8",
    "zed-industries/font-kit": "94b0f28166665e8fd2f53ff6d268a14955c82269",
}
GITHUB = "https://github.com/"
LEAN = "92a996be487b48e1c2f2985be6b150490475c94d02f5a5e26665a9dab780902a"
FLATC = "9e3b46402076388e61ceeb07344e95a71b2c67fa54b861eaaef905bbe9311b86"


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def isolated_home(root):
    path = os.pathsep.join(p for p in os.get_exec_path() if os.path.isabs(p))
    os.environ.clear()
    for name in ("home", "tmp", "logs"):
        (root / name).mkdir()
    os.environ.update(
        PATH=path, LANG="C.UTF-8", HOME=str(root / "home"), TMPDIR=str(root / "tmp"),
        CARGO_HOME=str(root / "home/.cargo"), RUSTUP_HOME=str(root / "home/.rustup"),
        GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_ALLOW_PROTOCOL="https",
        GIT_CONFIG_COUNT="1", GIT_CONFIG_KEY_0="url.https://github.com/.insteadOf",
        GIT_CONFIG_VALUE_0="git@github.com:",
        GIT_TERMINAL_PROMPT="0", GIT_ASKPASS="/bin/false", CARGO_NET_GIT_FETCH_WITH_CLI="true",
    )


def utc():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


@contextmanager
def stage(root, name):
    def space(event):
        disk = shutil.disk_usage(root)
        with (root / "space.tsv").open("a") as out:
            print(utc(), name, event, disk.total, disk.free, sep="\t", file=out)

    print(name, flush=True)
    start, stamp, status = time.monotonic(), utc(), "failed"
    space("start")
    try:
        with (root / "logs" / f"{name}.log").open("x", encoding="utf-8") as log:
            try:
                yield log
            except (SystemExit, OSError, subprocess.CalledProcessError) as error:
                print(error, file=log)
                raise
        status = "ok"
    finally:
        with (root / "times.tsv").open("a") as out:
            print(stamp, utc(), name, status, f"{time.monotonic() - start:.3f}", sep="\t", file=out)
        space(status)


def run(log, *cmd, cwd=None):
    print(" ".join(map(str, cmd)), file=log, flush=True)
    subprocess.run(cmd, cwd=cwd, stdin=subprocess.DEVNULL, stdout=log,
                   stderr=subprocess.STDOUT, check=True)


def version(log, *cmd):
    result = subprocess.check_output(cmd, stdin=subprocess.DEVNULL, stderr=log, text=True).strip()
    print(" ".join(cmd), result, file=log, flush=True)
    return result


def preflight(log, mode):
    release = platform.freedesktop_os_release()
    require((release["ID"], release["VERSION_ID"]) == ("ubuntu", "24.04"), "need Ubuntu 24.04")
    print("Python", platform.python_version(), "CPUs", os.cpu_count(), file=log)
    tools = {"sources": ("git",), "stage": ("git", "swift")}.get(mode, TOOLS)
    missing = [name for name in tools if not shutil.which(name)]
    require(not missing, "missing tools: " + ", ".join(missing))
    version(log, "git", "--version")
    if mode == "sources":
        return
    swift = re.search(r"Swift version (\d+)\.(\d+)", version(log, "swift", "--version"))
    require(swift and tuple(map(int, swift.groups())) >= (6, 2), "need Swift >= 6.2")
    if mode == "stage":
        return
    for command in ("rustup", "clang-18", "ld.lld-18", "llvm-ar-18"):
        version(log, command, "--version")
    missing = []
    for lib in LIBS:
        spec = lib + (" >= 2.40" if lib == "webkit2gtk-4.1" else "")
        if subprocess.run(["pkg-config", "--exists", spec], stderr=log).returncode:
            missing.append(spec)
        else:
            version(log, "pkg-config", "--modversion", lib)
    require(not missing, "missing development libraries: " + ", ".join(missing))


def git(root, *args):
    return subprocess.check_output(["git", "-C", str(root), *args], text=True).strip()


def checkout(log, root, revision):
    require(git(root, "rev-parse", "HEAD") == revision, f"unexpected revision at {root}")
    git(root, "diff", "--quiet", "--no-ext-diff", "--ignore-submodules=all", "HEAD", "--")
    print(root, revision, file=log, flush=True)


def link(root, path, revision):
    entry = git(root, "ls-tree", "HEAD", "--", path)
    require(entry == f"160000 commit {revision}\t{path}", f"unexpected gitlink at {path}")


def window_lock(path):
    packages = tomllib.loads(path.read_text(encoding="utf-8"))["package"]
    expected = f"git+{URL}?rev={GPUI}#{GPUI}"
    for name in ("gpui", "gpui_platform"):
        refs = {p.get("source") for p in packages if p["name"] == name}
        require(refs == {expected}, f"unexpected {name} source in final lock")


def clone(log, repo, branch, revision, folder):
    url = GITHUB + repo + ".git"
    run(log, "git", "clone", "--no-checkout", "--filter=blob:none", "--single-branch",
        "--branch", branch, url, folder)
    run(log, "git", "checkout", "--detach", revision, cwd=folder)
    require(git(folder, "remote", "get-url", "origin") == url, "unexpected origin")
    checkout(log, folder, revision)


def modules(log, folder, entries):
    for path, repo, revision in entries:
        link(folder, path, revision)
        url = git(folder, "config", "-f", ".gitmodules", "--get", f"submodule.{path}.url")
        require(url.replace("git@github.com:", GITHUB).removesuffix(".git") == GITHUB + repo,
                f"unexpected URL for {path}")
    run(log, "git", "submodule", "update", "--init", "--filter=blob:none", "--",
        *(path for path, _, _ in entries), cwd=folder)
    for path, _, revision in entries:
        checkout(log, folder / path, revision)


def dependencies(path, *, original=False):
    allowed = {f"git+{GITHUB}{repo}?rev={pin}#{pin}" for repo, pin in REPOS.items()}
    found = set()
    for package in tomllib.loads(path.read_text(encoding="utf-8"))["package"]:
        source = package.get("source")
        if source is None:
            continue
        if source == "registry+https://github.com/rust-lang/crates.io-index":
            require(re.fullmatch("[a-f0-9]{64}", package.get("checksum", "")), "missing crate SHA")
        else:
            require(source in allowed, f"unexpected dependency source in {path} for {package['name']}")
            found.add(source)
    if original:
        require(found == allowed, "unexpected Loom dependency set")


def verify_templates(app):
    folder = "packages/ChatExportUI/Sources/ChatExport/Templates"
    tree = "c6c2c92841e82979b9cc54724b806c32c0941e9d"
    require(git(app, "rev-parse", "--verify", f"{APP}:{folder}") == tree, "wrong export template tree")
    entries = git(app, "ls-tree", tree).splitlines()
    require(len(entries) == 27, "missing export templates")
    for line in entries:
        entry = re.fullmatch(r"100644 blob ([0-9a-f]{40})\t([A-Za-z]+\.(?:html|css|js))", line)
        require(entry, "unexpected export template")
        path = (app / folder / entry[2]).absolute()
        require(path.resolve(strict=True) == path and path.is_file(), "missing export template")
        data = path.read_bytes()
        require(hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest() == entry[1], "dirty export template")


def stock_sources(log):
    app = Path("app")
    clone(log, "TelegramMessenger/telegram-macos", "loom", APP, app)
    verify_templates(app)
    modules(log, app, TOP)
    ios = app / IOS
    link(app, IOS, IOS_ORIGINAL)
    clone(log, "TelegramMessenger/Telegram-iOS", "loom-macos-pin", IOS_PUBLIC, ios)
    modules(log, ios, NESTED)
    require(git(ios, "rev-parse", "--verify", "52a7bbfe55^") == GENERATOR, "SwiftTL history")
    # The generator reads these historical blobs via git archive, including in partial clones.
    subprocess.run(["git", "archive", "--format=tar", GENERATOR, "build-system/SwiftTL",
                    "submodules/TelegramApi/Sources/DeserializeFunctionResponse.swift"],
                   cwd=ios, stdout=subprocess.DEVNULL, stderr=log, check=True)
    schemas = ios / "submodules/TelegramCore/FlatSerialization/Models"
    require(len(list(schemas.glob("*.fbs"))) == 34, "incomplete FlatBuffers schema set")
    for path in ("submodules/TelegramApi/swift_scheme.tl", "submodules/TelegramCore/SyncCore/BUILD",
                 "third-party/lean-runtime/lean/runtime/io.cpp", "third-party/mtproto-engine/Cargo.toml",
                 "third-party/td/td/CMakeLists.txt"):
        require((ios / path).is_file(), f"missing Telegram-iOS input {path}")
    manifest = tomllib.loads((app / KIT / "Cargo.toml").read_text(encoding="utf-8"))
    refs = (
        manifest["dependencies"]["gpui"],
        manifest["dependencies"]["gpui_platform"],
        manifest["dev-dependencies"]["gpui_renderer_cpu"],
        manifest["target"]['cfg(target_os = "macos")']["dependencies"]["gpui_renderer_metal"],
    )
    for dep in refs:
        require(dep["git"] == URL and dep["rev"] == GPUI, "GPUI source changed")
    require("wayland" in manifest["dependencies"]["gpui_platform"]["features"], "Wayland missing")
    for folder, version in [(app / KIT, "1.100.0"), (ios / "third-party/mtproto-engine", "1.96.1")]:
        toolchain = tomllib.loads((folder / "rust-toolchain.toml").read_text(encoding="utf-8"))
        require(toolchain["toolchain"]["channel"] == version, f"unexpected Rust version at {folder}")
    dependencies(app / KIT / "Cargo.lock", original=True)
    dependencies(app / "rust/Cargo.lock")
    dependencies(app / "tools/engine/native/Cargo.lock")
    app_deps = tomllib.loads((app / "rust/app/Cargo.toml").read_text(encoding="utf-8"))["dependencies"]
    for name in ("h264-units", "headless-pictures", "message-preview"):
        crate = app / "rust" / name / "Cargo.toml"
        info = tomllib.loads(crate.read_text(encoding="utf-8"))["package"]
        require(info["name"] == "telegram-" + name and info["version"] == "0.1.0", f"wrong {crate}")
        if name != "h264-units":
            require(app_deps[info["name"]]["path"] == "../" + name, f"wrong reference to {crate}")
    source = (app / "tools/engine/generated.py").read_text(encoding="utf-8")
    for marker in ('LEAN = "4.36.0"', 'FLATC = "24.12.23"', LEAN, FLATC,
                   GITHUB + "leanprover/lean4/releases/download/",
                   GITHUB + "google/flatbuffers/releases/download/"):
        require(marker in source, "unexpected generator source or pin")


def local_rust(log):
    # Only the new workspace's RUSTUP_HOME and CARGO_HOME are used.
    for release in ("1.96.1", "1.100.0"):
        run(log, "rustup", "toolchain", "install", release, "--profile", "minimal", "--no-self-update")
        for tool in ("cargo", "rustc"):
            ident = version(log, tool, "+" + release, "--version")
            require(ident.startswith(f"{tool} {release} "), "need rustup proxies on PATH")
    run(log, "rustup", "default", "1.100.0")
    run(log, "cargo", "--version", cwd="app/packages/Loom/Devkit/gpui")


def staged_engine(log, jobs):
    engine = Path("telegram-engine")
    run(log, sys.executable, "-B", "tools/engine/stage.py", "--jobs", str(jobs),
        engine.resolve(), cwd="app")
    require(not (engine / "cache/unfinished").exists(), "staging interrupted")
    services = Path("app/packages/PlatformServices").resolve()
    manifest = (engine / "Package.swift").read_text(encoding="utf-8")
    require(f'let servicesPackage = "{services}"' in manifest, "engine bound to wrong checkout")
    for entry in ("native/Cargo.toml", "engine/crates/mtproto-ffi/Cargo.toml",
                  "Sources/TelegramApi/DeserializeFunctionResponse.swift",
                  "Sources/TelegramCore/State/Core/SwiftPMGenerated/SyncCoreBindings.swift",
                  "Sources/Postbox/SwiftPMGenerated/SyncIndexBindings.swift"):
        require((engine / entry).stat().st_size, f"empty staged file {entry}")
    for pattern in ("cache/api/*.swift", "Sources/FlatSerialization/*.swift", "Sources/LeanSyncCoreC/src/*.c"):
        require(any(path.stat().st_size for path in engine.glob(pattern)), f"empty staged group {pattern}")
    dependencies(engine / "native/Cargo.lock")
    print("staging OK", sha(engine / "Package.swift"), sha(engine / "native/Cargo.lock"), file=log)


def finished(log):
    lock = Path("app/rust/window/Cargo.lock")
    dependencies(lock)
    window_lock(lock)
    kit = Path("app") / KIT
    subprocess.run(["cargo", "metadata", "--locked", "--format-version", "1",
                    "--filter-platform", "host-tuple", "--manifest-path", str(lock.with_suffix(".toml").resolve())],
                   cwd=kit, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=log, check=True)
    app = Path("app/packages/TelegramHost/.build/debug/Telegram")
    library = kit / "target/release/libloom_gpui.so"
    require(app.is_file() and os.access(app, os.X_OK), "missing Telegram binary")
    for binary in (app, library):
        require(binary.is_file() and binary.stat().st_size, f"missing {binary}")
        run(log, "readelf", "-d", binary)
    native = Path("telegram-engine/native/Cargo.lock")
    dependencies(native)
    with Path("SHA256SUMS").open("x") as out:
        for path in (app, library, kit / "Cargo.lock", lock, native):
            print(sha(path), " ", path, sep="", file=out)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new directory under an existing, trusted parent")
    parser.add_argument("--mode", choices=("preflight", "sources", "stage", "build"), default="preflight",
                        help="stage runs the upstream generator. build also installs Rust locally and builds the client")
    parser.add_argument("--jobs", type=int, default=2)
    args = parser.parse_args()
    require(sys.platform == "linux" and platform.machine() == "x86_64", "need Linux x86_64")
    require(os.geteuid() != 0, "run unprivileged")
    require(args.jobs >= 1, "jobs must be positive")
    root = args.output.absolute()
    require(not root.is_symlink() and not root.exists(), "choose a new output directory")
    root = root.resolve()
    require(not any(c.isspace() for c in str(root)), "no whitespace in output path")
    os.umask(0o077)
    root.mkdir()
    os.chdir(root)
    isolated_home(root)
    Path("times.tsv").write_text("start_utc\tend_utc\tstage\tstatus\tseconds\n")
    Path("space.tsv").write_text("utc\tstage\tevent\ttotal_bytes\tfree_bytes\n")
    with stage(root, "preflight") as log:
        preflight(log, args.mode)
    if args.mode == "preflight":
        return
    with stage(root, "sources") as log:
        stock_sources(log)
    if args.mode == "sources":
        return
    with stage(root, "engine") as log:
        staged_engine(log, args.jobs)
    if args.mode == "stage":
        return
    with stage(root, "rust") as log:
        local_rust(log)
    with stage(root, "client") as log:
        run(log, sys.executable, "-B", "packages/TelegramHost/build.py", "--engine",
            "../telegram-engine", "--configuration", "debug", "--jobs", str(args.jobs), cwd="app")
    with stage(root, "verify") as log:
        finished(log)


if __name__ == "__main__":
    main()
