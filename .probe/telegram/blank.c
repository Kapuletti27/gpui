// Put a blank surface on the disposable compositor and verify keyboard startup.
// Only a socket passed by the parent is accepted. No physical input is used.
#define _GNU_SOURCE
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <unistd.h>
#include <wayland-client.h>
#include "xdg.h"

static struct wl_seat *seat;
static struct wl_compositor *compositor;
static struct wl_shm *shm;
static struct xdg_wm_base *shell;
static struct wl_surface *surface;
static struct wl_buffer *buffer;
static int configured, seen, order;

static void bind_global(void *data, struct wl_registry *r, uint32_t name, const char *iface, uint32_t version) {
    if (!strcmp(iface, "wl_seat")) {
        if (seat || version < 5) exit(11);
        seat = wl_registry_bind(r, name, &wl_seat_interface, 5);
    } else if (!strcmp(iface, "wl_shm")) {
        shm = wl_registry_bind(r, name, &wl_shm_interface, 1);
    } else if (!strcmp(iface, "wl_compositor")) {
        compositor = wl_registry_bind(r, name, &wl_compositor_interface, 1);
    } else if (!strcmp(iface, "xdg_wm_base")) {
        shell = wl_registry_bind(r, name, &xdg_wm_base_interface, 1);
    }
}
static void removed(void *d, struct wl_registry *r, uint32_t n) {}
static void ping(void *d, struct xdg_wm_base *base, uint32_t serial) {
    xdg_wm_base_pong(base, serial);
}
static void configure(void *d, struct xdg_surface *xdg, uint32_t serial) {
    xdg_surface_ack_configure(xdg, serial);
    wl_surface_attach(surface, buffer, 0, 0);
    wl_surface_damage(surface, 0, 0, 128, 64);
    wl_surface_commit(surface);
    configured = 1;
}
static void resize(void *d, struct xdg_toplevel *t, int32_t w, int32_t h, struct wl_array *states) {}
static void closed(void *d, struct xdg_toplevel *t) { exit(12); }

static void record(int mask, int code) {
    if (seen & mask) {
        if (mask == 8) return;
        exit(22 + code);
    }
    seen |= mask;
    order = order * 10 + code;
}
static void map(void *d, struct wl_keyboard *k, uint32_t format, int fd, uint32_t size) {
    if (format != WL_KEYBOARD_KEYMAP_FORMAT_XKB_V1 || fd < 0 || !size) exit(13);
    close(fd);
    record(1, 1);
}
static void enter(void *d, struct wl_keyboard *k, uint32_t s, struct wl_surface *w, struct wl_array *keys) {
    if (!surface || surface != w || !keys || keys->size) exit(14);
    record(2, 2);
}
static void leave(void *d, struct wl_keyboard *k, uint32_t s, struct wl_surface *w) { exit(15); }
static void key(void *d, struct wl_keyboard *k, uint32_t s, uint32_t t, uint32_t code, uint32_t state) { exit(16); }
static void mods(void *d, struct wl_keyboard *k, uint32_t s, uint32_t a, uint32_t b, uint32_t c, uint32_t g) {
    if (a || b || c || g) exit(17);
    record(8, 4);
}
static void repeat(void *d, struct wl_keyboard *k, int32_t rate, int32_t delay) {
    if (rate != 10 || delay != 300) exit(18);
    record(4, 3);
}

int main(int argc, char **argv) {
    alarm(8);
    if (argc != 4 || getenv("DISPLAY") || getenv("WAYLAND_DISPLAY") || getenv("WAYLAND_SOCKET")) return 2;
    int fd = atoi(argv[1]), uid = getuid(), separate = atoi(argv[3]);
    struct ucred peer;
    socklen_t len = sizeof peer;
    if (fd < 3 || uid != 65033 || getsockopt(fd, SOL_SOCKET, SO_PEERCRED, &peer, &len) ||
        peer.pid != atoi(argv[2]) || peer.uid != uid) return 3;
    struct wl_display *display = wl_display_connect_to_fd(fd);
    if (!display) return 4;
    struct wl_event_queue *q = separate ? wl_display_create_queue(display) : NULL;
    if (separate && !q) return 5;
    struct wl_registry *registry = wl_display_get_registry(display);
    if (q) wl_proxy_set_queue((struct wl_proxy *)registry, q);
    const struct wl_registry_listener globals = { bind_global, removed };
    wl_registry_add_listener(registry, &globals, NULL);
    if ((q ? wl_display_roundtrip_queue(display, q) : wl_display_roundtrip(display)) < 0 ||
        !seat || !compositor || !shell || !shm) return 6;
    const struct wl_keyboard_listener events = { map, enter, leave, key, mods, repeat };
    struct wl_keyboard *keyboard = wl_seat_get_keyboard(seat);
    if (!keyboard || wl_keyboard_add_listener(keyboard, &events, NULL)) return 7;
    const struct xdg_wm_base_listener wm = { ping };
    xdg_wm_base_add_listener(shell, &wm, NULL);
    int mem = memfd_create("blank", MFD_CLOEXEC);
    if (mem < 0 || ftruncate(mem, 128 * 64 * 4)) return 8;
    struct wl_shm_pool *pool = wl_shm_create_pool(shm, mem, 128 * 64 * 4);
    close(mem);
    buffer = wl_shm_pool_create_buffer(pool, 0, 128, 64, 128 * 4, WL_SHM_FORMAT_XRGB8888);
    wl_shm_pool_destroy(pool);
    surface = wl_compositor_create_surface(compositor);
    struct xdg_surface *xdg = xdg_wm_base_get_xdg_surface(shell, surface);
    const struct xdg_surface_listener configure_events = { configure };
    xdg_surface_add_listener(xdg, &configure_events, NULL);
    struct xdg_toplevel *t = xdg_surface_get_toplevel(xdg);
    const struct xdg_toplevel_listener window_events = { .configure = resize, .close = closed };
    xdg_toplevel_add_listener(t, &window_events, NULL);
    wl_surface_commit(surface);
    while (!configured || seen != 15)
        if ((q ? wl_display_dispatch_queue(display, q) : wl_display_dispatch(display)) < 0) return 9;
    if ((q ? wl_display_roundtrip_queue(display, q) : wl_display_roundtrip(display)) < 0) return 10;
    printf("%d\n", order);
    return 0;
}
