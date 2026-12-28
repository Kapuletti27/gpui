#!/usr/bin/env python3
"""Build only the patched Linux window library, using a completed bootstrap as read-only input."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import socket
import subprocess as sp
import sys
import tomllib

APP = "ce3567f41bcdbef7cf46e8faa705e293f0afe7ec"
LOOM = "af3bd481c37cbe598feece9143d63f98a56c7a41"
PIN = "b30565e7db95ca31d2d253271d4e4f2016c04a1b"
URL = "https://github.com/TelegramMessenger/gpui"
BEFORE = "d75e29a54a6b36c490fa7fe52be3e338b6bc7221"
AFTER = "2eeccaf3aa2eb431b455309c5e2a08644124717b"
FIXED_SHA = "518631e7eecb21b147fc44094df54c590d76841b58ee73f6a7fea95c0b8ca129"
PATCH = Path(__file__).resolve().parents[1] / "app-pin/wayland-repeat-b30565e7.patch"
PATCH_SHA = "61cb57ae8d7334f07eb9e9a1cfa2beb2a4dafccdfae5decb6b68d4c3d46711ba"
CLIENT = "crates/gpui_platform_linux/src/linux/wayland/client.rs"
KIT = Path("app/packages/Loom/Devkit/gpui")
LOCK = Path("app/rust/window/Cargo.lock")
TEMPLATES = "packages/ChatExportUI/Sources/ChatExport/Templates"
TELEGRAM = Path("app/packages/TelegramHost/.build/debug/Telegram")
LIB = KIT / "target/release/libloom_gpui.so"
INPUTS = {TELEGRAM, LIB, KIT / "Cargo.lock", LOCK, Path("telegram-engine/native/Cargo.lock")}
BACKEND = "gpui_platform_linux"
TOOLCHAIN = "1.100.0-x86_64-unknown-linux-gnu"


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def regular(file):
    return file.resolve(strict=True) == file and file.is_file()


def sha(file):
    require(regular(file), "linked or irregular input file")
    with file.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def blob(data):
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def inputs(root):
    sums = root / "SHA256SUMS"
    require(regular(sums), "invalid bootstrap manifest")
    found = {}
    for line in sums.read_text().splitlines():
        digest, name = line.split(maxsplit=1)
        path = Path(name)
        require(path in INPUTS and path not in found and name == path.as_posix(), "unexpected input")
        file = root / path
        if path == TELEGRAM:
            # Swift Build links .build/debug to out/Products/Debug-linux-x86_64.
            build_dir = file.parent.parent
            debug = file.parent.resolve(strict=True)
            allowed = (file.parent, build_dir / "x86_64-unknown-linux-gnu/debug",
                       build_dir / "out/Products/Debug-linux-x86_64")
            require(build_dir.resolve(strict=True) == build_dir and debug in allowed,
                    "unexpected SwiftPM location")
            file = debug / file.name
        require(sha(file) == digest, f"modified input {name}")
        found[path] = digest
    require(found.keys() == INPUTS, "incomplete bootstrap")
    return found


def output(*cmd, cwd=None):
    return sp.check_output(cmd, cwd=cwd, stdin=sp.DEVNULL)


def git(folder, *cmd):
    return output("git", "-C", folder, *cmd).decode().strip()


def stage_sources(root, work, part, revision, *paths):
    """Copy bytes from tracked regular files only. Never copy SwiftPM/target or Git internals."""
    src = root / part
    require(src.resolve(strict=True) == src and src.is_dir(), "invalid source root")
    require(git(src, "rev-parse", "HEAD") == revision, f"wrong revision of {part}")
    tree = output("git", "-C", src, "ls-tree", "-rz", revision, "--", *paths)
    for item in tree.rstrip(b"\0").split(b"\0"):
        entry, name = item.decode().split("\t", 1)
        mode, kind, oid = entry.split()
        file = src / name
        require(kind == "blob" and mode in ("100644", "100755") and file.resolve() == file
                and file.is_relative_to(src), "unexpected source entry")
        data = file.read_bytes()
        require(blob(data) == oid, f"dirty source {name}")
        dest = work / part / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("xb") as stream:
            stream.write(data)
        if name.startswith(TEMPLATES + "/"):
            require(mode == "100644" and regular(dest) and blob(dest.read_bytes()) == oid,
                    "dirty staged export template")
        if mode == "100755":
            dest.chmod(0o700)


CACHES = ("registry/index", "registry/cache", "git/db")


def storage(root, work):
    """Reference footprint for planning only. The guard monitors actual free space."""
    home = root / "home/.cargo"

    def size(path):
        require(path.resolve() == path, "linked input directory")
        return int(output("du", "-sB1", "--", path).split()[0]) if path.is_dir() else 0

    space = dict(free=shutil.disk_usage(work).free, release_a=size((root / LIB).parent),
                 caches=sum(size(home / name) for name in CACHES),
                 extracted_a=sum(size(home / name) for name in ("registry/src", "git/checkouts")))
    print("bytes", json.dumps(space, sort_keys=True), flush=True)
    return space


def copy_cache(src, dst):
    require(src.resolve(strict=True) == src and src.is_dir() and not os.path.lexists(dst),
            "invalid dependency directory")
    dst.parent.mkdir(parents=True, exist_ok=True)
    require(dst.resolve() == dst, "linked cache destination")
    output("cp", "-a", "--reflink=auto", "--", src, dst)
    for base, dirs, files in os.walk(dst):
        for name in dirs + files:
            p = Path(base) / name
            require(not p.is_symlink() and (p.is_dir() or p.is_file()), "unsafe cache entry")
            require(not p.as_posix().endswith("/objects/info/alternates"), "shared Git object store")


def local_commit(db, patch):
    require(sha(patch) == PATCH_SHA, "wrong production patch")
    def run(*args):
        return git(db, *args)

    require(run("rev-parse", PIN + ":" + CLIENT) == BEFORE, "wrong GPUI source")
    run("read-tree", PIN)
    run("apply", "--cached", "--check", "--whitespace=error-all", patch)
    run("apply", "--cached", "--whitespace=error-all", patch)
    tree = run("write-tree")
    rev = run("commit-tree", tree, "-p", PIN, "-m", "Local verification of Wayland BKSL release")
    require(run("rev-list", "--parents", "-n", "1", rev) == f"{rev} {PIN}", "wrong GPUI parent")
    change = run("diff-tree", "--no-commit-id", "--no-abbrev", "--raw", "-r", PIN, rev)
    require(change == f":100644 100644 {BEFORE} {AFTER} M\t{CLIENT}", "unexpected GPUI delta")
    run("update-ref", "refs/heads/local-wayland-verification", rev)
    return rev


def source(rev):
    return f"git+{URL}?rev={rev}#{rev}"


def repin(manifest, lock, rev):
    require(re.fullmatch("[a-f0-9]{40}", rev) and rev != PIN, "invalid private commit")
    old = f'git = "{URL}", rev = "{PIN}"'
    names = {line.split()[0] for line in manifest.splitlines() if old in line}
    require(names == {"gpui", "gpui_platform", "gpui_renderer_metal", "gpui_renderer_cpu"}
            and manifest.count(PIN) == 4, "changed GPUI manifest")
    packages = tomllib.loads(lock)["package"]
    selected = {p["name"] for p in packages if p.get("source") == source(PIN)}
    require({"gpui", "gpui_platform", BACKEND} <= selected, "missing locked GPUI")
    for pkg in packages:
        if pkg["name"].startswith("gpui") or URL in pkg.get("source", ""):
            require(pkg.get("source") == source(PIN), "mixed GPUI lock")
    new_lock = lock.replace(source(PIN), source(rev))
    require(PIN not in new_lock and new_lock.replace(rev, PIN) == lock, "unexpected lock edit")
    return manifest.replace(PIN, rev), new_lock


def graph(meta, rev):
    packages = {p["id"]: p for p in meta["packages"]}
    nodes = {n["id"]: n for n in meta["resolve"]["nodes"]}
    root = meta["resolve"]["root"]
    todo, reached = [root], set()
    while todo:
        node = todo.pop()
        if node not in reached:
            reached.add(node)
            todo.extend(d["pkg"] for d in nodes[node]["deps"])
    path = ("telegram-window", "loom-gpui", "gpui_platform", BACKEND)
    chain = []
    for name in path:
        matches = [key for key in reached if packages[key]["name"] == name]
        require(len(matches) == 1, f"missing or ambiguous {name}")
        if chain:
            require(any(d["pkg"] == matches[0] for d in nodes[chain[-1]]["deps"]), "wrong Linux chain")
        chain.append(matches[0])
    require(root == chain[0] and "capture" in nodes[chain[1]]["features"]
            and "wayland" in nodes[chain[-1]]["features"], "not a Wayland client")

    def token(key):
        p = packages[key]
        src = p.get("source") or ""
        if p["name"].startswith("gpui") or URL in src:
            require(src == source(rev), "wrong GPUI revision")
            src = "GPUI"
        return p["name"], p["version"], src

    rows = sorted((token(k), sorted(nodes[k]["features"]),
                   sorted((d["name"], token(d["pkg"])) for d in nodes[k]["deps"])) for k in reached)
    fingerprint = hashlib.sha256(json.dumps(rows).encode()).hexdigest()
    return fingerprint, packages[chain[-1]], packages[root]


def inspect(work, rev, expected_blob):
    kit = work / KIT
    data = output("cargo", "metadata", "--format-version", "1", "--frozen", "--filter-platform",
                  "host-tuple", "--manifest-path", work / LOCK.with_suffix(".toml"), cwd=kit)
    fingerprint, linux, app = graph(json.loads(data), rev)
    crate = Path(linux["manifest_path"]).parent
    checkout = crate.parents[1]
    client = checkout / CLIENT
    require(checkout.resolve() == checkout and checkout.is_relative_to(work / "cargo/git/checkouts")
            and crate == checkout / "crates" / BACKEND and git(checkout, "rev-parse", "HEAD") == rev
            and regular(client) and blob(client.read_bytes()) == expected_blob, "wrong checked-out handler")
    require(Path(app["manifest_path"]) == work / LOCK.with_suffix(".toml"), "wrong app manifest")
    return dict(graph_sha256=fingerprint, gpui_commit=rev, handler_blob=expected_blob,
                handler_sha256=sha(client), lock_sha256=sha(work / LOCK),
                manifest_sha256=sha(kit / "Cargo.toml")), linux["id"], app["id"], client


def unit_records(release):
    """Cargo < 1.100 uses deps. Since 1.100 each unit has its own build/<crate>/<hash>/out."""
    def directory(path):
        require(not path.is_symlink(), "linked artifact directory")
        return path.is_dir()

    require(release.resolve(strict=True) == release and release.is_dir(), "invalid release directory")
    legacy = release / "deps"
    if directory(legacy):
        yield from legacy.glob(f"{BACKEND}-*.d")
    units = release / "build" / BACKEND
    if directory(units.parent) and directory(units):
        for unit in units.iterdir():
            if re.fullmatch("[0-9a-f]{16}", unit.name) and directory(unit) and directory(unit / "out"):
                yield from (unit / "out").glob(f"{BACKEND}-*.d")


def depinfo(files, client, release=None):
    wanted = b" " + os.fsencode(client).replace(b" ", b"\\ ") + b" "
    found = False
    for file in files:
        match = re.fullmatch(rf"{BACKEND}-([0-9a-f]{{16}})\.d", file.name)
        require(match and release is not None and file.parent in (
            release / "deps", release / "build" / BACKEND / match[1] / "out"
        ) and regular(file), "invalid Linux backend dependency record")
        lib = file.with_name(f"lib{file.stem}.rlib")
        if not os.path.lexists(lib):
            continue  # cargo check and test can emit dep-info without an rlib.
        require(regular(lib) and lib.stat().st_size > 0, "invalid backend artifact")
        for line in file.read_bytes().splitlines():
            target, sep, deps = line.partition(b": ")
            if sep and Path(os.fsdecode(target.replace(b"\\ ", b" "))) == lib:
                found |= wanted in b" " + deps + b" "
    require(found, "missing Rust dependency record for the Wayland handler")


def compile_window(work, jobs, linux_id, app_id, client):
    kit = work / KIT
    data = output("cargo", "rustc", "--frozen", "--release", "--lib", "--jobs", str(jobs),
                  "--manifest-path", work / LOCK.with_suffix(".toml"), "--target-dir", kit / "target",
                  "--message-format=json-render-diagnostics", cwd=kit)
    events = [json.loads(line) for line in data.splitlines()]

    def artifact(package):
        matches = [e for e in events if e["reason"] == "compiler-artifact"
                   and e["package_id"] == package and not e["fresh"]
                   and "custom-build" not in e["target"]["kind"]]
        require(len(matches) == 1, "expected a fresh Cargo artifact")
        return matches[0]

    backend = artifact(linux_id)
    require("wayland" in backend["features"], "Wayland was not compiled")
    depfiles = [Path(f).with_name(Path(f).stem.removeprefix("lib") + ".d")
                for f in backend["filenames"] if f.endswith(".rlib")]
    release = (work / LIB).parent
    depinfo(depfiles, client, release)
    window = artifact(app_id)
    require("cdylib" in window["target"]["crate_types"] and regular(work / LIB)
            and any(p.is_relative_to(release) and regular(p) and p.samefile(work / LIB)
                    for p in map(Path, window["filenames"]) if p.name == LIB.name)
            and events[-1].get("reason") == "build-finished" and events[-1].get("success"),
            "missing telegram-window cdylib")


def dynamic(lib):
    with lib.open("rb") as f:
        elf = f.read(20)
    require(elf[:6] == b"\x7fELF\x02\x01" and elf[16:20] == b"\x03\x00\x3e\x00", "wrong ELF")
    tags = output("readelf", "-dW", lib).decode()
    for raw in re.findall(r"\((?:RPATH|RUNPATH)\).*?\[([^\]]*)\]", tags):
        require(all(p == "$ORIGIN" for p in raw.split(":")), "external library path needs relocation")
    needed = sorted(re.findall(r"\(NEEDED\).*?\[([^\]]+)\]", tags))
    require(needed, "no shared dependencies")
    return needed


def build(root, dest, jobs, *, cargo_offline=False):
    require(root.is_absolute() and root.resolve(strict=True) == root and root.is_dir(), "invalid A")
    require(dest.is_absolute() and not dest.exists() and dest.resolve() == dest
            and not dest.is_relative_to(root) and dest.parent.is_dir()
            and re.fullmatch(r"[/a-zA-Z0-9_.+-]+", str(dest)), "output must be new and outside A")
    require(sys.platform == "linux" and platform.machine() == "x86_64" and sys.flags.isolated
            and os.getuid() == os.geteuid() != 0 and jobs > 0, "need unprivileged isolated Linux x86_64")
    if cargo_offline:
        # Cargo remains frozen and offline. Git is still restricted to local files.
        # This mode does not isolate arbitrary build scripts from the runner's network.
        require(os.getenv("GITHUB_ACTIONS") == "true" and os.getenv("RUNNER_OS") == "Linux"
                and os.getenv("RUNNER_ENVIRONMENT") == "github-hosted", "hosted Linux CI only")
    else:
        require(all(n == "lo" for _, n in socket.if_nameindex()), "disable networking before building B")
    original = inputs(root)
    require(sha(PATCH) == PATCH_SHA, "wrong production patch")
    os.umask(0o077)
    dest.mkdir()
    work = dest / "work"
    work.mkdir()
    bin_dir = root / "home/.rustup/toolchains" / TOOLCHAIN / "bin"
    os.environ.clear()
    os.environ.update(PATH=f"{bin_dir}:/usr/bin:/bin", LANG="C.UTF-8", HOME=str(work),
                      TMPDIR=str(work), CARGO_HOME=str(work / "cargo"), CARGO_NET_OFFLINE="true",
                      GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_ALLOW_PROTOCOL="file",
                      GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1", GIT_NO_REPLACE_OBJECTS="1",
                      GIT_TERMINAL_PROMPT="0", GIT_AUTHOR_NAME="Local verification",
                      GIT_AUTHOR_EMAIL="local@example.invalid", GIT_COMMITTER_NAME="Local verification",
                      GIT_COMMITTER_EMAIL="local@example.invalid", GIT_AUTHOR_DATE="2026-12-27T00:00:00Z",
                      GIT_COMMITTER_DATE="2026-12-27T00:00:00Z")
    os.chdir(work)
    versions = {}
    for tool in ("cargo", "rustc"):
        require(shutil.which(tool) == str(bin_dir / tool), "missing bootstrap toolchain")
        versions[tool] = output(tool, "--version").decode().strip()
        require(versions[tool].startswith(f"{tool} 1.100.0 "), f"wrong {tool}")
    stage_sources(root, work, Path("app"), APP, "rust", TEMPLATES)
    require(len(list((work / "app" / TEMPLATES).iterdir())) == 27, "missing staged export templates")
    stage_sources(root, work, Path("app/packages/Loom"), LOOM)
    require(git(root / "app", "ls-tree", APP, "--", "packages/Loom")
            == f"160000 commit {LOOM}\tpackages/Loom", "wrong gitlink")
    for parent in (work / KIT, *(work / KIT).parents):
        require(not any((parent / ".cargo" / name).exists() for name in ("config", "config.toml")),
                "unexpected Cargo override")
    shutil.copyfile(root / LOCK, work / LOCK)
    space = storage(root, work)
    for name in CACHES:
        copy_cache(root / "home/.cargo" / name, work / "cargo" / name)
    a, _, _, original_client = inspect(work, PIN, BEFORE)
    old_client = root / "home/.cargo" / original_client.relative_to(work / "cargo")
    require(regular(old_client) and blob(old_client.read_bytes()) == BEFORE, "A handler was changed")
    release = (root / LIB).parent
    depinfo(unit_records(release), old_client, release)
    a["library_sha256"] = original[LIB]
    needed = dynamic(root / LIB)

    cache_name = original_client.relative_to(work / "cargo/git/checkouts").parts[0]
    db = work / "cargo/git/db" / cache_name
    rev = local_commit(db, PATCH)
    manifest = work / KIT / "Cargo.toml"
    text, lock = repin(manifest.read_text(), (work / LOCK).read_text(), rev)
    manifest.write_text(text)
    (work / LOCK).write_text(lock)
    b, linux_id, app_id, handler = inspect(work, rev, AFTER)
    require(a["graph_sha256"] == b["graph_sha256"] and b["handler_sha256"] == FIXED_SHA,
            "changed dependencies or wrong patch")
    require(not os.path.lexists((work / LIB).parent), "B needs a fresh release target")
    compile_window(work, jobs, linux_id, app_id, handler)
    require(sha(handler) == FIXED_SHA and sha(work / LOCK) == b["lock_sha256"]
            and sha(manifest) == b["manifest_sha256"], "build inputs changed")
    b["library_sha256"] = sha(work / LIB)
    require(b["library_sha256"] != a["library_sha256"] and dynamic(work / LIB) == needed,
            "unchanged binary or different dynamic dependencies")
    require(original == inputs(root), "bootstrap changed during build")
    export = dest / LIB.name
    shutil.copyfile(work / LIB, export)
    export.chmod(0o644)
    require(sha(export) == b["library_sha256"], "bad export")
    report = dict(telegram_commit=APP, loom_commit=LOOM, telegram_unpacked_sha256=original[TELEGRAM],
                  toolchain=versions, patch_sha256=PATCH_SHA, needed=needed, A=a, B=b,
                  local_only=True, runtime_tested=False, cargo_offline=True,
                  loopback_required=not cargo_offline, initial_bytes=space)
    (dest / "pair.json").write_text(json.dumps(report, sort_keys=True, indent=2) + "\n")
    print(f"A={a['library_sha256']} B={b['library_sha256']}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bootstrap", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--jobs", type=int, default=2)
    parser.add_argument("--cargo-offline", action="store_true",
                        help="hosted CI only: require offline Cargo and local Git without a network namespace")
    args = parser.parse_args()
    try:
        build(args.bootstrap, args.output, args.jobs, cargo_offline=args.cargo_offline)
    except (OSError, ValueError, KeyError, sp.CalledProcessError) as error:
        category = type(error).__name__
        if category not in {"ValueError", "KeyError", "CalledProcessError", "OSError", "FileNotFoundError", "PermissionError"}:
            category = "OtherError"
        frame = error.__traceback__
        while frame is not None:
            if frame.tb_frame.f_code.co_filename == __file__:
                print(f"PAIR-FAIL={category}:{frame.tb_lineno}", file=sys.stderr)
            frame = frame.tb_next
        sys.exit("Cannot verify pair")
