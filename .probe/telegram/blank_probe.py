"""Diagnose the trace parser before building a full application. No user input."""
from contextlib import ExitStack
import importlib.util
import os
from pathlib import Path
import re
import socket
import struct
import subprocess as sp
import sys
import tempfile

DIR = Path(__file__).resolve().parent
DRIVER = DIR / 'sample-input' / 'driver.py'
spec = importlib.util.spec_from_file_location('probe_driver', DRIVER)
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)
check = app.check


def build(work):
    env = dict(app.CLEAN, HOME=str(work), TMPDIR=str(work))
    xml = '/usr/share/wayland-protocols/stable/xdg-shell/xdg-shell.xml'
    for op, out in [('client-header', 'xdg.h'), ('private-code', 'xdg.c')]:
        sp.run(['/usr/bin/wayland-scanner', op, xml, out], cwd=work, env=env, check=True, timeout=12)
    sp.run(['/usr/bin/cc', '-std=c11', '-Werror=implicit-function-declaration', '-I.',
            str(DIR/'blank.c'), 'xdg.c', '-o', 'blank', '-lwayland-client'],
           cwd=work, env=env, check=True, timeout=18)
    return app.build_keyboard(work, DIR/'virtual.xml')


def classify(buffer):
    # Keep only type, prefix and validation status, never the raw trace.
    expected = {'keymap': (), 'enter': (), 'repeat_info': (10, 300), 'modifiers': (0, 0, 0, 0)}
    kinds, ids, order = [], set(), []
    failed = False
    stripped = 0
    for line in buffer.splitlines(keepends=True):
        try:
            event = app.decode_event(line)
        except (ValueError, app.Invalid):
            failed = True
            if not re.match(rb'^\[ *[0-9]+\.[0-9]{3}\] \{Default Queue\} wl_keyboard#', line):
                kinds.append('rejected')
                continue
            try:
                event = app.decode_event(line.replace(b' {Default Queue} ', b' ', 1))
            except (ValueError, app.Invalid):
                kinds.append('rejected')
                continue
            stripped += 1
        if event is None:
            continue
        obj, name, state = event
        ids.add(obj)
        check(name in expected and expected[name] == state, 'unexpected decoded state')
        check(name not in kinds or name == 'modifiers', 'duplicate startup event')
        if name not in kinds:
            order.append(str(1 + list(expected).index(name)))
        kinds.append(name)
    ok = set(kinds) == app.START and len(ids) == 1
    return ok and not failed, ok, stripped, ''.join(order), kinds


def observe(work, keyboard, separate):
    with ExitStack() as stack:
        root = Path(stack.enter_context(tempfile.TemporaryDirectory(dir='/tmp', prefix='wltest_')))
        observer = sp.Popen([sys.executable, '-I', '-B', str(DRIVER), '--observe-services', '-', str(root)],
                            env=app.CLEAN, cwd=root, stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.DEVNULL, bufsize=0)
        stack.callback(app.close_child, observer)
        vk = app.attach_keyboard(stack, root, observer, keyboard)
        check(observer.stdin.write(b'ready\n') == 6 and app.response(observer, 12) == b'services ready\n',
              'private service startup')
        pid = app.child_pid(observer, '/usr/bin/sway')
        display, = [p for p in root.glob('wayland-*') if p.is_socket()]
        check(display.resolve(strict=True) == display and display.stat().st_uid == os.getuid(), 'not private')
        with socket.socket(socket.AF_UNIX) as sock:
            sock.connect(str(display))
            peer = struct.unpack('3i', sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
            check(peer[:2] == (pid, os.getuid()), 'wrong compositor')
            fd = sock.fileno()
            res = sp.run([str(work/'blank'), str(fd), str(pid), str(separate)], cwd=work, pass_fds=(fd,),
                         env=dict(app.CLEAN, HOME=str(work), WAYLAND_DEBUG='client'), stdin=sp.DEVNULL,
                         stdout=sp.PIPE, stderr=sp.PIPE, timeout=12)
        print('private_queue', separate, 'client_exit', res.returncode, flush=True)
        plain, named, n, order, kinds = classify(res.stderr)
        print('callbacks', ','.join(kinds[:12]), 'current_parser', int(plain), 'named_queue_parser',
              int(named), 'named_count', n, flush=True)
        check(res.returncode == 0 and re.fullmatch(rb'[1-4]{4}\n', res.stdout) and
              sorted(res.stdout[:4]) == list(b'1234'), 'the blank client did not validate its own events')
        check(named and order.encode() + b'\n' == res.stdout, 'client and parser differ')
        # No command was sent to the keyboard. Check its EOF exit in both sessions.
        vk.stdin.close()
        check(vk.wait(timeout=5) == 4, 'unexpected keyboard state')
        observer.stdin.close()
        check(observer.wait(timeout=10) == 0, 'observer failed')


def main():
    check(sys.platform == 'linux' and sys.flags.isolated and os.getuid() == os.geteuid() == 65033,
          'need private runner uid')
    check(Path('/.dockerenv').exists() and set(os.environ) <= {*app.CLEAN, 'LC_ALL', 'LC_CTYPE'}
          and os.environ.get('CI') == 'true' and all(n == 'lo' for _, n in socket.if_nameindex()), 'offline only')
    os.umask(0o077)
    sp.run(['/usr/bin/dpkg-query', '-W', 'libwayland-client0', 'sway', 'wayland-protocols'], check=True)
    with tempfile.TemporaryDirectory(dir='/tmp', prefix='blank_') as tmp:
        keyboard = build(Path(tmp))
        for separate in (1, 0):
            observe(Path(tmp), keyboard, separate)


if __name__ == '__main__':
    main()
