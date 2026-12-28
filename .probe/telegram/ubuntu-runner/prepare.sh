#!/usr/bin/env bash
# Preparation on a fresh standard public GitHub-hosted Noble VM only.
set -euo pipefail
umask 077
export LC_ALL=C.UTF-8
[[ $# == 0 && $(id -u) != 0 && ${GITHUB_ACTIONS:-} == true ]]
[[ ${RUNNER_ENVIRONMENT:-} == github-hosted && ${RUNNER_OS:-} == Linux && ${RUNNER_ARCH:-} == X64 ]]
[[ ${GITHUB_REPOSITORY:-} == Kapuletti27/gpui && ${GITHUB_ACTOR:-} == Kapuletti27 ]]
[[ ${REPOSITORY_PRIVATE:-} == false && ${GITHUB_REF:-} == refs/heads/verify/* ]]
[[ ${GITHUB_EVENT_NAME:-} == push || ${GITHUB_EVENT_NAME:-} == workflow_dispatch ]]
[[ $(dpkg --print-architecture) == amd64 && $(nproc) -le 4 ]]
grep -qx 'VERSION_CODENAME=noble' /etc/os-release
[[ $RUNNER_TEMP == /* && $RUNNER_TEMP != *[[:space:]]* && -d $RUNNER_TEMP && -f $GITHUB_PATH ]]
here=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
bootstrap=$here/../current-build/bootstrap.py
[[ -f $bootstrap && ! -L $bootstrap ]]
tools=$RUNNER_TEMP/tg3576-tools
mkdir -- "$tools"
mkdir -- "$tools"/{bin,swift,home}
cd "$tools"
date +%s > start
printf 'epoch\tfree_bytes\n' > space.tsv
space() {
  local free
  free=$(df -B1 --output=avail . | tail -1)
  printf '%s\t%s\n' "$(date +%s)" "$free" >> space.tsv
  (( free > 1073741824 )) || { echo 'Less than 1 GiB reserve' >&2; exit 75; }
}
space
for tool in swift swiftc rustup git curl sha256sum docker timeout python3; do command -v "$tool"; done
swift --version | tee swift.txt
grep -Eq 'Swift version 6\.4\.3([[:space:]]|$)' swift.txt
swiftc --version | grep -E 'Swift version 6\.4\.3([[:space:]]|$)'
/usr/bin/python3 -I -B -c 'import sys; sys.exit(sys.version_info[:2] != (3, 12))'

# Same signed Ubuntu suites used by the Sway control, no other package feeds.
cat > ubuntu.list <<'SOURCES'
deb [arch=amd64 signed-by=/usr/share/keyrings/ubuntu-archive-keyring.gpg] https://archive.ubuntu.com/ubuntu noble main universe
deb [arch=amd64 signed-by=/usr/share/keyrings/ubuntu-archive-keyring.gpg] https://archive.ubuntu.com/ubuntu noble-updates main universe
deb [arch=amd64 signed-by=/usr/share/keyrings/ubuntu-archive-keyring.gpg] https://security.ubuntu.com/ubuntu noble-security main universe
SOURCES
need=(ca-certificates curl git python3 clang-18 lld-18 llvm-18 cmake ninja-build meson nasm
      gperf make perl pkg-config gcc g++ binutils libc-bin libasound2-dev libpulse-dev
      libpipewire-0.3-dev libglib2.0-dev libgbm-dev libdrm-dev libegl-dev libgl-dev zlib1g-dev
      libx11-dev libxcomposite-dev libxdamage-dev libxext-dev libxfixes-dev libxrandr-dev
      libxtst-dev libfontconfig-dev libfreetype-dev libxkbcommon-dev libxkbcommon-x11-dev
      libxcb1-dev libx11-xcb-dev libxcb-randr0-dev libxcb-xfixes0-dev libwayland-dev
      libwebkit2gtk-4.1-dev)
apt=(/usr/bin/apt-get -q -o "Dir::Etc::sourcelist=$tools/ubuntu.list" -o Dir::Etc::sourceparts=-
     -o APT::Get::List-Cleanup=false -o Acquire::Retries=2 -o Acquire::https::Timeout=40
     -o DPkg::Lock::Timeout=60 -o APT::Get::AllowUnauthenticated=false)
sudo -n "${apt[@]}" update --error-on=any
sudo -n "${apt[@]}" -s --no-install-recommends --no-remove install "${need[@]}" > apt-plan.txt
space
sudo -n /usr/bin/env DEBIAN_FRONTEND=noninteractive "${apt[@]}" -y --no-install-recommends --no-remove install "${need[@]}"
dpkg-query -W -f='${binary:Package}\t${Version}\n' "${need[@]}" > packages.tsv
for tool in objcopy strip readelf ldd; do command -v "$tool"; done
pkg-config --exists --print-errors wayland-client x11-xcb xcb-randr xcb-xfixes
space

clean_git() {
  env -i PATH=/usr/bin:/bin HOME="$tools/home" LANG=C.UTF-8 \
    GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null GIT_TERMINAL_PROMPT=0 GIT_ALLOW_PROTOCOL=https \
    /usr/bin/timeout -k 5s 100s /usr/bin/git -c http.followRedirects=false "$@" </dev/null
}
get_commit() {
  local folder=$1 repo=$2 revision=$3 attempt
  printf 'Fetching %s at %s\n' "$repo" "$revision"
  clean_git init --quiet --template= "$folder"
  for attempt in 1 2 3; do
    if clean_git -C "$folder" fetch --quiet --no-recurse-submodules --no-tags --depth=1 \
        "https://github.com/$repo.git" "$revision"; then
      [[ $(clean_git -C "$folder" rev-parse --verify 'FETCH_HEAD^{commit}') == "$revision" ]] || return 1
      return 0
    fi
    if [[ $attempt != 3 ]]; then sleep 3; fi
  done
  return 1
}
if ! command -v plutil >/dev/null; then
  rev=8ddfb630bbb581f71fba5960a821dbbd9215a70e
  get_commit src-swift swiftlang/swift-corelibs-foundation "$rev"
  while read -r blob file; do
    clean_git -C src-swift cat-file blob "$rev:Sources/plutil/$file" > "swift/$file"
    [[ $(clean_git hash-object --no-filters "swift/$file") == "$blob" ]]
  done <<'BLOBS'
46512ae4381e388816191b5521fdfd3ed1e85891 PLUContext.swift
f245b77f92163353f1cd42232cb0440024eabc2a PLUContext_Arguments.swift
fa97156fbe19ef397f8addd538107f65addd0703 PLUContext_KeyPaths.swift
ce2b48b2c66b9976dbbd498dfa323b56e227c326 PLULiteralOutput.swift
9ee9d7a1eb08ca47e6b18367102d7e90074d7c13 main.swift
BLOBS
  timeout -k 10s 180s swiftc -module-name plutil swift/*.swift -o bin/plutil
  export PATH="$tools/bin:$PATH"
fi
/usr/bin/python3 -I -B -c 'import pathlib,plistlib; pathlib.Path("probe.plist").write_bytes(plistlib.dumps({"a":"Тест"}))'
plutil -convert binary1 -o binary.plist probe.plist
/usr/bin/python3 -I -B -c 'import pathlib,plistlib,sys; b=pathlib.Path("binary.plist").read_bytes(); sys.exit(not (b.startswith(b"bplist00") and plistlib.loads(b)=={"a":"Тест"}))'
rev=4b9cc29664f178cf380ccfe7f98405d38dffda3c
get_commit src-wtype atx/wtype "$rev"
clean_git -C src-wtype cat-file blob "$rev:protocol/virtual-keyboard-unstable-v1.xml" > virtual.xml
echo '7ad7870003ecd592cae47dc19d277a609b7f18fd7b7be012623cf3225a7294f5  virtual.xml' | sha256sum --strict -c -
chmod 644 virtual.xml
printf '%s\n' 'Checking Linux build environment'
timeout -k 10s 120s /usr/bin/python3 -I -B "$bootstrap" "$tools/preflight" --mode preflight
space
printf '%s\n' "$tools/bin" >> "$GITHUB_PATH"
date +%s > ready
printf 'Prepared %s\n' "$tools"
