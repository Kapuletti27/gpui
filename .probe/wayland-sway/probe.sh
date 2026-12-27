#!/usr/bin/env bash
# Disposable Ubuntu Noble amd64 machine, no existing desktop. Supply a local GPUI repo.
set -euo pipefail
umask 077
[[ "$GITHUB_REPOSITORY" == Kapuletti27/gpui && "$GITHUB_REF" == refs/heads/verify/wayland-sway-d8c444b1 ]]
[[ "$GITHUB_EVENT_NAME" == push && "$GITHUB_ACTIONS" == true && "$GITHUB_ACTOR" == Kapuletti27 ]]
test "$(id -u)" != 0
cd "$GITHUB_WORKSPACE"
export LC_ALL=C.UTF-8
test "$1" = "$GITHUB_WORKSPACE"
[[ $# == 1 && $(id -u) != 0 ]] || { echo 'Expected a non-root user and one GPUI checkout.' >&2; exit 2; }
for name in DISPLAY WAYLAND_DISPLAY WAYLAND_SOCKET SWAYSOCK I3SOCK XAUTHORITY DBUS_SESSION_BUS_ADDRESS DBUS_SYSTEM_BUS_ADDRESS; do
  [[ -z ${!name-} ]] || { echo "Refusing an existing display or bus ($name)." >&2; exit 2; }
done
grep -qx 'VERSION_CODENAME=noble' /etc/os-release
test "$(dpkg --print-architecture)" = amd64
for tool in git rustup cc pkg-config dpkg-deb apt-get curl tar sha256sum python3; do command -v "$tool"; done
here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
repo=$(cd -- "$1" && pwd -P)
base=60d016e69e58f80387f122eee9d37aa05dff334c
fix=d8c444b13de3d60187acf9583c8e0a203f38f422
client=crates/gpui_platform_linux/src/linux/wayland/client.rs
example=crates/gpui/examples/input.rs
test "$(git rev-parse HEAD)" = "$GITHUB_SHA"
test "$(git show -s --format=%P HEAD)" = "$fix"
probe=.probe/wayland-sway
files=(.github/workflows/wayland-sway.yml "$probe"/{keyboard.c,probe.sh,run.py,trace.patch})
test "$(git diff --no-renames --name-status "$fix" HEAD)" = "$(printf 'A\t%s\n' "${files[@]}")"
for path in "${files[@]}"; do
  test "$(git ls-tree HEAD -- "$path" | cut -d' ' -f1)" = 100644
  [[ -f "$path" && ! -L "$path" ]]
done
git diff --exit-code HEAD
test "$(git -C "$repo" show -s --format=%P "$fix")" = "$base"
test "$(git -C "$repo" diff --no-renames --name-only "$base" "$fix")" = "$client"
test "$(git -C "$repo" rev-parse "$fix:$example")" = d4c1a2b8f188b6c22ecfd54b3c94775db363f630
test "$(git -C "$repo" rev-parse "$fix:$client")" = 8841f3d8d7af28073fe923b37920acf681c323dd
test "$(git -C "$repo" rev-parse "$base:$client")" = 901cf43fde3fd4c097a603a7202f68f0e5d1fe53

# All scratch state lives on this disposable machine. No installs or maintainer scripts.
work=$(mktemp -d /tmp/gpui-sway.XXXXXXXX)
echo "Disposable files: $work"
df -h "$work"
test "$(df -Pk "$work" | awk 'NR == 2 {print $4}')" -ge 8388608
mkdir -p "$work"/{probe,source,overlay,state/lists/partial,cache/archives/partial,log,debs}
cd "$work/probe"
cp -- "$here"/{run.py,keyboard.c,trace.patch} .
sha256sum -c --strict <<'SUMS'
bc44409d5f6241234ca1cc8630a642354c80a1611bfc53d1e8cc8c1dc027a2eb  run.py
5a7c7f5adbe17f6cdcc04f42a115130cb2e60b2a9cffd61566f8f9f114a448ef  keyboard.c
ca76034463adab1e22aef874a2796f85467b28da1ff5906a8259e34bd364462d  trace.patch
SUMS
curl --proto '=https' --fail --silent --show-error --max-time 30 -o virtual.xml \
  https://raw.githubusercontent.com/atx/wtype/4b9cc29664f178cf380ccfe7f98405d38dffda3c/protocol/virtual-keyboard-unstable-v1.xml
echo '7ad7870003ecd592cae47dc19d277a609b7f18fd7b7be012623cf3225a7294f5  virtual.xml' | sha256sum -c --strict -

cat > "$work/sources.list" <<'SOURCES'
deb [arch=amd64 signed-by=/usr/share/keyrings/ubuntu-archive-keyring.gpg] https://archive.ubuntu.com/ubuntu noble main universe
deb [arch=amd64 signed-by=/usr/share/keyrings/ubuntu-archive-keyring.gpg] https://archive.ubuntu.com/ubuntu noble-updates main universe
deb [arch=amd64 signed-by=/usr/share/keyrings/ubuntu-archive-keyring.gpg] https://security.ubuntu.com/ubuntu noble-security main universe
SOURCES
cat > "$work/apt.conf" <<CONFIG
Dir::Etc::main "-";
Dir::Etc::parts "-";
Dir::Etc::sourceparts "-";
Dir::Etc::sourcelist "$work/sources.list";
Dir::State "$work/state";
Dir::State::status "/var/lib/dpkg/status";
Dir::Cache "$work/cache";
Dir::Log "$work/log";
Acquire::Languages "none";
Acquire::Retries "3";
CONFIG
(
  export APT_CONFIG="$work/apt.conf" LC_ALL=C
  cd "$work/debs"
  apt-get update
  # The input example enables both Linux backends. Link X11 without starting X.
  need=(sway libwayland-bin libwayland-dev libwayland-client0 libwayland-cursor0
        libwayland-egl1 libwayland-server0 libfontconfig-dev libfontconfig1
        libfreetype-dev libfreetype6 fonts-dejavu-core xkb-data libxkbcommon-dev
        libxkbcommon0 libxkbcommon-x11-dev libxkbcommon-x11-0 libx11-xcb-dev
        libx11-xcb1 libx11-dev libx11-6 libxcb1-dev libxcb1 libxcb-randr0-dev
        libxcb-randr0 libxcb-xfixes0-dev libxcb-xfixes0)
  apt-get --simulate --no-install-recommends install "${need[@]}" > "$work/plan"
  { printf '%s\n' "${need[@]}"; awk '/^Inst / {print $2}' "$work/plan"; } | sort -u > "$work/packages"
  mapfile -t packages < "$work/packages"
  apt-get download "${packages[@]}"
  for deb in ./*.deb; do
    dpkg-deb -f "$deb" Package Version
    dpkg-deb -x "$deb" "$work/overlay"
  done
)

usr="$work/overlay/usr"
lib="$usr/lib/x86_64-linux-gnu"
test -x "$usr/bin/sway"
test -x "$usr/bin/wayland-scanner"
test -r "$usr/share/X11/xkb/symbols/de"
test -r "$usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
export RUSTUP_HOME="$work/rustup" CARGO_HOME="$work/cargo" CARGO_TARGET_DIR="$work/target"
export RUSTUP_TOOLCHAIN=1.100.0 CARGO_INCREMENTAL=0 CARGO_PROFILE_DEV_DEBUG=0 CARGO_BUILD_JOBS=4
rustup toolchain install "$RUSTUP_TOOLCHAIN" --profile minimal --no-self-update
rustc --version | grep -E '^rustc 1\.100\.0 '
git -C "$repo" archive --format=tar "$fix" | tar --no-same-owner -xf - -C "$work/source"
cd "$work/source"
build_example() (
  export PKG_CONFIG_PATH="$lib/pkgconfig:$usr/share/pkgconfig"
  export LIBRARY_PATH="$lib" LD_LIBRARY_PATH="$lib"
  export CPATH="$usr/include:$usr/include/x86_64-linux-gnu:$usr/include/freetype2"
  pkg-config --exists --print-errors fontconfig freetype2 wayland-client xkbcommon xkbcommon-x11 x11-xcb xcb-randr xcb-xfixes
  cargo build --locked -p gpui --example input
)
for revision in "$base" "$fix"; do
  echo "Private Sway control/probe for $revision"
  git -C "$repo" show "$revision:$client" > "$client"
  git -C "$repo" show "$revision:$example" > "$example"
  git apply --check --whitespace=error-all "$work/probe/trace.patch"
  git apply --whitespace=error-all "$work/probe/trace.patch"
  build_example
  status=0
  env -i PATH=/usr/bin:/bin LANG=C.UTF-8 /usr/bin/python3 -I -B "$work/probe/run.py" \
    "$work/target/debug/examples/input" "$work/probe/virtual.xml" > "$work/$revision.log" || status=$?
  cat "$work/$revision.log"
  if [[ "$revision" == "$base" ]]; then
    test "$status" = 10
    grep -Eq '^extra backslashes after release: [1-9][0-9]*$' "$work/$revision.log"
  else
    test "$status" = 0
    grep -Fxq 'extra backslashes after release: 0' "$work/$revision.log"
  fi
done
echo 'PASS: extra insertion on 60d016e6 only, with fresh key repeat and release on both GPUI examples.'
