#!/opt/hermes/.venv/bin/python -I
"""Boot-time patcher for Hermes' /opt/data/config.yaml on Render's free plan.

Runs on every boot from /etc/cont-init.d/017-render-config, after the S3
restore and before the gateway starts. Two kinds of edits:

INSERT-ONLY (your edits win; same rule as the original hermes-render template)
  - mcp_servers.render (only once RENDER_MCP_API_KEY is set): HTTP MCP
    server at mcp.render.com, authenticated with
    ${RENDER_MCP_API_KEY}, which Hermes substitutes lazily at gateway start.
    Registered with no `tools.include` filter: the agent sees every tool the
    key's Render role allows.
  - skills.external_dirs: the image-baked Render skill bundles.
  - Low-memory defaults: kanban.max_in_progress = 1.

ENFORCED (owned by the Render environment, rewritten every boot)
  - webapp.{enabled,host,port,public_url}: the gateway serves the Webapp on
    Render's $PORT, behind its built-in sign-in, at $RENDER_EXTERNAL_URL.
  - security.allow_lazy_installs mirrors HERMES_DISABLE_LAZY_INSTALLS (set
    to 1 in the image). The env var is what stops upstream's boot-time
    default-plugin install, which starts before this patcher runs; the config
    key keeps the same policy in processes that don't read the env var. See
    the Dockerfile for why.
  - dashboard.trusted_proxies: Render's edge proxy range, so the Webapp
    trusts X-Forwarded-Proto: https (Secure cookies) from it.
  - model.provider / model.default / model.base_url: only when
    HERMES_RENDER_PROVIDER / HERMES_RENDER_MODEL / HERMES_RENDER_BASE_URL are
    set, so the model choice survives a lost backup.

Uses ruamel.yaml (round-trip mode, so comments in config.yaml survive), which
ships in Hermes' .venv. The image has no PyYAML.
"""

from __future__ import annotations

import io
import os
import sys
from pathlib import Path

# Listed in precedence order: skills-local wins on name collision.
RENDER_SKILL_DIRS = (
    "/opt/render-tools/skills-local",
    "/opt/render-tools/skills-upstream",
)
RENDER_MCP_URL = "https://mcp.render.com/mcp"
RENDER_MCP_AUTH = "Bearer ${RENDER_MCP_API_KEY}"
DEFAULT_PORT = 10000
# Render's internal network is 10.0.0.0/8. Unverified on a live deploy:
# override with WEBAPP_TRUSTED_PROXIES (comma-separated) if sign-in misbehaves.
DEFAULT_TRUSTED_PROXIES = ("10.0.0.0/8",)


def log(msg: str) -> None:
    print(f"[render-tools] {msg}", file=sys.stderr)


def _yaml():
    from ruamel.yaml import YAML  # imported lazily so the unit tests don't need it

    y = YAML()  # round-trip: keeps comments and key order
    y.preserve_quotes = True
    y.width = 4096
    y.indent(mapping=2, sequence=4, offset=2)  # matches the upstream config style
    return y


def load_config(path: Path) -> dict | None:
    """Return the parsed mapping, {} for a missing/empty file, None if unparseable."""
    if not path.exists():
        return {}
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        log(f"cannot read {path}: {exc}")
        return None
    if not raw.strip():
        return {}
    try:
        data = _yaml().load(raw)
    except Exception as exc:  # ruamel raises several unrelated error types
        log(f"{path} is not valid YAML ({exc}); refusing to patch")
        return None
    return data if isinstance(data, dict) else {}


def _mapping(config: dict, key: str) -> dict | None:
    value = config.setdefault(key, {})
    if value is None:
        config[key] = value = {}
    if not isinstance(value, dict):
        log(f"{key} is not a mapping; skipping")
        return None
    return value


def _render_entry() -> dict:
    return {"url": RENDER_MCP_URL, "headers": {"Authorization": RENDER_MCP_AUTH}}


def ensure_render_mcp(config: dict, env: dict) -> list[str]:
    # Without a key the gateway retries the connection every minute and logs a
    # warning each time, which is wasted CPU on a 0.1 CPU instance.
    if not (env.get("RENDER_MCP_API_KEY") or "").strip():
        return []
    servers = _mapping(config, "mcp_servers")
    if servers is None or "render" in servers:
        return []
    servers["render"] = _render_entry()
    return ["mcp_servers.render"]


def ensure_external_skill_dirs(config: dict) -> list[str]:
    skills = _mapping(config, "skills")
    if skills is None:
        return []
    existing = skills.get("external_dirs")
    if existing is None:
        skills["external_dirs"] = existing = []
    if not isinstance(existing, list):
        log("skills.external_dirs is not a list; skipping")
        return []
    added = [p for p in RENDER_SKILL_DIRS if p not in existing]
    existing.extend(added)
    return [f"skills.external_dirs += {p}" for p in added]


def ensure_low_memory_defaults(config: dict) -> list[str]:
    kanban = _mapping(config, "kanban")
    if kanban is None or "max_in_progress" in kanban:
        return []
    kanban["max_in_progress"] = 1
    return ["kanban.max_in_progress = 1"]


def _truthy(value) -> bool:
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


def enforce_lazy_installs(config: dict, env: dict) -> list[str]:
    security = _mapping(config, "security")
    if security is None:
        return []
    changes: list[str] = []
    allow = not _truthy(env.get("HERMES_DISABLE_LAZY_INSTALLS"))
    _set(security, "allow_lazy_installs", allow, "security.allow_lazy_installs", changes)
    return changes


def _set(section: dict, key: str, value, label: str, changes: list[str]) -> None:
    if section.get(key) != value:
        section[key] = value
        changes.append(f"{label} = {value!r}")


def enforce_webapp(config: dict, env: dict) -> list[str]:
    changes: list[str] = []
    webapp = _mapping(config, "webapp")
    if webapp is None:
        return changes
    try:
        port = int(env.get("PORT") or DEFAULT_PORT)
    except ValueError:
        port = DEFAULT_PORT
    _set(webapp, "enabled", True, "webapp.enabled", changes)
    _set(webapp, "host", "0.0.0.0", "webapp.host", changes)
    _set(webapp, "port", port, "webapp.port", changes)
    public_url = (env.get("RENDER_EXTERNAL_URL") or "").rstrip("/")
    if public_url:
        _set(webapp, "public_url", public_url, "webapp.public_url", changes)

    dashboard = _mapping(config, "dashboard")
    if dashboard is not None:
        raw = env.get("WEBAPP_TRUSTED_PROXIES")
        proxies = (
            [p.strip() for p in raw.split(",") if p.strip()]
            if raw is not None
            else list(DEFAULT_TRUSTED_PROXIES)
        )
        _set(dashboard, "trusted_proxies", proxies, "dashboard.trusted_proxies", changes)
    return changes


def enforce_model(config: dict, env: dict) -> list[str]:
    provider = (env.get("HERMES_RENDER_PROVIDER") or "").strip()
    default = (env.get("HERMES_RENDER_MODEL") or "").strip()
    base_url = (env.get("HERMES_RENDER_BASE_URL") or "").strip()
    if not (provider or default or base_url):
        return []
    model = config.get("model")
    if not isinstance(model, dict):
        # A fresh install has `model: ""`, a "not configured yet" sentinel.
        config["model"] = model = {}
    changes: list[str] = []
    if provider:
        _set(model, "provider", provider, "model.provider", changes)
    if default:
        _set(model, "default", default, "model.default", changes)
    if base_url:
        _set(model, "base_url", base_url, "model.base_url", changes)
    return changes


def patch(config: dict, env: dict) -> list[str]:
    return (
        ensure_render_mcp(config, env)
        + ensure_external_skill_dirs(config)
        + ensure_low_memory_defaults(config)
        + enforce_lazy_installs(config, env)
        + enforce_webapp(config, env)
        + enforce_model(config, env)
    )


def save_config(path: Path, config: dict) -> None:
    buf = io.StringIO()
    _yaml().dump(config, buf)
    text = buf.getvalue()
    tmp = path.with_suffix(path.suffix + ".render-tools.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def main() -> int:
    if len(sys.argv) != 2:
        print("usage: patch-config.py <path/to/config.yaml>", file=sys.stderr)
        return 2
    path = Path(sys.argv[1])
    path.parent.mkdir(parents=True, exist_ok=True)
    config = load_config(path)
    if config is None:
        return 0
    changes = patch(config, dict(os.environ))
    if changes:
        save_config(path, config)
        log(f"patched {path}: {', '.join(changes)}")
    else:
        log(f"{path} already up to date")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
