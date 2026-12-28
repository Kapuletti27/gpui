#!/usr/bin/env python3
"""Collect a trusted current-build Debug tree for offline-run without rebuilding."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import plistlib
import re
import stat
import subprocess
import sys
import tempfile

APP = "7ec90f09d306fea642d80f18592cf936ec2054a5"
LOOM = "bb8b3753e1004b69ed38ac8c910c392353699e29"
HOST = "app/packages/TelegramHost"
KIT = "app/packages/Loom/Devkit/gpui"
SO = "libloom_gpui.so"
RAW = f"{KIT}/target/release/{SO}"
INPUTS = {f"{HOST}/.build/debug/Telegram", RAW, f"{KIT}/Cargo.lock",
          "app/rust/window/Cargo.lock", "telegram-engine/native/Cargo.lock"}
FORBIDDEN = {".git", ".build", ".ssh", ".env", "telegram.folder", "tdata"}


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def digest(path):
    with path.open("rb") as src:
        return hashlib.file_digest(src, "sha256").hexdigest()


def inputs(root):
    lines = (root / "SHA256SUMS").read_text("ascii").splitlines()
    hashes = {name: sha for sha, name in (line.split(maxsplit=1) for line in lines)}
    require(len(lines) == len(INPUTS) and hashes.keys() == INPUTS, "wrong bootstrap manifest")
    for name, expected in hashes.items():
        path = (root / name).resolve(strict=True)
        require(path.is_relative_to(root) and digest(path) == expected, f"changed input {name}")
    return hashes[RAW]


def permissions(out, executables):
    out.chmod(0o755)
    for path in out.rglob("*"):
        mode = path.lstat().st_mode
        name = path.relative_to(out).as_posix()
        require(path.name not in FORBIDDEN and (stat.S_ISREG(mode) or stat.S_ISDIR(mode)),
                f"unexpected bundle entry {name}")
        require(path.name != SO or name == f"lib/{SO}", "duplicate GPUI library")
        path.chmod(0o755 if stat.S_ISDIR(mode) or name in executables else 0o644)


def collect(pkg, tree, out, source_sha):
    app = pkg.App(tree)
    require(app.script == tree / "build.py" and callable(getattr(pkg.load(app.script), "helper_files", None)),
            "the packager would fall back to building helpers")
    products = tree / ".build/debug"
    require(products.resolve(strict=True).is_relative_to((tree / ".build").resolve()), "wrong Debug directory")
    for path in products.iterdir():
        if path.is_symlink():
            require(path.resolve(strict=True).is_relative_to(tree.parents[1]), f"external product {path.name}")
    info = pkg.app_information(tree, "Debug")
    require(plistlib.loads((products / "Info.plist").read_bytes()) == info, "wrong Debug Info.plist")
    app.desktop = None  # No menu registration or uninstaller in the diagnostic mount.
    out.mkdir()
    app.collect(out, products, None)
    (out / "Info.plist").write_bytes(plistlib.dumps(info))
    programs = [pkg.packed(name) for name in app.programs]
    require(programs[0] == "Telegram.bin", "unexpected launcher target")
    found = pkg.collect_libraries(out, programs, app.libraries())
    gpui, telegram = out / "lib" / SO, out / programs[0]
    require(SO in found and digest(gpui) == source_sha, "ldd picked an unexpected GPUI")
    try:
        pkg.library_licences(out, found, app.library_licences)
    except SystemExit as warning:
        print(f"local diagnostics only: {warning}", file=sys.stderr)
    pkg.rust_licences(out, app.rust_folders())
    pkg.relocate(out, programs)
    pkg.check_package(out, programs)
    dynamic = subprocess.check_output(["/usr/bin/readelf", "-d", "-W", telegram],
                                      env={"LANG": "C", "PATH": "/usr/bin:/bin"})
    needed = re.findall(rb"\(NEEDED\).*?\[([^\]\n]+)\]", dynamic)
    require(needed.count(SO.encode()) == 1, "Telegram must link directly to GPUI")
    require(pkg.library_folders(telegram) == ["$ORIGIN", "$ORIGIN/lib"], "wrong Telegram RPATH")
    with (out / "Telegram").open("rb") as launcher:
        require(launcher.read(10) == b"#!/bin/sh\n", "missing launcher")
    for name in ("grammars.dat", "loom-webkit", "OfficialSkins", "zoneinfo", "Assets.xcassets"):
        require((out / name).exists(), f"missing resource {name}")
    plistlib.loads((out / "en.lproj/Localizable.strings").read_bytes())
    permissions(out, {"Telegram", "loom-webkit", *programs})
    return {"telegram_sha256": digest(telegram), "gpui_sha256": digest(gpui),
            "source_gpui_sha256": source_sha, "app": APP, "loom": LOOM}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    require(sys.platform == "linux" and os.geteuid() != 0 and sys.flags.isolated and sys.flags.utf8_mode,
            "use an unprivileged Linux host and python3 -I -B -X utf8")
    root, out = args.root.resolve(strict=True), args.out.absolute()
    require(out.resolve() == out and not out.is_relative_to(root)
            and re.fullmatch(r"[/a-zA-Z0-9_.+-]+", str(out)), "need a canonical output outside ROOT")
    for target in (out, Path(str(out) + ".json"), Path(str(out) + "-symbols")):
        require(not os.path.lexists(target), f"already exists: {target}")
    path = os.pathsep.join(p for p in os.get_exec_path() if os.path.isabs(p))
    os.environ.clear()
    os.environ.update(PATH=path, LANG="C.UTF-8", HOME=str(root / "home"), TMPDIR=str(root / "tmp"),
                      CARGO_HOME=str(root / "home/.cargo"), RUSTUP_HOME=str(root / "home/.rustup"),
                      CARGO_NET_OFFLINE="true", RUSTUP_AUTO_INSTALL="0", GIT_TERMINAL_PROMPT="0",
                      TELEGRAM_ENGINE=str(root / "telegram-engine"))
    sys.dont_write_bytecode = True
    for repo, revision in ((root / "app", APP), (root / "app/packages/Loom", LOOM)):
        actual = subprocess.check_output(["git", "-C", repo, "rev-parse", "HEAD"], text=True).strip()
        require(actual == revision, "wrong source checkout")
    subprocess.run(["git", "-C", root / "app", "diff", "--quiet", "HEAD", "--",
                    "tools/package-app", "packages/TelegramHost/build.py", "packages/TelegramHost/package.json"],
                   check=True)
    source_sha = inputs(root)
    sys.path.insert(0, str(root / "app/tools/package-app"))
    import package
    os.umask(0o077)
    with tempfile.TemporaryDirectory(prefix="debug-pack-", dir=out.parent) as tmp:
        stage = Path(tmp)
        report = collect(package, root / HOST, stage / out.name, source_sha)
        (stage / (out.name + ".json")).write_text(json.dumps(report, sort_keys=True) + "\n", encoding="utf-8")
        package.publish(stage)  # Upstream local rename of the finished directory and its sidecars.
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
