"""After ubuntu-runner/prepare.sh, run under guard.py with pinned Ubuntu 24.04 for linux/amd64"""

import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import time


BASE = Path(__file__).resolve().parents[1]
PY = ["/usr/bin/python3", "-I", "-B", "-X", "utf8"]
DOCKER = ["/usr/bin/docker", "--host", "unix:///var/run/docker.sock"]
# https://github.com/docker-library/repo-info/blob/21aca2ee9a79b1c7a54aa95a7bddf214aeb7f3ec/repos/ubuntu/remote/24.04.md#L20-L39
UBUNTU = "ubuntu@sha256:2cdbdced2e493da98397988c0b9d4da21e8d4e4294a9bda51ee17d2df95e246a"
APP = "7ec90f09d306fea642d80f18592cf936ec2054a5"
LOOM = "bb8b3753e1004b69ed38ac8c910c392353699e29"
PIN = "b0459f8e71d4158a9f16756f32743f3c06c06c99"
XML = "7ad7870003ecd592cae47dc19d277a609b7f18fd7b7be012623cf3225a7294f5"
LIB = "libloom_gpui.so"
CI = {"GITHUB_ACTIONS": "true", "RUNNER_OS": "Linux", "RUNNER_ENVIRONMENT": "github-hosted"}
# The public job runs only this exact set of inputs.
FILES = {
    "app-pair/build.py": "e62113bead4da768a364db1179ef9fe7d676ade82ee59c4322182f52c9a0a4a3",
    "app-pin/physical-release-test.patch": "264973c9c7a4ad56d83588ba656b1913a91f0e86f21a4c45d4b748f4df992cab",
    "app-pin/wayland-repeat-b0459f8e.patch": "03d3a6cb7231dc3d8938393f52c886d5a3350a6060fe60866f19a84eec562b4d",
    "current-build/bootstrap.py": "5f8e04584135e910656f5be3d94389059f43ec547c5c67e96442796181aaa27c",
    "debug-bundle/pack.py": "61c6e344e54d753decff2c4fd6df04d068259d6e5150b95edc92a34545b29a9f",
    "dual.c": "015216a007792d0f152ef0c9c481e5f96ef7f1d1211464b1b00ad80aa09a11a6",
    "dual_probe.py": "b295b77ba74bd8a691a62caef9fc14e2fabc9cb20c127de852c9888e4576f0dc",
    "native_release.py": "31f7b536f24cdefed387daf87800770401a555b8f08847e0643f4fe164ea42cf",
    "offline-run/Dockerfile": "98b679d42ecb44d0aac0538edf87912ba3116138455e9befafafd19c11fda805",
    "offline-run/run.py": "3efcb8bb076ab490d3d6be8231afd291b5867691742efb7b4ef8f539ac822cbb",
    "sample-export/check.py": "d8f7b0b89c35050ec593bfb47e7330647cc910b9e424ffcc5d9c62948db7b583",
    "sample-input/driver.py": "3e4852b52be11ad56ca2ffd5ccd4dfcb01d92a007d48621dfbc5a229154ec361",
    "sample-input/observer.py": "81498093c73b3fab64412f159577e84c0915f361c750e49ec9f332070f78255c",
    "sway-final/.probe/wayland-sway/keyboard.c": "5a7c7f5adbe17f6cdcc04f42a115130cb2e60b2a9cffd61566f8f9f114a448ef",
    "ubuntu-runner/guard.py": "ed0c4576d918c2049ceca299bb66874c0dbe8e7c920f3f61c3269d39b9eb4aa7",
    "ubuntu-runner/prepare.sh": "c996d255dcad735df27e6d521984432f3b08a60e03128fc5dac942858d84d28e",
}


def check(ok, message):
    if not ok:
        raise ValueError(message)


def digest(path):
    check(path.resolve(strict=True) == path and path.is_file(), "unexpected file path")
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def verified(stock, bundle, pair):
    pack = json.loads(bundle.with_suffix(".json").read_text())
    report = json.loads((pair / "pair.json").read_text())
    a, b = report["A"], report["B"]
    check(pack["app"] == report["telegram_commit"] == APP and pack["loom"] == report["loom_commit"] == LOOM
          and report["patch_sha256"] == FILES["app-pin/wayland-repeat-b0459f8e.patch"]
          and report["cargo_offline"] is True and report["loopback_required"] is False
          and all(report["toolchain"][t].startswith(t + " 1.100.0 ") for t in ("cargo", "rustc")),
          "unexpected application, Loom or toolchain")
    check(a["gpui_commit"] == PIN and b["gpui_commit"] != PIN and re.fullmatch("[a-f0-9]{40}", b["gpui_commit"])
          and a["graph_sha256"] == b["graph_sha256"] and re.fullmatch("[a-f0-9]{64}", a["graph_sha256"])
          and a["handler_blob"] == "901cf43fde3fd4c097a603a7202f68f0e5d1fe53"
          and b["handler_blob"] == "5f8c30f0407e10d24d3401cb2c5568dfe7225697"
          and a["handler_sha256"] == "b20e699e23d9632865fedde227a1e334dee6c2ddc54b18f54d5b605ccc1cfca5"
          and b["handler_sha256"] == "51e249864fa1ca470ebd2a0b03f04ed1713b5f2bcef538a8fb7a0c1790223f81",
          "wrong GPUI source or graph")
    raw = (stock / "app/packages/TelegramHost/.build/debug/Telegram").resolve(strict=True)
    tg, first, second = digest(bundle / "Telegram.bin"), digest(bundle / "lib" / LIB), digest(pair / LIB)
    check(raw.is_relative_to(stock) and digest(raw) == report["telegram_unpacked_sha256"]
          and tg == pack["telegram_sha256"] and first != second and second == b["library_sha256"]
          and first == pack["gpui_sha256"] == pack["source_gpui_sha256"] == a["library_sha256"]
          == digest(stock / "app/packages/Loom/Devkit/gpui/target/release" / LIB), "binary hash mismatch")
    return tg, first, second


def failure_hint(job, label):
    # Only fixed categories and diagnostic source line numbers may leave the runner.
    locations = [job / (label + ".log")]
    if label == "stock":
        locations += list((job / "stock/logs").glob("*.log"))
    markers = (b"no space left", b"permission denied", b"missing", b"failed to download",
               b"could not resolve", b"timed out", b"lock file", b"unexpected", b"unknown",
               b"unavailable", b"fatal error", b"error:", b"linker", b"cannot find",
               b"signal 9", b"out of memory", b"killed", b"offline", b"not found",
               b"requires", b"version", b"git fetch", b"could not compile", b"invalid",
               b"exit status 128", b"early eof", b"http 503", b"http 502", b"rate limit",
               b"connection reset", b"could not read username", b"tls", b"checksum",
               b"failed to clone", b"failed to get", b"unable to update", b"update the lock",
               b"failed to resolve", b"not a git repository", b"could not build module",
               b"undefined symbol", b"no such module", b"failed to run custom build command")
    for path in locations:
        if not path.is_file() or path.is_symlink():
            continue
        with path.open("rb") as f:
            f.seek(max(0, path.stat().st_size - 32768))
            tail = f.read().lower()
        if label == "pair":
            safe = rb"^pair-fail=(valueerror|keyerror|calledprocesserror|oserror|filenotfounderror|permissionerror|othererror):(\d{1,5})$"
            for category, ln in re.findall(safe, tail, flags=re.M)[-5:]:
                print(f"pair={category.decode()} line={int(ln)}", flush=True)
        for name in FILES:
            pattern = rb'file "[^"\n]*/' + re.escape(name.encode().lower()) + rb'", line ([0-9]{1,5}),'
            for ln in re.findall(pattern, tail)[-4:]:
                print(f"source={name} line={int(ln)}", flush=True)
        for tag in markers:
            if tag in tail:
                print("hint=" + tag.decode(), flush=True)
        for mode, code in re.findall(rb"^probe-(a|b|s)-exit=(\d{1,3})$", tail, flags=re.M):
            print(f"probe-{mode.decode()}-exit={int(code)}", flush=True)
        status = rb"^surface-status=([0-8] \d{1,3} -?\d{1,3} \d{1,3} [0-4] [01])$"
        for values in re.findall(status, tail, flags=re.M):
            print("surface-status=" + values.decode("ascii"), flush=True)
        for mode, aux in re.findall(rb"^probe-(a|b)-auxiliary=([01])$", tail, flags=re.M):
            print(f"probe-{mode.decode()}-auxiliary={int(aux)}", flush=True)
        for mode, seen in re.findall(rb"^probe-(a|b)-seed-seen=([01])$", tail, flags=re.M):
            print(f"probe-{mode.decode()}-seed-seen={int(seen)}", flush=True)


def main():
    e = os.environ
    check(sys.platform == "linux" and sys.version_info[:2] == (3, 12) and sys.flags.isolated
          and os.geteuid() == os.getuid() != 0 and platform.machine() == "x86_64"
          and platform.freedesktop_os_release()["VERSION_CODENAME"] == "noble"
          and all(e.get(k) == v for k, v in CI.items()) and e["REPOSITORY_PRIVATE"] == "false"
          and e["GITHUB_REPOSITORY"] == "Kapuletti27/gpui" and e["GITHUB_ACTOR"] == "Kapuletti27"
          and e["GITHUB_REF"] == "refs/heads/verify/wayland-telegram-map-f0af7eb9-29"
          and e["GITHUB_EVENT_NAME"] == "push", "unexpected runner")
    ubuntu = sys.argv[1] if len(sys.argv) == 2 else e.get("UBUNTU", UBUNTU)
    check(len(sys.argv) <= 2 and ubuntu == UBUNTU, "wrong Ubuntu linux/amd64 digest")
    temp = Path(e["RUNNER_TEMP"])
    tools, job = temp / "tg3576-tools", temp / "tg3576-flow"
    xml, iid = tools / "virtual.xml", job / "image"
    check(temp.resolve(strict=True) == temp and re.fullmatch(r"[/a-zA-Z0-9_.+-]+", str(temp))
          and int((tools / "start").read_text()) <= int((tools / "ready").read_text()) <= time.time()
          and re.search(r"Swift version 6\.4\.3(?:\s|$)", (tools / "swift.txt").read_text())
          and digest(xml) == XML, "missing or incorrect runner preparation")
    for name, sha in FILES.items():
        check(digest(BASE / name) == sha, "unverified " + name)
    os.umask(0o077)
    job.mkdir()
    (job / "home").mkdir()
    clean = dict(PATH="/usr/bin:/bin", HOME=str(job / "home"), LANG="C.UTF-8")
    compiler = dict(clean, PATH=str(tools / "bin") + ":" + e["PATH"])
    stock, bundle, pair = (job / p for p in ("stock", "bundle", "pair"))

    def phase(label, argv, env, *, pipe=subprocess.DEVNULL, capture=False):
        start = time.monotonic()
        print(f"start={label} free_bytes={shutil.disk_usage(job).free}", flush=True)
        with (job / (label + ".log")).open("xb") as log:
            result = subprocess.run(argv, env=env, stdin=pipe, cwd=job,
                                    stdout=subprocess.PIPE if capture else log, stderr=log)
        print(f"end={label} status={result.returncode} seconds={time.monotonic()-start:.3f} "
              f"free_bytes={shutil.disk_usage(job).free}", flush=True)
        if result.returncode:
            failure_hint(job, label)
            sys.exit(result.returncode if result.returncode > 0 else 128 - result.returncode)
        return result.stdout

    with (BASE / "offline-run/Dockerfile").open("rb") as dockerfile:
        phase("image", [*DOCKER, "build", "--platform=linux/amd64", "--build-arg", "UBUNTU=" + ubuntu,
                        "--iidfile", iid, "-"], clean, pipe=dockerfile)
    image = iid.read_text().strip()
    check(re.fullmatch("sha256:[a-f0-9]{64}", image), "invalid image ID")
    sample_env = clean | CI | {key: e[key] for key in (
        "RUNNER_TEMP", "GITHUB_REPOSITORY", "GITHUB_ACTOR", "REPOSITORY_PRIVATE")}
    phase("services", [*PY, BASE / "offline-run/run.py", "--services-only", image, xml], sample_env)
    print("Primary first: two matching maps and one repeat replay before focus, 4/4 startup events, 6/6 steps.", flush=True)
    phase("stock", [*PY, BASE / "current-build/bootstrap.py", stock, "--mode", "build"], compiler)
    phase("bundle", [*PY, BASE / "debug-bundle/pack.py", stock, bundle], compiler)
    phase("pair", [*PY, BASE / "app-pair/build.py", stock, pair, "--cargo-offline"], clean | CI)
    tg, a, b = verified(stock, bundle, pair)
    print(f"telegram_commit={APP} loom={LOOM} gpui_base={PIN} handler_patch={FILES['app-pin/wayland-repeat-b0459f8e.patch']}",
          flush=True)
    result = phase("sample", [*PY, BASE / "offline-run/run.py", image, bundle, pair / LIB, xml, tg, a, b],
                   sample_env, capture=True).decode("ascii").splitlines()
    check(len(result) == 3 and result[0] == "image=" + image, "missing sample results")
    for line, mode, sha in zip(result[1:], ("A", "B"), (a, b), strict=True):
        prefix = f"{mode} sample=confirmed Telegram={tg} GPUI={sha} "
        row = re.fullmatch(re.escape(prefix) + r"held=(\d{1,3}),(\d{1,3}) slashes_before=(\d{1,3}) slashes_after=(\d{1,3}) growth_2x500ms=\((\d{1,3}), (\d{1,3})\) "
                           r"ordinary_2x500ms=\(0, 0\) auxiliary=[01]", line)
        check(row is not None, "unexpected sample result")
        first, second, before, after, left, right = map(int, row.groups())
        check(first <= before and before + left + right <= after <= 255 - second
              and (mode == "A" or after <= 8), "invalid field counts")
        check(min(first, second) >= 3 and first + second + left + right <= 255
              and (min(left, right) >= 2 if mode == "A" else left == right == 0), "invalid sample growth")
    output = phase("export", [*PY, BASE / "sample-export/check.py", image, tg, a, b],
                   sample_env, capture=True)
    images = json.loads(output)
    check(set(images) == {"A.png", "B.png"}, "wrong image list")
    for mode in ("A", "B"):
        name = mode + ".png"
        check(digest(temp / "tg3576-verified" / name) == images[name], "unverified output")
    print("\n".join(result), flush=True)
    for mode in ("A", "B"):
        name = mode + ".png"
        print(f"{mode} sample_field_sha256={images[name]}")
        data = json.loads((temp / "tg3576-evidence" / (mode + ".json")).read_bytes())
        for kind in ("ordinary", "switched"):
            m = data["samples"][kind]
            print(f"{mode} condition={kind} ticks_per_sec={int(data['hz'])} "
                  f"cpu_ticks={int(m['ticks'])} elapsed_ns={int(m['ns'])} "
                  f"growth={int(m['growth'])} cpu_one_core_pct={float(m['cpu_one_core_pct']):.3f}")


if __name__ == "__main__":
    try:
        main()
    except ValueError as exc:
        sys.exit(str(exc) if type(exc) is ValueError else "invalid flow data")
    except (OSError, KeyError, TypeError, AttributeError):
        sys.exit("incomplete diagnostic inputs")
