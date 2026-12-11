# Contributing

Thanks for helping out! This is a small proof of concept. Its goal is to keep [Hermes Agent](https://github.com/NousResearch/hermes-agent) running on Render's free plan (512 MB RAM, 0.1 CPU, no disk). Most useful contributions are:

- **Reports from real Render deploys.** Did it boot? How long did it take? Did it OOM? Did the keep-alive work? Did sign-in work behind Render's proxy? The README's [Known gaps](README.md#known-gaps) lists what's unverified.
- **Memory or boot-time savings** that keep stock Hermes behavior intact.
- **Fixes to the backup/restore sidecar** and its safety rules.
- **Hermes version bumps**, with the smoke test passing under the 512 MB cap.

Please keep the repo a thin layer over the upstream image. Hermes bugs and features belong in [NousResearch/hermes-agent](https://github.com/NousResearch/hermes-agent/issues). Render platform questions belong with [Render support](https://render.com/docs) or [render-oss/skills](https://github.com/render-oss/skills).

## Development

Requirements: Python 3.12+, Docker or Podman, and [uv](https://docs.astral.sh/uv/) (optional, for running the linters without installing them).

```bash
# Unit tests (stdlib only, no container)
python3 -m unittest discover -s tests -v

# Linters, the same versions CI uses
uvx ruff@0.17.6 check scripts tests dev
uvx ruff@0.17.6 format --check scripts tests dev
uvx --from shellcheck-py shellcheck -s sh scripts/sidecar.sh rootfs/etc/cont-init.d/* rootfs/etc/s6-overlay/s6-rc.d/render-sidecar/run
uvx --from shellcheck-py shellcheck dev/smoke.sh
docker run --rm -i ghcr.io/hadolint/hadolint:v2.15.1 hadolint --failure-threshold info - < Dockerfile
uvx --from check-jsonschema==0.39.0 check-jsonschema --schemafile https://render.com/schema/render.yaml.json render.yaml

# End-to-end smoke test: 512 MB cap, throwaway S3 + mock LLM.
# Takes ~5-10 min; add SMOKE_CPUS=0.1 to mimic the free plan's CPU (much slower).
docker build -t hermes-render-box:smoke .
dev/smoke.sh hermes-render-box:smoke          # or: DOCKER=podman dev/smoke.sh
```

CI runs all of the above on every pull request ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)).

## Pull requests

- Keep changes focused, and explain the *why* in the description.
- If you change memory or boot behavior, include before/after numbers: peak MB, boot time, and the CPU cap you used. `dev/smoke.sh` prints the container's anonymous memory and OOM-kill count.
- Update the README when behavior, env vars, or measurements change.
- New env vars go in [`render.yaml`](render.yaml), [`.env.example`](.env.example), and the README.
- Never commit real keys. The tests and smoke script use obvious placeholders such as `sk-mock`.

By contributing, you agree that your contributions are licensed under the [MIT License](LICENSE). Everyone taking part is expected to follow the [Code of Conduct](CODE_OF_CONDUCT.md).
