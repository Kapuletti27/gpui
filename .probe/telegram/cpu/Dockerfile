# Build ahead of the offline test with a reviewed Ubuntu 24.04 amd64 digest.
# No build context, host credentials or application data are needed.
ARG UBUNTU
FROM ${UBUNTU}
RUN test "$(. /etc/os-release && echo "$ID:$VERSION_ID")" = ubuntu:24.04 \
    && test "$(dpkg --print-architecture)" = amd64 \
    && apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        python3 sway grim dbus-bin dbus-daemon dbus-session-bus-common openbox xvfb xauth x11-utils xdotool \
        imagemagick xfonts-base xkb-data libxkbcommon0 libxkbcommon-x11-0 libxcb1 libxcb-xkb1 \
        libx11-xcb1 libxcb-randr0 libxcb-xfixes0 libxfixes3 libpulse0 libglib2.0-0t64 libfontconfig1 \
        fonts-dejavu-core fontconfig libasound2t64 libstdc++6 libvulkan1 libegl1 libgl1 \
    && dbus-uuidgen --ensure \
    && groupadd --gid 65033 sample \
    && useradd --no-create-home --home-dir /tmp --uid 65033 --gid 65033 \
        --shell /usr/sbin/nologin sample \
    && mkdir -p /app /probe \
    && for app in python3 sway swaymsg grim Xvfb xvfb-run dbus-run-session xauth openbox import xmessage xdotool xwininfo xprop; do command -v "$app" || exit 1; done \
    && apt-get clean
USER 65033:65033
WORKDIR /tmp
