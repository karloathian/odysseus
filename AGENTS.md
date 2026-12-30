# AGENTS.md

Repository guidance for coding agents working in this Odysseus fork (`karloathian/odysseus`).

## Branch Model (Fork)

- **PR target branch:** `custom/karloathian` (on `origin`, `karloathian/odysseus`). Do not open automated PRs against `upstream/dev` or `upstream/main`.
- **Upstream sync:** `upstream` points to `odysseus-dev/odysseus`; pull upstream changes from `upstream/dev` into `custom/karloathian`.

## Agent skills

### Issue tracker

GitHub issues on the fork `karloathian/odysseus` (`gh` CLI with `--repo karloathian/odysseus`); PRs target `custom/karloathian`. See `docs/agents/issue-tracker.md`.

### Triage labels

Default five canonical labels (`needs-triage`, `needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`). See `docs/agents/triage-labels.md`.

### Domain docs

Single-context layout (`GLOSSARY.md` and `docs/adr/` at repo root, created lazily via `/domain-modeling`). See `docs/agents/domain.md`.

## Key Architecture Maps & Docs

- [Task Webhook Trigger Map](docs/TASK_WEBHOOK_TRIGGER_MAP.md) — End-to-end map of inbound task webhooks (`POST /api/tasks/{task_id}/webhook/{token}`), untrusted payload framing, authority/tool-gate invariants, tests, and the `Dockerfile.bwrap` local override workflow. *(Line numbers and local container names may drift as code changes; verify against current files before editing.)*
- [CONTRIBUTING.md](CONTRIBUTING.md) — Contributor workflow, verification commands, and conventions.
- [tests/README.md](tests/README.md) — Test taxonomy markers and focused runner (`tests/run_focus.py`).

## Verification Commands

- Syntax check (Python): `python -m py_compile app.py routes/*.py src/*.py`
- Full tests: `python -m pytest`
- Focused tests: `python tests/run_focus.py --area <area>` (e.g., `security`, `routes`, `services`, `cli`, `js`, `unit`)
- JS syntax check (when editing `static/js/`): `node --check static/js/<file>.js`
- Playwright E2E (when editing relevant UI): `npm run test:photo-editor` or `npm run test:ios-layout`

## Docker Rebuild (with `bwrap`)

`.env` loads `docker-compose.override.yml`, which builds `odysseus-local-bwrap:latest` from `Dockerfile.bwrap` (`FROM odysseus-local:latest` + `bubblewrap`). Because `odysseus-odysseus-1` does not bind-mount the repo root, rebuild **both** layers after code changes:

```powershell
# 1. Build base local image from repo Dockerfile
docker build -t odysseus-local:latest .

# 2. Build bwrap layer and recreate container
docker compose up -d --build odysseus

# 3. Verify API health and bwrap execution (runs as non-root `odysseus` user)
docker exec odysseus-odysseus-1 curl -fsS http://127.0.0.1:7000/api/health
docker exec -u odysseus odysseus-odysseus-1 bwrap --ro-bind / / --dev /dev --proc /proc /bin/echo bwrap-ok
```

When updating `llama-cuda` (`docker-compose.yml` flags such as `--jinja` / `--reasoning-format deepseek`), recreate it with:

```powershell
docker compose up -d llama-cuda
```

*Note:* If host Python lacks runtime deps (`httpx`, etc.), run targeted pytest suites inside an ephemeral container using `--entrypoint sh`:

```powershell
docker run --rm --entrypoint sh -v "${PWD}:/app" -w /app odysseus-local-bwrap:latest -c `
  "pip install -q --target /tmp/pydeps pytest pytest-asyncio && PYTHONPATH=/tmp/pydeps:/app python -m pytest -v tests/<test_file>.py"
```
