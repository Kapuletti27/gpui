#!/usr/bin/env bash
# Only for the disposable public fork runner. Do not install host packages.
set -euo pipefail
[[ "$GITHUB_REPOSITORY" == Kapuletti27/gpui && "$GITHUB_REF" == refs/heads/verify/wayland-repeat-d8c444b1 ]]
[[ "$GITHUB_EVENT_NAME" == push && "$GITHUB_ACTIONS" == true && "$GITHUB_ACTOR" == Kapuletti27 ]]
test "$(id -u)" != 0
cd "$GITHUB_WORKSPACE"
export LC_ALL=C.UTF-8
base=60d016e69e58f80387f122eee9d37aa05dff334c
fix=d8c444b13de3d60187acf9583c8e0a203f38f422
client=crates/gpui_platform_linux/src/linux/wayland/client.rs
test_file=crates/gpui_platform_linux/src/linux/wayland/client/test_client.rs
probe=.probe/wayland-repeat
stage='proof files and pinned commits'
report() {
  local rc=$?
  if ((rc != 0)); then
    printf 'FAILED at %s (exit %s). No proof of a fix.\n' "$stage" "$rc" >> "$GITHUB_STEP_SUMMARY"
  fi
}
trap report EXIT

test "$(git rev-parse HEAD)" = "$GITHUB_SHA"
test "$(git show -s --format=%P HEAD)" = "$fix"
test "$(git show -s --format=%P "$fix")" = "$base"
test "$(git diff --no-renames --name-only "$base" "$fix")" = "$client"
test "$(git rev-parse "$fix:$client")" = 8841f3d8d7af28073fe923b37920acf681c323dd
test "$(git rev-parse "$fix:$test_file")" = 72309daa93b33b42a73a61702b71b704d95e0370
files=(.github/workflows/wayland-repeat.yml "$probe"/{dispatch-v2.patch,late-release.patch,ubuntu.sh})
test "$(git diff --no-renames --name-status "$fix" HEAD)" = "$(printf 'A\t%s\n' "${files[@]}")"
for path in "${files[@]}"; do
  test "$(git ls-tree HEAD -- "$path" | cut -d' ' -f1)" = 100644
  [[ -f "$path" && ! -L "$path" ]]
done
git diff --exit-code HEAD
sha256sum -c --strict <<'SUMS'
fb68e0aa44c625e2ccbcb06f15db9532d0c8f62bbea671870619b195f25faa18  .probe/wayland-repeat/dispatch-v2.patch
7551a44b1719e964e0405b146e472327de5b61fe25eaf79a59fb6d14a96f07ab  .probe/wayland-repeat/late-release.patch
SUMS
df -h "$RUNNER_TEMP"
test "$(df -Pk "$RUNNER_TEMP" | awk 'NR == 2 {print $4}')" -ge 8388608
work=$(mktemp -d "$RUNNER_TEMP/wayland.XXXXXXXX")
git worktree add --detach "$work/source" "$fix"
cd "$work/source"
for patch in dispatch-v2.patch late-release.patch; do
  path="$GITHUB_WORKSPACE/$probe/$patch"
  git apply --index --check --whitespace=error-all "$path"
  git apply --index --whitespace=error-all "$path"
  test "$(git diff --cached --name-only)" = "$test_file"
done
git diff --cached --check

stage='Ubuntu native dependencies'
unset DISPLAY WAYLAND_DISPLAY WAYLAND_SOCKET SWAYSOCK
test "$(dpkg --print-architecture)" = amd64
grep -qx 'VERSION_CODENAME=noble' /etc/os-release
for tool in rustup cc pkg-config apt-get dpkg-deb; do command -v "$tool"; done
modules=(fontconfig freetype2 wayland-client xkbcommon)
native_ready() {
  pkg-config --exists "${modules[@]}" &&
    test -r "${XKB_CONFIG_ROOT:-/usr/share/X11/xkb}/symbols/de"
}
if ! native_ready; then
  prefix="$work/root"
  mkdir -p "$work"/{state/lists/partial,cache/archives/partial,log,debs,root}
  cat > "$work/sources.list" <<'SOURCES'
deb [arch=amd64 signed-by=/usr/share/keyrings/ubuntu-archive-keyring.gpg] https://archive.ubuntu.com/ubuntu noble main
deb [arch=amd64 signed-by=/usr/share/keyrings/ubuntu-archive-keyring.gpg] https://archive.ubuntu.com/ubuntu noble-updates main
deb [arch=amd64 signed-by=/usr/share/keyrings/ubuntu-archive-keyring.gpg] https://security.ubuntu.com/ubuntu noble-security main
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
    # Development symlinks need their runtime targets in the same directory.
    need=(libfontconfig-dev libfontconfig1 libfreetype-dev libfreetype6
          libwayland-dev libwayland-client0 libwayland-cursor0 libwayland-egl1 libwayland-server0
          libxkbcommon-dev libxkbcommon0 xkb-data)
    apt-get --simulate --no-install-recommends install "${need[@]}" > "$work/plan"
    { printf '%s\n' "${need[@]}"; awk '/^Inst / { print $2 }' "$work/plan"; } | sort -u > "$work/packages"
    mapfile -t packages < "$work/packages"
    apt-get download "${packages[@]}"
    for deb in ./*.deb; do
      dpkg-deb -f "$deb" Package Version
      dpkg-deb -x "$deb" "$prefix"
    done
  )
  lib="$prefix/usr/lib/x86_64-linux-gnu"
  export PKG_CONFIG_PATH="$lib/pkgconfig:$prefix/usr/share/pkgconfig"
  export LIBRARY_PATH="$lib" LD_LIBRARY_PATH="$lib"
  export CPATH="$prefix/usr/include:$prefix/usr/include/x86_64-linux-gnu:$prefix/usr/include/freetype2"
  export XKB_CONFIG_ROOT="$prefix/usr/share/X11/xkb"
fi

stage='native link, loader and US/Neo keymap'
pkg-config --exists --print-errors "${modules[@]}"
pkg-config --modversion "${modules[@]}"
flags=$(pkg-config --cflags --libs "${modules[@]}")
read -ra opts <<< "$flags"
cc -x c - -o "$work/native" "${opts[@]}" <<'C'
#include <fontconfig/fontconfig.h>
#include <ft2build.h>
#include FT_FREETYPE_H
#include <wayland-client.h>
#include <xkbcommon/xkbcommon.h>
#include <xkbcommon/xkbcommon-keysyms.h>
int main(void) {
    FT_Library ft;
    if (!wl_display_interface.name || !FcGetVersion() || FT_Init_FreeType(&ft)) return 1;
    FT_Done_FreeType(ft);
    struct xkb_context *ctx = xkb_context_new(XKB_CONTEXT_NO_ENVIRONMENT_NAMES);
    if (!ctx) return 2;
    struct xkb_rule_names names = {
        .rules = "evdev", .model = "pc105", .layout = "us,de", .variant = ",neo"
    };
    struct xkb_keymap *map = xkb_keymap_new_from_names(ctx, &names, XKB_KEYMAP_COMPILE_NO_FLAGS);
    if (!map) return 3;
    xkb_keycode_t first = xkb_keymap_key_by_name(map, "BKSL");
    xkb_keycode_t next = xkb_keymap_key_by_name(map, "AC01");
    if (!xkb_keymap_key_repeats(map, first) || !xkb_keymap_key_repeats(map, next)) return 4;
    struct xkb_state *state = xkb_state_new(map);
    if (!state || xkb_state_key_get_one_sym(state, first) != XKB_KEY_backslash) return 5;
    xkb_state_update_mask(state, 0, 0, 0, 0, 0, 1);
    if (xkb_state_key_get_one_sym(state, first) != XKB_KEY_ISO_Level3_Shift) return 6;
    xkb_state_unref(state);
    xkb_keymap_unref(map);
    xkb_context_unref(ctx);
    return 0;
}
C
"$work/native"

stage='Rust 1.100.0'
export RUSTUP_HOME="$work/rustup" CARGO_HOME="$work/cargo" CARGO_TARGET_DIR="$work/target"
export RUSTUP_TOOLCHAIN=1.100.0 CARGO_TERM_COLOR=never CARGO_BUILD_JOBS=4
export CARGO_INCREMENTAL=0 CARGO_PROFILE_DEV_DEBUG=0 CARGO_PROFILE_TEST_DEBUG=0
rustup toolchain install "$RUSTUP_TOOLCHAIN" --profile minimal --no-self-update
rustc --version | grep -E '^rustc 1\.100\.0 '
cargo --version
xkb=linux::wayland::client::tests::a_modifier_release_stops_only_its_own_repeat
shift=linux::wayland::client::tests::client_key_repeat_uses_modifiers_after_shift_release
dispatch=linux::wayland::client::test_client::wayland_key_release_after_layout_change_stops_the_timer
late=linux::wayland::client::test_client::a_late_modifier_release_keeps_the_newer_key_repeating
test_one() {
  cargo test --locked -p gpui_platform_linux --lib --no-default-features --features wayland \
    "$1" -- --exact --color never --test-threads=1
}

stage='original dispatch control at 60d016e6'
git show "$base:$client" > "$client"
git diff --exit-code "$base" -- "$client"
log="$work/control.log"
status=0
test_one "$dispatch" > "$log" 2>&1 || status=$?
tail -n 40 "$log"
test "$status" = 101
grep -Fx "test $dispatch ... FAILED" "$log"
grep -F 'left: [(0, "down"), (0, "repeat")]' "$log"
grep -F 'right: [(0, "down")]' "$log"
grep -F 'test result: FAILED. 0 passed; 1 failed; 0 ignored;' "$log"
echo '60d016e6 reproduced the extra repeat after release.' >> "$GITHUB_STEP_SUMMARY"

stage='restoring the pinned client'
git show "$fix:$client" > "$client"
git diff --exit-code
for name in "$xkb" "$dispatch" "$shift" "$late"; do
  stage="$name"
  log="$work/${name##*::}.log"
  test_one "$name" 2>&1 | tee "$log"
  grep -Fx "test $name ... ok" "$log"
  grep -F 'test result: ok. 1 passed; 0 failed; 0 ignored;' "$log"
  printf -- '- PASS %s\n' "$name" >> "$GITHUB_STEP_SUMMARY"
done
stage='final source and result check'
git diff --exit-code
test "$(git diff --cached --name-only)" = "$test_file"
echo 'PASS d8c444b1. All four exact Linux tests passed. Live Wayland and Telegram were not exercised.' | tee -a "$GITHUB_STEP_SUMMARY"
