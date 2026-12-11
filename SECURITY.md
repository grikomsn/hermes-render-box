# Security policy

## Reporting a vulnerability

Please **do not open a public issue** for security problems. Report them privately through GitHub instead: on this repository, go to **Security → Report a vulnerability**. You'll get an acknowledgement within a few days. Fixes land on `main`, since there are no versioned releases.

Report here: issues in this repo's own code and defaults. For example:

- `scripts/state-sync.py`: backup/restore, credential handling, archive extraction
- `scripts/patch-config.py`, `scripts/sidecar.sh`, the cont-init hooks
- `render.yaml` / `Dockerfile` defaults that expose more than they should

Report upstream instead:

- Hermes Agent itself, including the gateway, Webapp, and sign-in providers: [NousResearch/hermes-agent](https://github.com/NousResearch/hermes-agent/security)
- The Render MCP server or skills: [Render](https://render.com/security)

## Security model (read before deploying)

- **The Webapp is public behind Hermes' username/password sign-in.** Upstream considers that provider suitable for trusted networks, not direct internet exposure. For real use, switch to OAuth or OIDC, as described in the README's Security section.
- **The agent can use every Render MCP tool your `RENDER_MCP_API_KEY` allows**, including tools that change resources. Use a least-privileged Render user's key.
- **The S3 bucket holds your secrets.** The backup zip contains `/opt/data/.env`, `auth.json`, and all conversations. Use a dedicated bucket and a token scoped to it alone.
- Treat the deployment as an admin surface. An LLM cannot reliably restrict itself, so access control and least-privileged keys are the real defenses.
