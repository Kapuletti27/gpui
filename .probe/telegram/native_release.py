"""Verify the physical release path with the real Wayland dispatcher before building the app."""
import hashlib
import os
from pathlib import Path
import subprocess as sp
import sys
import tempfile

BASE = "b0459f8e71d4158a9f16756f32743f3c06c06c99"
CLIENT = "crates/gpui_platform_linux/src/linux/wayland/client.rs"
PATCHES = Path(__file__).resolve().parent / "app-pin"
TEST = "a_key_released_as_a_modifier_stops_repeating"
SUITE = "linux::wayland::client::tests::"


def check(value, reason):
    if not value:
        sys.exit(reason)


def verify(work):
    src = work / "source"
    src.mkdir()
    home = work / "home"
    home.mkdir()
    env = dict(PATH=os.environ["PATH"], HOME=str(home), LANG="C.UTF-8", CI="true",
               RUSTUP_HOME=str(work / "rustup"), CARGO_HOME=str(work / "cargo"),
               CARGO_TARGET_DIR=str(work / "target"), RUSTUP_TOOLCHAIN="1.100.0",
               CARGO_PROFILE_TEST_DEBUG="0", CARGO_PROFILE_DEV_DEBUG="0", CARGO_INCREMENTAL="0",
               CARGO_BUILD_JOBS="4", GIT_TERMINAL_PROMPT="0", CARGO_TERM_COLOR="never")

    def run(*args, timeout=200):
        return sp.run(args, cwd=src, env=env, stdin=sp.DEVNULL, stdout=sp.PIPE,
                      timeout=timeout, check=True).stdout.decode().strip()

    run("git", "init", "--quiet", "--template=")
    run("git", "-c", "http.followRedirects=false", "fetch", "--quiet", "--no-tags", "--depth=1",
        "https://github.com/TelegramMessenger/gpui.git", BASE)
    check(run("git", "rev-parse", "FETCH_HEAD") == BASE, "wrong checkout")
    run("git", "checkout", "--quiet", "--detach", BASE)
    check(run("git", "hash-object", CLIENT) == "901cf43fde3fd4c097a603a7202f68f0e5d1fe53", "client changed")
    run("rustup", "toolchain", "install", env["RUSTUP_TOOLCHAIN"], "--profile", "minimal",
        "--no-self-update", timeout=300)
    check(run("rustc", "--version").startswith("rustc 1.100.0 "), "wrong Rust")

    def apply(path, digest, expected):
        patch = PATCHES / path
        check(hashlib.sha256(patch.read_bytes()).hexdigest() == digest, "patch digest mismatch")
        run("git", "apply", "--index", "--check", "--whitespace=error-all", patch)
        run("git", "apply", "--index", "--whitespace=error-all", patch)
        run("git", "diff", "--cached", "--check")
        check(run("git", "diff", "--cached", "--name-only") == CLIENT and
              run("git", "hash-object", CLIENT) == expected, "unexpected delta")

    def exact(name, control=False):
        cmd = ["cargo", "test", "--locked", "-p", "gpui_platform_linux", "--lib", "--no-default-features",
               "--features", "wayland", SUITE + name, "--", "--exact", "--color", "never", "--test-threads=1"]
        proc = sp.run(cmd, cwd=src, env=env, stdin=sp.DEVNULL, stdout=sp.PIPE, stderr=sp.STDOUT, timeout=1800)
        lines = proc.stdout.decode(errors="replace").splitlines()
        print("\n".join(lines[-28:]), flush=True)
        status = "FAILED" if control else "ok"
        check(proc.returncode == (101 if control else 0) and
              f"test {SUITE}{name} ... {status}" in lines, "wrong test or outcome")
        if control:
            check(any(s.strip() == "left: Some(40ms)" for s in lines) and
                  any(s.strip() == "right: None" for s in lines), "wrong failure")

    apply("physical-release-test.patch", "264973c9c7a4ad56d83588ba656b1913a91f0e86f21a4c45d4b748f4df992cab", "f0ae2c41e84bd252062154cb44f8a396b16ea039")
    exact(TEST, control=True)
    # The app uses the identical production hunk. No test code goes into its library.
    apply("wayland-repeat-b0459f8e.patch", "03d3a6cb7231dc3d8938393f52c886d5a3350a6060fe60866f19a84eec562b4d", "6e9e513970bf9bbb74d515cf7dd9b0f42b812820")
    for name in (TEST, "a_release_has_the_key_name_of_its_press", "held_key_uses_the_current_repeat_rate_until_disabled",
                 "keys_the_compositor_repeats_are_held", "client_key_repeat_uses_modifiers_after_shift_release",
                 "a_new_keymap_keeps_the_modifiers_and_the_layout", "modifiers_are_released_when_the_keyboard_leaves"):
        exact(name)
    run("git", "diff", "--exit-code")
    print("Stock repeat remained active. All seven patched dispatcher checks passed.")


if __name__ == "__main__":
    check(sys.platform == "linux" and os.getuid() == os.geteuid() != 0 and sys.flags.isolated
          and os.getenv("GITHUB_REPOSITORY") == "Kapuletti27/gpui" and os.getenv("GITHUB_ACTOR") == "Kapuletti27"
          and os.getenv("GITHUB_REF") == "refs/heads/verify/wayland-7ec90f09-dual-28"
          and os.getenv("RUNNER_ENVIRONMENT") == "github-hosted" and os.getenv("REPOSITORY_PRIVATE") == "false",
          "requires the disposable public fork runner")
    with tempfile.TemporaryDirectory(dir=os.environ["RUNNER_TEMP"], prefix="release-") as tmp:
        verify(Path(tmp))
