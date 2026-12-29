// The launcher passes a connected socket for its own headless Sway. No
// wl_display_connect(NULL), ambient display, global input device or key list.
#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>
#include <wayland-client.h>
#include <xkbcommon/xkbcommon.h>
#include <xkbcommon/xkbcommon-keysyms.h>
#include "virtual.h"

static struct wl_seat *seat;
static struct zwp_virtual_keyboard_manager_v1 *manager;

static void global(void *data, struct wl_registry *r, uint32_t name, const char *type, uint32_t version) {
    if (!strcmp(type, "wl_seat")) {
        if (seat) exit(2);
        seat = wl_registry_bind(r, name, &wl_seat_interface, 1);
    } else if (!strcmp(type, "zwp_virtual_keyboard_manager_v1")) {
        manager = wl_registry_bind(r, name, &zwp_virtual_keyboard_manager_v1_interface, 1);
    }
}

static void removed(void *data, struct wl_registry *r, uint32_t name) {}

int main(int argc, char **argv) {
    if (argc != 3 || getenv("WAYLAND_DISPLAY") || getenv("DISPLAY") || getenv("WAYLAND_SOCKET")) return 2;
    const int fd = atoi(argv[1]);
    struct ucred peer;
    socklen_t len = sizeof peer;
    if (fd < 3 || getsockopt(fd, SOL_SOCKET, SO_PEERCRED, &peer, &len) ||
        peer.pid != atoi(argv[2]) || peer.uid != getuid()) return 2;

    struct wl_display *display = wl_display_connect_to_fd(fd);
    if (!display) return 2;
    struct wl_registry *registry = wl_display_get_registry(display);
    const struct wl_registry_listener listener = { global, removed };
    wl_registry_add_listener(registry, &listener, NULL);
    if (wl_display_roundtrip(display) < 0 || !seat || !manager) return 2;

    struct xkb_context *ctx = xkb_context_new(XKB_CONTEXT_NO_FLAGS);
    const struct xkb_rule_names names = { .layout = "us,de", .variant = ",neo", .options = "" };
    struct xkb_keymap *map = ctx ? xkb_keymap_new_from_names(ctx, &names, XKB_KEYMAP_COMPILE_NO_FLAGS) : NULL;
    struct xkb_state *state = map ? xkb_state_new(map) : NULL;
    if (!state || xkb_keymap_key_by_name(map, "BKSL") != 51 || !xkb_keymap_key_repeats(map, 51) ||
        xkb_state_key_get_one_sym(state, 51) != XKB_KEY_backslash) return 3;
    xkb_state_update_mask(state, 0, 0, 0, 0, 0, 1);
    if (xkb_state_key_get_one_sym(state, 51) != XKB_KEY_ISO_Level3_Shift) return 3;
    char *text = xkb_keymap_get_as_string(map, XKB_KEYMAP_FORMAT_TEXT_V1);
    if (!text) return 3;
    const size_t size = strlen(text) + 1;
    const int mem = memfd_create("gpui-neo", MFD_CLOEXEC);
    if (mem < 0 || write(mem, text, size) != (ssize_t)size) return 3;
    struct zwp_virtual_keyboard_v1 *vk = zwp_virtual_keyboard_manager_v1_create_virtual_keyboard(manager, seat);
    zwp_virtual_keyboard_v1_keymap(vk, WL_KEYBOARD_KEYMAP_FORMAT_XKB_V1, mem, size);
    close(mem);
    free(text);
    xkb_state_unref(state);
    xkb_keymap_unref(map);
    xkb_context_unref(ctx);
    if (wl_display_roundtrip(display) < 0) return 4;
    puts("mapped");
    fflush(stdout);

    // The controller advances one step at a time, waiting for the compositor.
    for (int i = 0; i < 6; ++i) {
        if (getchar() != '\n') return 4;
        if (i == 1 || i == 3) {
            zwp_virtual_keyboard_v1_modifiers(vk, 0, 0, 0, i == 1);
        } else {
            struct timespec now;
            if (clock_gettime(CLOCK_MONOTONIC, &now)) return 4;
            uint32_t ms = (uint32_t)(now.tv_sec * 1000ULL + now.tv_nsec / 1000000);
            zwp_virtual_keyboard_v1_key(vk, ms, 43, i == 0 || i == 4);
        }
        if (wl_display_roundtrip(display) < 0) return 4;
        if (printf("sent %d\n", i + 1) < 0 || fflush(stdout) != 0) return 4;
    }
    getchar(); // Do not disconnect the keyboard during the quiet interval.
    zwp_virtual_keyboard_v1_destroy(vk);
    wl_display_disconnect(display);
    return 0;
}
