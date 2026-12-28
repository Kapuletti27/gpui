"""Run two disposable offline sample sessions against one trusted Linux bundle."""

import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

BASE = Path(__file__).resolve().parents[1]
DOCKER = ["/usr/bin/docker", "--host", "unix:///var/run/docker.sock"]
FILES = {
    "sample-input/driver.py": "3e4852b52be11ad56ca2ffd5ccd4dfcb01d92a007d48621dfbc5a229154ec361",
    "sample-input/observer.py": "81498093c73b3fab64412f159577e84c0915f361c750e49ec9f332070f78255c",
    "sway-final/.probe/wayland-sway/keyboard.c": "5a7c7f5adbe17f6cdcc04f42a115130cb2e60b2a9cffd61566f8f9f114a448ef",
    "virtual.xml": "7ad7870003ecd592cae47dc19d277a609b7f18fd7b7be012623cf3225a7294f5",
}


def require(ok):
    if not ok:
        raise ValueError


def verified(path, expected, elf=False):
    require(path.is_file() and path.resolve(strict=True) == path and path.stat().st_mode & 4)
    with path.open("rb") as stream:
        if elf:
            require(stream.read(6) == b"\x7fELF\x02\x01")
            stream.seek(0)
        require(hashlib.file_digest(stream, "sha256").hexdigest() == expected)


def bind(source, target):
    require(source.is_absolute() and source.resolve(strict=True) == source)
    require(re.fullmatch(r"[/a-zA-Z0-9_.+-]+", str(source)))
    return ["--mount", f"type=bind,src={source},dst={target},readonly,bind-recursive=disabled"]


def bundle_mounts(root, telegram_sha, original_sha):
    # Only an unpacked application. Do not expose a checkout or SwiftPM scratch tree.
    require(root.is_dir() and root.parent != root and (root / "Info.plist").is_file())
    require((root / "Telegram").is_file() and (root / "lib").is_dir())
    mounts = bind(root, "/app")
    for directory, names, files in root.walk(on_error=raise_io):
        require(directory.stat().st_mode & 5 == 5)
        for name in names + files:
            entry = directory / name
            mode = entry.lstat().st_mode
            require(name not in {".git", ".build", ".ssh", ".env", "telegram.folder", "tdata"})
            require((stat.S_ISREG(mode) or stat.S_ISDIR(mode)) and not mode & 0o6000)
            require(name != "libloom_gpui.so" or entry == root / "lib/libloom_gpui.so")
    elf = root / "Telegram.bin"
    if elf.is_file():
        # package.py writes a shell launcher named Telegram. The observer verifies the ELF PID.
        mounts += bind(elf, "/app/Telegram")
    else:
        elf = root / "Telegram"
    verified(elf, telegram_sha, elf=True)
    require(elf.stat().st_mode & 1)
    verified(root / "lib/libloom_gpui.so", original_sha, elf=True)
    return mounts


def raise_io(error):
    raise error


def container(image, mounts, mode, *arguments):
    command = [
        *DOCKER, "run", "--pull=never", "--rm", "--init", "--log-driver=none",
        "--network=none", "--ipc=private", "--read-only", "--user=65033:65033",
        "--cap-drop=ALL", "--security-opt=no-new-privileges", "--pids-limit=384",
        "--ulimit=core=0:0", "--shm-size=256m", "--memory=4g",
        "--tmpfs=/tmp:exec,nosuid,nodev,size=512m,mode=1777", "--workdir=/tmp",
        *mounts, "--entrypoint=/usr/bin/env", image,
        "-i", "CI=true", "PATH=/usr/bin:/bin", "LANG=C.UTF-8",
        "/usr/bin/timeout", "--kill-after=8", "180", "/usr/bin/python3", "-I", "-B",
        "/probe/dual_probe.py" if mode == "S" else "/probe/sample-input/driver.py",
        *arguments, "/probe/virtual.xml",
    ]
    reply = subprocess.run(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, timeout=215, check=False,
                           env={"PATH": "/usr/bin:/bin", "HOME": "/nonexistent"})
    if reply.returncode:
        print(f"probe-{mode}-exit={abs(reply.returncode)}", file=sys.stderr, flush=True)
        if mode in ("A", "B") and reply.stdout in (b"seed-seen=0\n", b"seed-seen=1\n"):
            seen = int(reply.stdout == b"seed-seen=1\n")
            print(f"probe-{mode}-seed-seen={seen}", file=sys.stderr, flush=True)
        if mode == "S":
            pattern = (rb"^failed_phase ([0-8]) trace_code ([0-9]{1,3}) child_exit (-?[0-9]{1,3}) "
                       rb"parse_code ([0-9]{1,3}) bindings ([0-4]) primary ([01])$")
            for fields in re.findall(pattern, reply.stdout, re.M):
                details = " ".join(str(int(num)) for num in fields)
                print("surface-status=" + details, file=sys.stderr, flush=True)
        elif mode in ("A", "B") and reply.stdout in (b"auxiliary=0\n", b"auxiliary=1\n"):
            bit = int(reply.stdout == b"auxiliary=1\n")
            print(f"probe-{mode}-auxiliary={bit}", file=sys.stderr, flush=True)
        raise ValueError
    return reply.stdout


def run_variant(image, mounts, mode, tg, gpui, evidence):
    output = container(image, mounts, mode, mode, "/app/Telegram", gpui)
    aux, sep, output = output.partition(b"\n")
    require(sep and aux in (b"auxiliary=0", b"auxiliary=1"))
    first_line, separator, extra = output.partition(b"\n")
    require(separator and len(extra) <= 180000)
    records = extra.splitlines()
    prefix = f"{mode} sample=confirmed Telegram={tg} GPUI={gpui} "
    result = re.fullmatch(re.escape(prefix) + r"held=(\d{1,3}),(\d{1,3}) slashes_before=(\d{1,3}) slashes_after=(\d{1,3}) "
                          r"growth_2x500ms=\((\d{1,3}), (\d{1,3})\) ordinary_2x500ms=\(0, 0\)\n",
                          (first_line + separator).decode("ascii"))
    require(result is not None)
    first, second, before, after, left, right = map(int, result.groups())
    require(first <= before and before + left + right <= after <= 255 - second)
    require(mode == "A" or after <= 8)
    require(min(first, second) >= 3 and first + second + left + right <= 255)
    require(min(left, right) >= 2 if mode == "A" else (left, right) == (0, 0))
    cpu = records.pop(0).split()
    require(len(cpu) == 8 and cpu[0] == b"cpu" and all(re.fullmatch(rb"\d{1,11}", x) for x in cpu[1:]))
    hz, *data = map(int, cpu[1:])
    require(0 < hz <= 10000)
    samples = {}
    for key, (ticks, ns, growth) in [("switched", data[:3]), ("ordinary", data[3:])]:
        require(8_000_000_000 <= ns <= 8_500_000_000 and ticks <= 64 * hz)
        require(growth < 256 and (growth == 0 or (mode == "A" and key == "switched")))
        samples[key] = dict(ticks=ticks, ns=ns, growth=growth, cpu_one_core_pct=round(1e11 * ticks / (hz * ns), 3))
    import json
    with (evidence / (mode + ".json")).open("x", encoding="utf-8") as f:
        json.dump(dict(telegram=tg, gpui=gpui, image=image, hz=hz, samples=samples), f, sort_keys=True)
    import base64, struct, zlib
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))
    for slot in (1, 2):
        label, encoded = records.pop(0).split()
        require(label == b"field" and len(encoded) <= 88000)
        ppm = base64.b64decode(encoded, validate=True)
        match = re.match(rb"P6\n([0-9]{1,3}) ([0-9]{1,2})\n255\n", ppm)
        require(match)
        w, h = map(int, match.groups())
        pixels = ppm[match.end():]
        require(56 <= w <= 320 and 10 <= h <= 68 and len(pixels) == w*h*3)
        scan = b"".join(b"\0" + pixels[i:i+3*w] for i in range(0, len(pixels), 3*w))
        with (evidence / f"{mode}-{slot}.png").open("xb") as f:
            f.write(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0))
                    + chunk(b"IDAT", zlib.compress(scan)) + chunk(b"IEND", b""))
    require(not records)
    return (f"{prefix}held={first},{second} slashes_before={before} slashes_after={after} growth_2x500ms=({left}, {right}) "
            f"ordinary_2x500ms=(0, 0) auxiliary={int(aux == b'auxiliary=1')}")


def service_mounts(xml):
    mounts = []
    for name, sha in FILES.items():
        src = Path(xml) if name == "virtual.xml" else BASE / name
        verified(src, sha)
        mounts += bind(src, "/probe/" + name)
    return mounts


def main():
    require(sys.platform == "linux" and sys.flags.isolated and os.getuid() == os.geteuid() != 0)
    require(os.getenv("GITHUB_ACTIONS") == "true" and os.getenv("RUNNER_OS") == "Linux")
    require(os.getenv("RUNNER_ENVIRONMENT") == "github-hosted" and os.getenv("REPOSITORY_PRIVATE") == "false")
    require(os.getenv("GITHUB_REPOSITORY") == "Kapuletti27/gpui" and os.getenv("GITHUB_ACTOR") == "Kapuletti27")
    if len(sys.argv) == 4 and sys.argv[1] == "--services-only":
        image, xml = sys.argv[2:]
        require(re.fullmatch(r"sha256:[0-9a-f]{64}", image))
        mounts = service_mounts(xml)
        for name, expected in (("dual.c", "015216a007792d0f152ef0c9c481e5f96ef7f1d1211464b1b00ad80aa09a11a6"),
                               ("dual_probe.py", "b295b77ba74bd8a691a62caef9fc14e2fabc9cb20c127de852c9888e4576f0dc")):
            verified(BASE / name, expected)
            mounts += bind(BASE / name, "/probe/" + name)
        report = container(image, mounts, "S").splitlines()
        require(report[-1:] == [b"observer_first 0 subscriptions 2, XKB maps equal, repeat pair 1, startup 4/4, steps 6/6"])
        return
    image, package, patched, xml, tg, a, b = sys.argv[1:]
    require(re.fullmatch(r"sha256:[0-9a-f]{64}", image))
    require(a != b and all(re.fullmatch("[0-9a-f]{64}", sha) for sha in (tg, a, b)))
    root, replacement = Path(package), Path(patched)
    require(not replacement.is_relative_to(root) and replacement.name == "libloom_gpui.so")
    verified(replacement, b, elf=True)
    mounts = bundle_mounts(root, tg, a)
    mounts += service_mounts(xml)
    variant = mounts + bind(replacement, "/app/lib/libloom_gpui.so")
    import tempfile
    os.umask(0o077)
    root = Path(os.environ["RUNNER_TEMP"]).resolve(strict=True)
    require(root.is_absolute())
    target = root / "tg3576-evidence"
    require(not os.path.lexists(target))
    with tempfile.TemporaryDirectory(dir=root, prefix="evidence-") as private:
        evidence = Path(private) / "verified"
        evidence.mkdir(mode=0o700)
        first = run_variant(image, mounts, "A", tg, a, evidence)
        second = run_variant(image, variant, "B", tg, b, evidence)
        evidence.rename(target)
    print("image=" + image)
    print(first)
    print(second)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        sys.exit("Inconclusive offline comparison. Check inputs, image and sample prerequisites.")
