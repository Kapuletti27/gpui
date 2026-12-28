"""Two keyboard subscriptions on one Sway surface. Only the fixed offline test keyboard."""
from contextlib import ExitStack
import importlib.util
import os
import re
from pathlib import Path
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
    xml = '/usr/share/wayland-protocols/unstable/text-input/text-input-unstable-v3.xml'
    for op, out in [('client-header', 'text.h'), ('private-code', 'text.c')]:
        sp.run(['/usr/bin/wayland-scanner', op, xml, out], cwd=work, env=env, check=True, timeout=12)
    sp.run(['/usr/bin/cc', '-std=c11', '-Werror=implicit-function-declaration', '-I.',
            str(DIR/'dual.c'), 'xdg.c', 'text.c', '-o', 'dual', '-lwayland-client'],
           cwd=work, env=env, check=True, timeout=18)
    return app.build_keyboard(work, DIR/'virtual.xml')


def observe(work, keyboard, separate):
    with ExitStack() as stack:
        root = Path(stack.enter_context(tempfile.TemporaryDirectory(dir='/tmp', prefix='wltest_')))
        observer = sp.Popen([sys.executable, '-I', '-B', str(DRIVER), '--observe-services', '-', str(root)],
                            env=app.CLEAN, cwd=root, stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.PIPE, bufsize=0)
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
            view = sp.Popen([str(work/'dual'), str(fd), str(pid), str(separate)], cwd=work,
                            pass_fds=(fd,), env=dict(app.CLEAN, HOME=str(work), WAYLAND_DEBUG='client'),
                            stdin=sp.PIPE, stdout=sp.PIPE, stderr=sp.PIPE, bufsize=0)
        stack.callback(app.close_child, view)
        trace = app.ClientTrace(view)
        phase = 0
        try:
            initial = re.fullmatch(rb'initial ([0-9]|1[0-5])\n', app.response(view, 10))
            check(initial is not None, 'test surface did not initialize')
            print('observer_first', separate, 'early_mask', int(initial[1]), flush=True)
            phase = 1
            trace.expect_keyboard()
            for event in [('key', (43, 1)), ('modifiers', (0, 0, 0, 1)),
                          ('key', (43, 0)), ('modifiers', (0, 0, 0, 0)),
                          ('key', (43, 1)), ('key', (43, 0))]:
                phase += 1
                trace.step(vk, event)
            phase = 8
            check(app.response(view, 5) == b'complete\n', 'callback sequence incomplete')
            trace.quiet()
            check(trace.route.auxiliary_seen and len(trace.route.seats) == 2, 'need a second keyboard')
            check(trace.device == trace.route.main and not trace.seeded.is_set(), 'unexpected source')
        except app.Invalid as exc:
            try:
                status = view.wait(timeout=0.25)
            except sp.TimeoutExpired:
                status = 256
            print('failed_phase', phase, 'trace_code', app.readiness_exit(trace, exc),
                  'child_exit', status, 'parse_code', trace.faults[0] if trace.faults else 0,
                  'bindings', len(trace.route.seats), 'primary', int(trace.route.main is not None), flush=True)
            raise SystemExit(1) from None
        view.stdin.close()
        check(view.wait(timeout=5) == 0, 'surface exit')
        vk.stdin.close()
        check(vk.wait(timeout=5) == 0, 'test keyboard exit')
        observer.stdin.close()
        check(observer.wait(timeout=10) == 0, 'observer failed')
        print('observer_first', separate, 'subscriptions 2, startup 4/4, steps 6/6', flush=True)


def main():
    check(sys.platform == 'linux' and sys.flags.isolated and os.getuid() == os.geteuid() == 65033,
          'need private runner uid')
    check(Path('/.dockerenv').exists() and set(os.environ) <= {*app.CLEAN, 'LC_ALL', 'LC_CTYPE'}
          and os.environ.get('CI') == 'true' and all(n == 'lo' for _, n in socket.if_nameindex()), 'offline only')
    os.umask(0o077)
    sp.run(['/usr/bin/dpkg-query', '-W', 'libwayland-client0', 'sway', 'wayland-protocols'], check=True)
    with tempfile.TemporaryDirectory(dir='/tmp', prefix='dual_') as tmp:
        keyboard = build(Path(tmp))
        for separate in (1, 0):
            observe(Path(tmp), keyboard, separate)


if __name__ == '__main__':
    main()
