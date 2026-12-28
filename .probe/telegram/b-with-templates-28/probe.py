#!/usr/bin/env python3
"""Reproduce the telegram-ci-5 window build only on a disposable GitHub Ubuntu runner."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess as sp
import sys
import time
import tomllib

REF = "refs/heads/verify/wayland-window-ce3567f4-templates-28"
PAIR = "d8ee469be759db523038f5529af25dec4cde70aa801605bcc299c8fe8751b2bf"
BOOT = "0af4eedc616dbfbcdf3af8330be0318a924f4a30f9aeb7ebca357109cf71ba58"
TEMPLATES = "packages/ChatExportUI/Sources/ChatExport/Templates"
TEMPLATE_TREE = "c6c2c92841e82979b9cc54724b806c32c0941e9d"
STEP = "preflight"
START = time.monotonic()
PACKAGES = {}


def check(condition):
    if not condition:
        raise ValueError("guard")


def stage(name):
    global STEP
    STEP = name
    print(f"step={name} elapsed_s={int(time.monotonic() - START)} free_mib={shutil.disk_usage('.').free >> 20}",
          flush=True)


def load(path, expected):
    check(path.resolve(strict=True) == path and path.is_file())
    check(hashlib.sha256(path.read_bytes()).hexdigest() == expected)
    spec = importlib.util.spec_from_file_location(path.stem, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def category(raw):
    text = raw.lower()
    for marker, label in (
        ("no space left", "disk-full"), ("signal: 9", "sigkill"), ("signal 9", "sigkill"),
        ("out of memory", "memory"), ("memory allocation of", "allocation"),
        ("cannot find -l", "missing-link-library"), ("unable to find library", "missing-link-library"),
        ("undefined reference", "undefined-symbol"), ("undefined symbol", "undefined-symbol"),
        ("duplicate symbol", "duplicate-symbol"), ("internal compiler error", "compiler-internal"),
        ("couldn't read", "missing-include"), ("could not read", "missing-input"),
        ("environment variable", "environment"), ("linking with", "linker"),
        ("pkg-config exited", "pkg-config"), ("pkg-config has not been configured", "pkg-config"),
        ("could not run pkg-config", "pkg-config"), ("libclang", "libclang"),
        ("no such file or directory", "missing-path"), ("permission denied", "permission"),
        ("failed to run custom build", "build-script"), ("failed to download", "download"),
        ("failed to fetch", "fetch"), ("network request", "network"), ("timed out", "timeout"),
        ("could not compile", "compile"),
    ):
        if marker in text:
            return label
    return "other"


def location(manifest, spans):
    # Only a relative Rust source name already present under a known package.
    base = Path(manifest).parent
    for span in spans:
        if not span.get("is_primary"):
            continue
        file = Path(span.get("file_name", ""))
        line, column = span.get("line_start"), span.get("column_start")
        if not all(type(n) is int and 0 < n <= 10000000 for n in (line, column)):
            continue
        for item in (base / file, base.parent / file):
            if not item.is_relative_to(base):
                continue
            name = item.relative_to(base).as_posix()
            if (re.fullmatch(r"(?:build|src/[\w/-]{1,144})\.rs", name, re.ASCII)
                    and item.is_file() and item.resolve() == item):
                return f"{name}:{line}:{column}"
        return f"unknown:{line}:{column}"
    return "none"


def diagnose(data, errors, status, packages):
    stderr = errors.decode("utf-8", "replace")
    names = {name for name, _ in packages.values()}
    bad = re.search(r"(?:could not compile |failed to run custom build command for )\x60([A-Za-z0-9_-]+)", stderr)
    which = bad[1] if bad and bad[1] in names else "unknown"
    cause, report, missing = category(stderr), [], None
    for line in data.splitlines():
        if not line.startswith(b"{"):
            continue
        try:
            event = json.loads(line)
        except (UnicodeError, ValueError):
            continue
        if event.get("reason") != "compiler-message":
            continue
        msg = event["message"]
        if msg.get("level") not in {"error", "failure-note"}:
            continue
        package = packages.get(event["package_id"])
        name = package[0] if package else "unknown"
        source = location(package[1], msg.get("spans", [])) if package else "none"
        code = (msg.get("code") or {}).get("code", "")
        code = code if re.fullmatch(r"E[0-9]{4}", code) else "none"
        body = "\n".join(item.get("message", "") for item in [msg, *msg.get("children", [])])
        reason = category(body)
        detail = f"rust-error crate={name} code={code} source={source} cause={reason}"
        if reason == "missing-include" and missing is None:
            # Compiler diagnostics outrank a passing reference to pkg-config in Cargo's progress log.
            cause, which, missing = reason, name, detail
        elif len(report) < 5:
            report.append(detail)
    if missing is not None:
        report.insert(0, missing)
    return [f"status={status} cause={cause} crate={which}", *report[:5]]


def run(*cmd, cwd=None):
    rustc = cmd[:2] == ("cargo", "rustc")
    if rustc:
        check(cmd[-1] == "--message-format=json-render-diagnostics")
        cmd = (*cmd[:-1], "--message-format=json")
    proc = sp.run(cmd, cwd=cwd, stdin=sp.DEVNULL, capture_output=True)
    if proc.returncode:
        for line in diagnose(proc.stdout if rustc else b"", proc.stderr, proc.returncode, PACKAGES):
            print(line, flush=True)
        raise sp.CalledProcessError(proc.returncode, "redacted")
    if cmd[:2] == ("cargo", "metadata") and "--frozen" in cmd:
        PACKAGES.clear()
        for item in json.loads(proc.stdout)["packages"]:
            check(re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", item["name"]))
            PACKAGES[item["id"]] = (item["name"], item["manifest_path"])
    if rustc:
        stage("validate-artifacts")
    return proc.stdout


def fetch(folder, repo, rev, *, window_inputs=False):
    folder.mkdir(parents=True, exist_ok=True)
    check(folder.resolve(strict=True) == folder and not any(folder.iterdir()))
    run("git", "init", "--quiet", "--template=", folder)

    def git(*args):
        return run("git", "-C", folder, *args).strip()

    git("remote", "add", "origin", f"https://github.com/TelegramMessenger/{repo}.git")
    options = []
    if window_inputs:
        git("config", "remote.origin.promisor", "true")
        git("config", "remote.origin.partialclonefilter", "blob:none")
        git("sparse-checkout", "set", "--no-cone", "/rust/", f"/{TEMPLATES}/")
        options = ["--filter=blob:none"]
    git("fetch", "--no-tags", "--no-recurse-submodules", "--depth=1", *options, "origin", rev)
    check(git("rev-parse", "FETCH_HEAD^{commit}") == rev.encode())
    git("checkout", "--detach", "--no-recurse-submodules", rev)
    check(git("rev-parse", "HEAD") == rev.encode())


def toolchain(root, rustup, pair):
    stage("rust-toolchain")
    home = root / "home"
    home.mkdir()
    os.environ.clear()
    os.environ.update(PATH="/usr/bin:/bin", HOME=str(home), LANG="C.UTF-8",
                      RUSTUP_HOME=str(home / ".rustup"), CARGO_HOME=str(home / ".cargo"),
                      GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull,
                      GIT_TERMINAL_PROMPT="0", GIT_ALLOW_PROTOCOL="https")
    run(rustup, "toolchain", "install", "1.100.0", "--profile", "minimal", "--no-self-update")
    bindir = home / ".rustup/toolchains" / pair.TOOLCHAIN / "bin"
    os.environ["PATH"] = f"{bindir}:/usr/bin:/bin"
    for tool in ("cargo", "rustc"):
        check(shutil.which(tool) == str(bindir / tool))
        check(run(tool, "--version").startswith(f"{tool} 1.100.0 ".encode()))


def verify_templates(app, staged, pair):
    # template.rs uses 23 text files and assets.rs includes four additional styles/scripts.
    check(pair.git(app, "rev-parse", "--verify", f"{pair.APP}:{TEMPLATES}") == TEMPLATE_TREE)
    folder = staged / TEMPLATES
    check(folder.resolve(strict=True) == folder and folder.is_dir())
    expected = set()
    for line in pair.git(app, "ls-tree", TEMPLATE_TREE).splitlines():
        record = re.fullmatch(r"100644 blob ([0-9a-f]{40})\t([A-Za-z]+\.(?:html|css|js))", line)
        check(record and record[2] not in expected)
        expected.add(record[2])
        file = folder / record[2]
        check(pair.regular(file) and pair.blob(file.read_bytes()) == record[1])
    check(len(expected) == 27 and expected == {f.name for f in folder.iterdir()})
    print(f"template_tree={TEMPLATE_TREE} verified_files={len(expected)}", flush=True)


def prepare(root, work, pair, boot):
    stage("client-rust")
    sources = root / "sources"
    fetch(sources / "app", "telegram-macos", pair.APP, window_inputs=True)
    check(pair.git(sources / "app", "ls-tree", pair.APP, "--", "packages/Loom") ==
          f"160000 commit {pair.LOOM}\tpackages/Loom")
    stage("stage-templates")
    pair.stage_sources(sources, work, Path("app"), pair.APP, "rust", TEMPLATES)
    verify_templates(sources / "app", work / "app", pair)
    stage("loom")
    loom = Path("app/packages/Loom")
    fetch(sources / loom, "Loom", pair.LOOM)
    pair.stage_sources(sources, work, loom, pair.LOOM)
    kit = work / pair.KIT
    for base in (kit, *kit.parents):
        check(not any((base / ".cargo" / name).exists() for name in ("config", "config.toml")))
    check(tomllib.loads((kit / "rust-toolchain.toml").read_text())["toolchain"]["channel"] == "1.100.0")
    boot.dependencies(work / "app/rust/Cargo.lock")
    boot.dependencies(kit / "Cargo.lock", original=True)
    stage("window-lock")
    # ce3567f4 packages/TelegramHost/build.py:127-134, Linux case. No A compilation.
    lock = work / pair.LOCK
    check(not lock.exists())
    shutil.copyfile(kit / "Cargo.lock", lock)
    run("cargo", "metadata", "--format-version", "1", "--manifest-path", lock.with_suffix(".toml"),
        "--filter-platform", "host-tuple", cwd=kit)
    boot.dependencies(lock)
    boot.window_lock(lock)
    print(f"window_lock_sha256={pair.sha(lock)}", flush=True)


def compile_b(root, work, pair):
    stage("copy-cache")
    os.environ.pop("RUSTUP_HOME")
    os.environ.update(HOME=str(work), TMPDIR=str(work), CARGO_HOME=str(work / "cargo"),
                      CARGO_NET_OFFLINE="true", GIT_ALLOW_PROTOCOL="file", GIT_OPTIONAL_LOCKS="0",
                      GIT_NO_LAZY_FETCH="1", GIT_NO_REPLACE_OBJECTS="1",
                      GIT_AUTHOR_NAME="Local verification", GIT_AUTHOR_EMAIL="local@example.invalid",
                      GIT_COMMITTER_NAME="Local verification", GIT_COMMITTER_EMAIL="local@example.invalid",
                      GIT_AUTHOR_DATE="2026-12-27T00:00:00Z", GIT_COMMITTER_DATE="2026-12-27T00:00:00Z")
    os.chdir(work)
    for name in pair.CACHES:
        pair.copy_cache(root / "home/.cargo" / name, work / "cargo" / name)
    stage("metadata-original")
    a, _, _, client = pair.inspect(work, pair.PIN, pair.BEFORE)
    original = root / "home/.cargo" / client.relative_to(work / "cargo")
    check(pair.regular(original) and pair.blob(original.read_bytes()) == pair.BEFORE)
    stage("local-repin")
    key = client.relative_to(work / "cargo/git/checkouts").parts[0]
    rev = pair.local_commit(work / "cargo/git/db" / key, pair.PATCH)
    manifest, lock = work / pair.KIT / "Cargo.toml", work / pair.LOCK
    text, updated = pair.repin(manifest.read_text(), lock.read_text(), rev)
    manifest.write_text(text)
    lock.write_text(updated)
    stage("metadata-patched")
    b, linux_id, app_id, handler = pair.inspect(work, rev, pair.AFTER)
    check(a["graph_sha256"] == b["graph_sha256"] and b["handler_sha256"] == pair.FIXED_SHA)
    check(not os.path.lexists((work / pair.LIB).parent))
    print(f"graph_sha256={b['graph_sha256']} patched_handler_sha256={b['handler_sha256']}", flush=True)
    stage("compile-window-b")
    pair.compile_window(work, 2, linux_id, app_id, handler)
    check(pair.sha(handler) == pair.FIXED_SHA and pair.sha(lock) == b["lock_sha256"]
          and pair.sha(manifest) == b["manifest_sha256"])
    stage("elf")
    lib = work / pair.LIB
    needed = pair.dynamic(lib)
    print(f"window_b_sha256={pair.sha(lib)} needed={len(needed)} app_launched=false", flush=True)


def main():
    check(sys.platform == "linux" and sys.version_info[:2] == (3, 12) and platform.machine() == "x86_64")
    check(sys.flags.isolated and sys.dont_write_bytecode and len(sys.argv) == 1)
    check(os.getuid() == os.geteuid() != 0 and "VERSION_CODENAME=noble" in Path("/etc/os-release").read_text().splitlines())
    check(os.getenv("GITHUB_ACTIONS") == "true" and os.getenv("RUNNER_ENVIRONMENT") == "github-hosted"
          and os.getenv("RUNNER_OS") == "Linux" and os.getenv("RUNNER_ARCH") == "X64"
          and os.getenv("GITHUB_REPOSITORY") == "Kapuletti27/gpui" and os.getenv("GITHUB_ACTOR") == "Kapuletti27"
          and os.getenv("REPOSITORY_PRIVATE") == "false" and os.getenv("GITHUB_REF") == REF
          and os.getenv("GITHUB_EVENT_NAME") == "push")
    temp = Path(os.environ["RUNNER_TEMP"])
    check(temp.is_absolute() and temp.resolve(strict=True) == temp and temp.is_dir()
          and re.fullmatch(r"[/a-zA-Z0-9_.+-]+", str(temp)))
    root = temp / "tg3576-templates-28"
    rustup = shutil.which("rustup")
    check(rustup and os.path.isabs(rustup))
    os.umask(0o077)
    root.mkdir()
    work = root / "work"
    work.mkdir()
    os.chdir(root)
    scripts = Path(__file__).resolve().parents[1]
    pair = load(scripts / "app-pair/build.py", PAIR)
    boot = load(scripts / "current-build/bootstrap.py", BOOT)
    check(pair.sha(pair.PATCH) == pair.PATCH_SHA and pair.APP == boot.APP
          and pair.LOOM == boot.TOP[0][2] and pair.PIN == boot.GPUI)
    pair.output = run
    toolchain(root, rustup, pair)
    prepare(root, work, pair, boot)
    compile_b(root, work, pair)
    stage("complete")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        kind = type(exc).__name__ if type(exc) in (OSError, FileNotFoundError, PermissionError,
                                                    ValueError, KeyError, sp.CalledProcessError) else "OtherError"
        tb = exc.__traceback__
        frames = []
        while tb:
            if tb.tb_frame.f_code.co_filename.endswith(("/probe.py", "/build.py", "/bootstrap.py")):
                frames.append(f"{Path(tb.tb_frame.f_code.co_filename).stem}.{tb.tb_lineno}")
            tb = tb.tb_next
        print(f"failed={STEP} kind={kind} lines={','.join(frames)}", flush=True)
        sys.exit(1)
