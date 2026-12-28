# Build ahead of the offline test with a reviewed Ubuntu 24.04 amd64 digest.
# No build context, host credentials or application data are needed.
ARG UBUNTU
FROM ${UBUNTU}
RUN test "$(. /etc/os-release && echo "$ID:$VERSION_ID")" = ubuntu:24.04 \
    && test "$(dpkg --print-architecture)" = amd64 \
    && apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
        python3 python3-gi gir1.2-atspi-2.0 at-spi2-core dbus-bin dbus-daemon dbus-session-bus-common \
        sway grim xkb-data gcc libc6-dev libwayland-bin libwayland-dev wayland-protocols libxkbcommon-dev \
        fonts-dejavu-core fontconfig libasound2t64 libstdc++6 libvulkan1 mesa-vulkan-drivers \
    && dbus-uuidgen --ensure \
    && groupadd --gid 65033 sample \
    && useradd --no-create-home --home-dir /tmp --uid 65033 --gid 65033 \
        --shell /usr/sbin/nologin sample \
    && mkdir -p /app /probe/sample-input /probe/sway-final/.probe/wayland-sway \
    && test -x /usr/bin/sway && test -x /usr/bin/cc && test -x /usr/bin/wayland-scanner \
    && apt-get clean
USER 65033:65033
WORKDIR /tmp
