<img src="assets/icon.svg" width="64" height="64" alt="">

# hermes-render-box

[![CI](https://github.com/grikomsn/hermes-render-box/actions/workflows/ci.yml/badge.svg)](https://github.com/grikomsn/hermes-render-box/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)

**Proof of concept:** [Hermes Agent](https://github.com/NousResearch/hermes-agent) on Render's **free** plan, adapted from Render's [`hermes-render`](https://github.com/render-examples/hermes-render) template (which needs the $25/month `standard` plan).

It keeps what made the original useful:

- The [Render MCP server](https://render.com/docs/mcp-server) is pre-registered, so the agent gets `mcp_render_*` tools.
- The [render-oss/skills](https://github.com/render-oss/skills) bundle is pinned at a commit, plus a `render-on-hermes` overlay skill.

It also works around the three things the free plan takes away:

| Free plan limit | What this repo does |
|---|---|
| **512 MB RAM, 0.1 CPU** | Tunes Hermes for low memory and starts exactly one gateway process. It measures ~325–380 MB of non-reclaimable memory, so it fits, but with little headroom. See [Measurements](#measurements). |
| **No persistent disk** | A sidecar zips `/opt/data` to any S3-compatible bucket (Cloudflare R2's free tier works) every 10 min and on shutdown. Boot restores it. |
| **Spins down after 15 idle min** | A keep-alive pings the public URL every 10 min. A cold boot takes ~3.5 min on 0.1 CPU, which is far longer than any request waits. |

It's also updated for Hermes **v1.0.1**. Upstream moved to s6-overlay, and the gateway now serves the Webapp itself with built-in sign-in. That makes the public URL safe to expose with a password, which the original template couldn't do.

> [!WARNING]
> This is a best-effort PoC and has not been deployed to Render yet. Everything below was measured locally in a container capped at 512 MB and 0.1 CPU, using a mock LLM. Real conversations with long contexts, MCP tool output, or the browser tool will push memory higher. Expect occasional OOM restarts. For anything you rely on, use a paid instance with ≥2 GB.

## How it works

```
Render free web service (Docker, 512 MB / 0.1 CPU, no disk)
┌───────────────────────────────────────────────────────────────────┐
│ s6-overlay /init (upstream image)                                 │
│                                                                   │
│ cont-init (boot, in order):                                       │
│   01-hermes-setup         upstream: seed config, sync skills      │
│   016-render-restore      S3 latest.zip → /opt/data               │
│   017-render-config       patch config.yaml from env vars         │
│   02-reconcile-profiles   upstream: start the gateway slot        │
│                                                                   │
│ supervised services:                                              │
│   gateway-default   hermes gateway: Webapp on $PORT (sign-in),    │
│                     API server on 127.0.0.1:8642, Telegram/…,     │
│                     Render MCP over HTTPS                         │
│   render-sidecar    every 10 min: /opt/data → S3 latest.zip       │
│                     every 10 min: GET $RENDER_EXTERNAL_URL/…      │
│                     on SIGTERM: one final backup                  │
│                                                                   │
│ /opt/data   ephemeral; rebuilt from S3 at every boot              │
└───────────────────────────────────────────────────────────────────┘
          │ HTTPS (S3 API, SigV4 via curl)
          ▼
   R2 / B2 / S3 bucket:  hermes/latest.zip, hermes/daily/YYYY-MM-DD.zip
```

What changed from the original template, and why:

| File | Purpose | vs. `hermes-render` |
|---|---|---|
| [`Dockerfile`](Dockerfile) | Extends `nousresearch/hermes-agent:v1.0.1` | Drops the tini entrypoint and the Chat-tab workarounds, which are obsolete on the s6 image. Adds low-memory env vars and `CMD sleep infinity`. The boot reconciler starts the gateway, so the stock `gateway run` CMD and its `--replace` don't start a second one. |
| [`render.yaml`](render.yaml) | Blueprint, `plan: free`, no disk | Generates the Webapp sign-in password and adds the S3 and keep-alive vars. |
| [`scripts/patch-config.py`](scripts/patch-config.py) | Edits `config.yaml` on every boot | Same insert-only MCP and skills entries as the original. Additionally enforces `webapp.*` (on `$PORT` at `$RENDER_EXTERNAL_URL`), `dashboard.trusted_proxies`, and `model.*` from `HERMES_RENDER_*`. It uses `ruamel.yaml` round-trip mode, so comments survive. |
| [`scripts/state-sync.py`](scripts/state-sync.py) | S3 backup and restore | New. Stdlib only, ~16 MB RSS. `hermes backup` would start a second ~200 MB Python process, which doesn't fit. SQLite is copied with `sqlite3.backup()`, so the live WAL-mode `state.db` gets a consistent snapshot. |
| [`scripts/sidecar.sh`](scripts/sidecar.sh) | Backup and keep-alive loop | New |
| [`rootfs/`](rootfs) | s6 cont-init hooks and the sidecar service definition | New |
| [`skills/render-on-hermes`](skills/render-on-hermes/SKILL.md) | Overlay skill | Adds a "Free plan limits" section: no browser tool, no restarts unless asked, no shell. |

## Deploy

[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/grikomsn/hermes-render-box)

1. Click the button, or fork this repo and in Render go to **New → Blueprint** pointed at your fork. Render reads `render.yaml` and prompts for the `sync: false` values. All of them are optional except an LLM key. Leave the rest blank to fill in later.
2. **Set up state persistence** (recommended). Without it, every deploy, restart, or OOM starts from an empty agent.
   - In Cloudflare go to **R2 → Create bucket**, then **Manage R2 API tokens → Create token** with *Object Read & Write* on that bucket.
   - Set `STATE_S3_ENDPOINT=https://<account-id>.r2.cloudflarestorage.com`, plus `STATE_S3_BUCKET`, `STATE_S3_ACCESS_KEY_ID`, and `STATE_S3_SECRET_ACCESS_KEY`. Keep `STATE_S3_REGION=auto`.
   - Any other S3-compatible store works too (B2, S3, Tigris, MinIO). Set `STATE_S3_REGION` to the region it expects.
3. The first deploy builds the image. The upstream base image is ~1.2 GB compressed. Boot then takes **~3.5 minutes** on 0.1 CPU before `/api/status` turns healthy.
4. Open `https://<service>.onrender.com`. Sign in as `admin` with the generated `HERMES_DASHBOARD_BASIC_AUTH_PASSWORD`, found under **Environment** in the Render Dashboard.

Set API keys and tokens as **Render env vars**, not in the Webapp. Webapp edits go to `/opt/data/.env`, which only survives through the S3 backup, and is lost if a crash lands before the next backup. Render env vars always win.

### Talking to the agent

- **Webapp:** the service URL, behind sign-in.
- **Telegram:** set `TELEGRAM_BOT_TOKEN` and `TELEGRAM_ALLOWED_USERS` (your numeric user ID). Hermes long-polls outbound, so this works as long as the keep-alive keeps the instance up.
- **OpenAI-compatible API:** set `API_SERVER_KEY` (16+ characters). It listens on `127.0.0.1:8642` inside the container and is not exposed publicly, because Render routes only one port.

## Measurements

These are local runs of `nousresearch/hermes-agent:v1.0.1` with podman, `--memory=512m --memory-swap=512m`, against a mock OpenAI-compatible LLM ([`dev/mock_llm.py`](dev/mock_llm.py)). "—" means not measured by that run. "Turn" means one chat request in which the model calls the `terminal` tool once and then answers.

| Setup | CPU | Boot to healthy | Idle RSS | Peak | One tool turn | OOM kills |
|---|---|---|---|---|---|---|
| Stock image, stock `gateway run` CMD | 1.0 | ~1–2 min | ~410–435 MB | **512 MB (limit)** | ~6 s | **1** (at boot) |
| Stock + `MALLOC_ARENA_MAX=1` | 0.1 | ~4 min (API only) | ~275 MB right after boot | 443 MB | 91 s | 0 |
| This repo before disabling lazy installs | 0.1 | ~7.7 min | ~400–440 MB | 465 MB (during boot) | 30–50 s | 0 at 0.1 CPU, 1–3 uncapped |
| **This repo** (`dev/smoke.sh`) | 0.1 | **~3.5 min** | **~325–380 MB** anon | — | — | **0** |
| **This repo** (`dev/smoke.sh`, CI runner) | uncapped | **16 s** | ~325–375 MB anon | — | — | **0** |

Takeaways:

- The stock image fails at boot under 512 MB. The boot reconciler's gateway and the CMD's `gateway run --replace` gateway overlap, and one gets OOM-killed. Starting a single gateway fixes it, and so does `MALLOC_ARENA_MAX=1`.
- A second boot-time OOM only shows up with uncapped CPU. On a fresh home (which means every boot without S3), Hermes installs its catalog's default plugins: `google`, QQ, WeChat, and a mobile-app connector. Each install runs a ~175 MB Python process plus a `git` clone next to the ~310 MB gateway. The installer starts during upstream's first boot step, before any config patch, so the image sets upstream's `HERMES_DISABLE_LAZY_INSTALLS=1`. Explicit `hermes plugins install` still works, ideally while the agent is idle. Set the variable to `0` to restore upstream behavior.
- Steady state leaves only **~50–100 MB of headroom**. The browser tool (Chromium) would certainly OOM. So would big tool outputs, long contexts, or several concurrent conversations.
- **0.1 CPU is slow.** Turns spend 30–90 s in local CPU work before the LLM latency even starts. Render's free CPU may burst higher than a hard 0.1 cap, but these numbers assume it doesn't.
- The S3 sidecar works end to end. A fresh container with no volume restored an earlier conversation. The final backup on SIGTERM finished within Render's default 30 s grace, just barely, at 0.1 CPU. A failed restore (for example a 403) blocks backups for that boot, so an empty disk never overwrites the good copy.

### Reproduce

[`dev/smoke.sh`](dev/smoke.sh) automates the whole check. It boots the image under a 512 MB cap with a throwaway S3 server and a mock LLM, runs a tool-calling turn, backs up, restores into a fresh container, and fails on any OOM kill. CI runs it on every pull request.

```bash
docker build -t hermes-render-box:smoke .
dev/smoke.sh hermes-render-box:smoke            # add SMOKE_CPUS=0.1 to mimic the free plan's CPU
```

To poke at it by hand:

```bash
docker build -t hermes-render-box .
python3 dev/mock_llm.py 18080 /tmp/mock.log &   # fake LLM
cp .env.example .env                            # then fill in the sign-in vars, and:
#   HERMES_RENDER_PROVIDER=custom  HERMES_RENDER_MODEL=mock-model
#   HERMES_RENDER_BASE_URL=http://host.docker.internal:18080/v1  OPENAI_API_KEY=sk-mock
docker run --rm -p 10000:10000 --memory=512m --memory-swap=512m --cpus=0.1 \
  --env-file .env hermes-render-box
```

## Known gaps

- **Not deployed yet.** Several things are unverified on Render itself:
  - Whether Render's edge proxy sits in `10.0.0.0/8`. This matters for `dashboard.trusted_proxies` and Secure sign-in cookies; override it with `WEBAPP_TRUSTED_PROXIES`.
  - Whether a self-ping through `RENDER_EXTERNAL_URL` counts as inbound traffic. If it doesn't, use an external pinger instead, such as UptimeRobot or cron-job.org hitting `/api/status` every 5–10 min.
  - Whether the ~3.5 min cold boot fits Render's deploy timeout.
- **Free instance hours.** Render gives 750 free instance hours per month per workspace. One service kept awake 24/7 uses ~744, so a second free service in the same workspace will run out.
- **Data-loss window.** Up to `STATE_BACKUP_INTERVAL` (10 min) of state is lost on an OOM kill or crash. Only a clean SIGTERM gets the final backup.
- **The backup is a plain zip of `/opt/data`, not `hermes backup` output.** Logs, caches, checkpoints, browser profiles, and SQLite sidecar files are excluded. It's restored by unzipping, not by `hermes import`.
- **No automatic plugin installs.** Default catalog plugins such as `google` aren't installed, because of the boot OOM above. Run `hermes plugins install <name>` explicitly if you need one. The plugin lands in `/opt/data/plugins` and survives restarts through the S3 backup.
- **No Render Shell or SSH** on free instances. Debug with the **Logs** tab, or ask the agent to call `mcp_render_list_logs`.

## Security

This repo shares the original template's two security surfaces, with one improvement:

1. **Webapp access.** The URL is public, but Hermes v1.0+ refuses a non-loopback Webapp without a sign-in provider. This Blueprint enables the bundled username/password provider with a generated password. Upstream calls that suitable for a trusted LAN or VPN, not direct internet exposure. For anything beyond a demo, switch to OAuth (`HERMES_DASHBOARD_OAUTH_CLIENT_ID`, Nous Portal) or your own OIDC (`HERMES_DASHBOARD_OIDC_*`). See upstream's Webapp Authentication docs.
2. **Agent capabilities.** `mcp_servers.render` has no `tools.include` filter. The agent can call every Render MCP tool that `RENDER_MCP_API_KEY`'s role allows, including mutating ones. Use a least-privileged Render user's key.
3. **New in this repo: the S3 bucket holds your secrets.** `latest.zip` contains `/opt/data/.env`, `auth.json`, and all conversations. Use a dedicated bucket and a token scoped to that bucket only.

## Updating

Bump the `FROM` tag (Hermes) or `RENDER_SKILLS_REF` (skills) in the [`Dockerfile`](Dockerfile), push, and trigger a manual deploy (`autoDeployTrigger: off`). Dependabot opens PRs for new Hermes tags, and CI's smoke test boots each one under the 512 MB limit. State comes back from S3. Hermes ships often, so re-run the 512 MB measurement before trusting a new version on the free plan.

## Contributing

Reports from real Render deploys are the most useful contribution right now. See [CONTRIBUTING.md](CONTRIBUTING.md) for the dev loop, and [SECURITY.md](SECURITY.md) for reporting vulnerabilities privately. This project follows the [Contributor Covenant](CODE_OF_CONDUCT.md).

## License

MIT (see [`LICENSE`](LICENSE)). Derived from Render's MIT-licensed [`hermes-render`](https://github.com/render-examples/hermes-render). Hermes Agent is MIT licensed upstream.
