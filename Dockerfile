# syntax=docker/dockerfile:1.7
#
# Hermes Agent on Render's FREE plan: proof of concept.
#
# Extends the upstream NousResearch/hermes-agent image (s6-overlay based,
# v1.0+) with:
#   - The render-oss/skills bundle, pinned at a commit, plus a local
#     `render-on-hermes` overlay skill
#   - A cont-init step that restores /opt/data from S3-compatible storage
#     (the free plan has no persistent disk)
#   - A cont-init step that patches config.yaml from env vars on every boot
#     (Render MCP server, skill dirs, Webapp on $PORT, low-memory knobs)
#   - An s6 sidecar service that backs /opt/data up to S3 on an interval
#     and on shutdown, and optionally pings the public URL so the free
#     instance doesn't spin down after 15 idle minutes
#
# See README.md for the measured memory numbers. Stock Hermes sits close to
# the 512 MB free-plan limit, so this image is best effort, not production.
#
# Pin the upstream tag here. Bump and redeploy to upgrade Hermes (Dependabot
# opens a PR when a new tag is published).
FROM docker.io/nousresearch/hermes-agent:v1.0.1

# s6-overlay's /init must start as root; it drops to the `hermes` user for
# every service itself.
# hadolint ignore=DL3002
USER root
SHELL ["/bin/bash", "-o", "pipefail", "-c"]

# Render skill bundle from github.com/render-oss/skills at a pinned commit.
# Exposed via skills.external_dirs at boot, so Hermes' own skills-sync flow
# never touches these files. Bump RENDER_SKILLS_REF to upgrade.
ARG RENDER_SKILLS_REPO=render-oss/skills
ARG RENDER_SKILLS_REF=1b8496570748203351f628b2ae738805ac2c23d5
RUN set -eu; \
    tmp="$(mktemp -d)"; \
    url="https://codeload.github.com/${RENDER_SKILLS_REPO}/tar.gz/${RENDER_SKILLS_REF}"; \
    curl -fsSL --retry 3 -o "${tmp}/skills.tar.gz" "${url}"; \
    tar -xzf "${tmp}/skills.tar.gz" -C "${tmp}"; \
    extracted="$(find "${tmp}" -maxdepth 2 -type d -name 'skills' | head -n 1)"; \
    test -n "${extracted}" || { echo "could not find skills/ in tarball" >&2; exit 1; }; \
    install -d -m 0755 /opt/render-tools/skills-upstream; \
    cp -a "${extracted}/." /opt/render-tools/skills-upstream/; \
    rm -rf "${tmp}"; \
    echo "${RENDER_SKILLS_REPO}@${RENDER_SKILLS_REF}" > /opt/render-tools/skills-upstream/.source; \
    chmod -R a+rX,go-w /opt/render-tools

# Local overlay skill. Listed first in skills.external_dirs so it wins on
# a name collision with the upstream bundle.
COPY skills/ /opt/render-tools/skills-local/

# Boot + sidecar scripts. Root-owned and read-only to the runtime user, like
# the rest of the image outside /opt/data.
COPY scripts/patch-config.py scripts/state-sync.py scripts/sidecar.sh /opt/render-tools/
COPY rootfs/ /
RUN chmod 0755 /opt/render-tools/patch-config.py /opt/render-tools/state-sync.py \
        /opt/render-tools/sidecar.sh \
        /etc/cont-init.d/016-render-restore /etc/cont-init.d/017-render-config \
        /etc/s6-overlay/s6-rc.d/render-sidecar/run \
 && chmod -R a+rX,go-w /opt/render-tools

# Low-memory defaults for the 512 MB free instance:
#   - One glibc malloc arena instead of the upstream default of 4. This keeps
#     the gateway's heap from fragmenting across arenas, at a small CPU cost.
#   - Start the supervised gateway from the boot reconciler on a fresh disk
#     (the free plan always boots on a fresh disk) instead of from the CMD,
#     so two gateway processes never overlap during boot. With the stock
#     `gateway run` CMD the reconciler's gateway and the CMD's `--replace`
#     gateway briefly coexist, which OOM-killed one of them in local tests.
#   - No automatic installs. On a fresh home (every boot without S3 state)
#     upstream's 01-hermes-setup launches a detached installer for the plugin
#     catalog's default plugins, a ~175 MB Python process plus a git clone
#     running next to the ~310 MB gateway. It got the gateway OOM-killed in
#     every uncapped-CPU test. It starts before our config patch can set
#     security.allow_lazy_installs, so it has to be the env var, which the
#     installer checks first. Explicit `hermes plugins install` still works.
#   - Give s6 enough time on shutdown for the sidecar's final backup. Render
#     sends SIGTERM and waits 30 s by default before SIGKILL.
ENV MALLOC_ARENA_MAX=1 \
    HERMES_GATEWAY_BOOTSTRAP_STATE=running \
    HERMES_DISABLE_LAZY_INSTALLS=1 \
    S6_KILL_GRACETIME=25000

# The image's ENTRYPOINT (s6-overlay /init via entrypoint-dispatch.sh) is
# kept. The CMD is only a heartbeat: the gateway itself runs as the
# supervised `gateway-default` s6 slot started by the boot reconciler.
CMD ["sleep", "infinity"]
