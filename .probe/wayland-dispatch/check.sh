#!/usr/bin/env bash
# Disposable Ubuntu 24.04 amd64 runner, preinstalled desktop-test deps, sway and Rust 1.100.0.
# bash check.sh GPUI_REPO small-test/wayland-repeat.patch sway-final/.probe/wayland-sway/keyboard.c [virtual.xml]
# Mirrors .github/scripts/linux-window-tests.sh (wayland backend) and private Sway run 52171586056.
set -euo pipefail
umask 077
[[ ( $# == 3 || $# == 4 ) && $EUID != 0 && $(uname -sm) == 'Linux x86_64' ]]
grep -qx VERSION_CODENAME=noble /etc/os-release
for var in DISPLAY WAYLAND_DISPLAY WAYLAND_SOCKET SWAYSOCK I3SOCK XAUTHORITY DBUS_SESSION_BUS_ADDRESS DBUS_SYSTEM_BUS_ADDRESS; do
    [[ -z ${!var-} ]] || { echo "Refusing existing session ($var)" >&2; exit 2; }
done
export LC_ALL=C.UTF-8 GIT_NO_REPLACE_OBJECTS=1 GIT_NO_LAZY_FETCH=1
export RUSTUP_TOOLCHAIN=1.100.0
rustc -V | grep -E '^rustc 1\.100\.0 '
cargo -V | grep -E '^cargo 1\.100\.0 '
pkg-config --exists --print-errors wayland-client xkbcommon freetype2 fontconfig
[[ -x /usr/bin/sway && -r /usr/share/X11/xkb/symbols/de ]]
# Record actual Ubuntu package revisions without consulting a mirror.
dpkg-query -W -f='${Package}\t${Version}\t${db:Status-Status}\n' |
    awk '$3=="installed" && $1~/^(sway$|libwlroots|libwayland|libxkbcommon|libfontconfig|libfreetype|libc6$|fonts-dejavu-core$|xkb-data$|python3$|pkgconf$|gcc-[0-9]+$)/ {print $1, $2}'
sha256sum -- "$0"
base=60d016e69e58f80387f122eee9d37aa05dff334c
client=crates/gpui_platform_linux/src/linux/wayland/client.rs
name=linux::wayland::client::tests::releasing_a_key_as_a_modifier_cancels_the_pending_repeat
repo=$(realpath -e -- "$1")
[[ $(git -C "$repo" rev-parse "$base:$client") == 901cf43fde3fd4c097a603a7202f68f0e5d1fe53 ]]
work=$(mktemp -d /tmp/gpui-dispatch.XXXXXXXX)
trap '[[ "$work" == /tmp/gpui-dispatch.???????? ]] && rm -rf -- "$work"' EXIT
export CARGO_TARGET_DIR="$work/target"
here=$(dirname -- "$0")
if [[ -f "$here/dispatch-v3.patch" ]]; then
    cp -- "$here/dispatch-v3.patch" "$work/"
else
    cp -- "$here/../dispatch-keyup-coverage/dispatch-v3.patch" "$work/"
fi
cp -- "$2" "$work/wayland-repeat.patch"
cp -- "$3" "$work/keyboard.c"
if [[ $# == 4 ]]; then
    cp -- "$4" "$work/virtual.xml"
else
    curl --proto '=https' -fsS --max-time 30 -o "$work/virtual.xml" \
        https://raw.githubusercontent.com/atx/wtype/4b9cc29664f178cf380ccfe7f98405d38dffda3c/protocol/virtual-keyboard-unstable-v1.xml
fi
cd "$work"
sha256sum -c --strict <<'SHA'
443e77db50d87839ce71deaf4c3736c1b5af403a0a0a627ba07313cf066cd6a5  dispatch-v3.patch
a7a7af1fc3ca2332f9744cc3b1a0e0a5d6f5005e73f62438bbeda8aff28e4ee7  wayland-repeat.patch
5a7c7f5adbe17f6cdcc04f42a115130cb2e60b2a9cffd61566f8f9f114a448ef  keyboard.c
7ad7870003ecd592cae47dc19d277a609b7f18fd7b7be012623cf3225a7294f5  virtual.xml
SHA
mkdir -p source "${client%/*}"
git -C "$repo" archive --format=tar "$base" | tar --no-same-owner -xf - -C source
blob() { [[ $(git hash-object --no-filters -- "$client") == "$1" ]] || { echo "Unexpected client.rs, expected $1" >&2; exit 2; }; }
# Prove the full client delta reproduces d8c444b13de3d60187acf9583c8e0a203f38f422.
cp "source/$client" "$client"
blob 901cf43fde3fd4c097a603a7202f68f0e5d1fe53
git apply --whitespace=error-all --include="$client" wayland-repeat.patch
blob 8841f3d8d7af28073fe923b37920acf681c323dd
# Only hunk 1 is production. Exclude its unrelated unit test and release note.
awk '/^@@ /{++n} n<2; END{if(n!=3)exit 1}' wayland-repeat.patch > production.patch
cp "source/$client" "$client"
git apply --whitespace=error-all production.patch
blob 18e1b52c49cb13b07091e0067206b3a9c1110896
wayland-scanner client-header virtual.xml virtual.h
wayland-scanner private-code virtual.xml virtual.c
cc -std=c11 -I. keyboard.c virtual.c -o keyboard -lwayland-client -lxkbcommon
cd source
[[ $(git hash-object --no-filters -- Cargo.lock) == 011caf3753cea0d836b5e21820c898cbc70828ad ]]
echo "GPUI $base, Cargo.lock $(git hash-object --no-filters -- Cargo.lock)"
git apply --whitespace=error-all ../dispatch-v3.patch
cargo_args=(test --locked -p gpui_platform_linux --no-default-features --features wayland --lib --no-run --message-format=json-render-diagnostics)
for stage in base fixed; do
    if [[ $stage == base ]]; then
        blob 86c44cc77b7a2db1a3ce737d4b6cc340955d8ff0
    else
        git apply --whitespace=error-all ../production.patch
        blob a1bc0e0b4b8a6af91207e97040a87028b39c2625
        cargo_args+=(--offline)
    fi
    echo "Building $stage $(git hash-object --no-filters -- "$client")"
    env -i PATH="$PATH" HOME="$work" RUSTUP_HOME="${RUSTUP_HOME:-$HOME/.rustup}" \
        LC_ALL="$LC_ALL" RUSTUP_TOOLCHAIN="$RUSTUP_TOOLCHAIN" CARGO_TARGET_DIR="$CARGO_TARGET_DIR" \
        CARGO_INCREMENTAL=0 CARGO_PROFILE_DEV_DEBUG=0 CARGO_PROFILE_TEST_DEBUG=0 CARGO_BUILD_JOBS=1 CARGO_TERM_COLOR=never \
        cargo "${cargo_args[@]}" > ../build.jsonl 2> ../build.log || {
        awk '/^error|^ *-->/{print substr($0,1,180); if(++n==8)exit}' ../build.log >&2
        tail -n 3 ../build.log | cut -c1-180 >&2
        exit 3
    }
    env -i PATH=/usr/bin:/bin LANG=C.UTF-8 /usr/bin/python3 -I -B - "$work" "$stage" "$name" <<'PY'
import contextlib, json, os, re, select, socket, struct, subprocess as sp, sys, time
from pathlib import Path

work, stage, name = sys.argv[1:]
work = Path(work)
root = work / stage
root.mkdir(mode=0o700)
def require(ok, reason):
    if not ok:
        sys.exit(f"{stage}: {reason}")

with (work / "build.jsonl").open() as f:
    binary, = [Path(a["executable"]).resolve(strict=True) for a in map(json.loads, f)
               if a["reason"] == "compiler-artifact" and a["target"]["name"] == "gpui_platform_linux"
               and a["profile"]["test"] and a["executable"] and not a["fresh"]]
require(binary.is_relative_to(work / "target"), "unexpected test executable")
bus = f"unix:path={root}/no-bus"
env = dict(os.environ, HOME=str(root), XDG_RUNTIME_DIR=str(root), XDG_SESSION_TYPE="wayland",
           XDG_CONFIG_HOME=str(root), XDG_CACHE_HOME=str(root), XDG_CONFIG_DIRS=str(root),
           DBUS_SESSION_BUS_ADDRESS=bus, DBUS_SYSTEM_BUS_ADDRESS=bus)
conf = root / "sway.conf"
conf.write_text("xwayland disable\nseat seat0 fallback true\noutput HEADLESS-1 resolution 1024x768\n")
def stop(p):
    p.terminate()
    try:
        p.wait(3)
    except sp.TimeoutExpired:
        p.kill()
        p.wait()

with contextlib.ExitStack() as stack:
    sway = sp.Popen(["/usr/bin/sway", "-c", conf], cwd=root, stdin=sp.DEVNULL,
                    env=dict(env, WLR_BACKENDS="headless", WLR_HEADLESS_OUTPUTS="1", WLR_RENDERER="pixman"))
    stack.callback(stop, sway)
    # The Unix pathname appears at bind(), before listen(). Pin the first inode,
    # retry only ECONNREFUSED and keep this exact connection for keyboard.c.
    deadline = time.monotonic() + 10
    display = None
    while time.monotonic() < deadline:
        require(sway.poll() is None, "Sway exited")
        sockets = [p for p in root.glob("wayland-*") if p.is_socket()]
        if not sockets and display is None:
            time.sleep(0.05)
            continue
        require(len(sockets) == 1, "expected a single private Wayland socket")
        if display is None:
            display, = sockets
            ident = display.stat()
        require(sockets == [display] and display.resolve() == display and ident.st_uid == os.getuid()
                and os.path.samestat(ident, display.stat()), "unexpected or replaced socket")
        with socket.socket(socket.AF_UNIX) as sock:
            sock.settimeout(0.5)
            try:
                sock.connect(str(display))
            except ConnectionRefusedError:
                time.sleep(0.025)
                continue
            sock.setblocking(True)
            pid, uid, _ = struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            require((pid, uid) == (sway.pid, os.getuid()), "socket owner is not our Sway")
            fd = sock.fileno()
            vk = sp.Popen([work / "keyboard", str(fd), str(pid)], pass_fds=(fd,), cwd=root,
                          env=env, stdin=sp.PIPE, stdout=sp.PIPE)
            stack.callback(stop, vk)
        break
    else:
        sys.exit(f"{stage}: Sway did not start listening within 10 s")
    # 'mapped' follows two wl_display_roundtrip calls, including the keyboard keymap.
    # Keep stdin open but never write to it. Only the in-process Dispatch test injects events.
    require(select.select([vk.stdout], [], [], 8)[0] and vk.stdout.readline() == b"mapped\n", "no keymap")
    def live():
        require(sway.poll() is None and vk.poll() is None and not display.is_symlink()
                and os.path.samestat(ident, display.stat()), "private session changed")
    live()
    print(f"{stage}: private Sway replied, keyboard mapped", flush=True)
    run = sp.run([binary, name, "--exact", "--ignored", "--test-threads=1", "--color=never"],
                 env=dict(env, WAYLAND_DISPLAY=display.name, GPUI_TEST_WAYLAND_DISPLAY=display.name,
                          GPUI_TEST_ISOLATED_DISPLAY=display.name, GPUI_TEST_COMPOSITOR="Wayland",
                          GPUI_RENDERER="cpu", LIBGL_ALWAYS_SOFTWARE="1"),
                 cwd=root, stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.STDOUT, text=True, timeout=45)
    live()
log = run.stdout
print(log[-1600:], flush=True)
require(log.splitlines().count("running 1 test") == 1, "exact filter missed the test")
if stage == "base":
    require(run.returncode == 101 and f"test {name} ... FAILED" in log.splitlines()
            and "test result: FAILED. 0 passed; 1 failed; 0 ignored;" in log, "wrong control failure")
    require(log.count("panicked at ") == 1 and re.search(
        r"panicked at [^\n]*linux/wayland/client\.rs:10058:9:\nassertion `left == right` failed\n"
        r"  left: Some\(KeyCode\(51\)\)\n right: None\n", log), "not the stuck BKSL after release")
else:
    require(run.returncode == 0 and f"test {name} ... ok" in log.splitlines()
            and "test result: ok. 1 passed; 0 failed; 0 ignored;" in log, "fixed check did not pass")
PY
done
echo 'PASS: held BKSL reproduced on 60d016e6, stopped by the d8c444b1 production change without a spurious KeyUp in Neo. Ordinary US KeyUp reached the window.'
