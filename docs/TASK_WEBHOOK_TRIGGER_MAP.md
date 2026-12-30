# Task Webhook Trigger & Execution Reference Map

Fast-lookup map of how inbound task webhooks (`POST /api/tasks/{task_id}/webhook/{token}`) are authenticated, validated, threaded through `TaskScheduler`, framed as untrusted LLM context, guarded by `RequestAuthority` / `ToolRunSecurityContext`, tested, and deployed in Docker.

---

## 1. Quick-Lookup File & Symbol Index

| Layer | File | Key Symbols / Lines | Responsibility |
|---|---|---|---|
| **Auth exemption** | `app.py` | `AUTH_EXEMPT_PATTERNS` (`L377-L386`) | Exempts only `^/api/tasks/[^/]+/webhook/[^/]+/?$` from session-cookie auth middleware. Neighboring routes (`/api/tasks`, `/run`, `/webhook-regenerate`) remain auth-gated. |
| **Route shim** | `routes/task_routes.py` | Module alias (`L1-L18`) | Re-exports `routes/task/task_routes.py` via `sys.modules` so legacy imports and monkeypatches target the same module object. |
| **Webhook HTTP handler** | `routes/task/task_routes.py` | `WEBHOOK_PAYLOAD_MAX_BYTES` (`L29`), `_read_webhook_payload` (`L36-L106`), `webhook_trigger` (`L1233-L1264`), `regenerate_webhook` (`L1266-L1279`) | Validates `task_id` + `webhook_token` + `status == "active"`, enforces admin-only action policy, parses/caps optional JSON body (32 KB), dispatches `task_scheduler.run_task_now(...)`. |
| **Action policy** | `src/task_action_policy.py` | `ADMIN_ONLY_TASK_ACTIONS`, `is_admin_only_task_action`, `owner_has_admin_task_privileges` | Blocks `run_local`, `run_script`, `ssh_command`, `cookbook_serve` for non-admin owners across create, update, manual run, webhook, and scheduler ticks. |
| **Scheduler dispatch** | `src/task_scheduler.py` | `run_task_now` (`L2653`), `_dispatch` (`L791`), `_execute_task` (`L971`), `_execute_task_locked` (`L1065`) | Deduplicates via `_executing`, queues `TaskRun`, threads in-memory `webhook_payload` into a single run only (never persisted to DB, never forwarded to actions, research, or chained tasks). |
| **LLM & check-in execution** | `src/task_scheduler.py` | `_build_webhook_untrusted_message` (`L45-L66`), `_execute_llm_task` (`L1886`), `_execute_checkin` (`L1648`), `_run_agent_loop` (`L2241`), `_deliver_task_result` (`L2061`) | Builds untrusted user-role message for `webhook_payload`, passes it to `_run_agent_loop(..., untrusted_data_message=...)`, preserves original `task.prompt`. |
| **Untrusted prompt framing** | `src/prompt_security.py` | `UNTRUSTED_CONTEXT_POLICY` (`L8`), `UNTRUSTED_CONTEXT_HEADER` (`L19`), `GUARD_OPEN`/`GUARD_CLOSE` (`L29-L30`), `_escape_guard_markers` (`L33`), `untrusted_context_message` (`L64-L99`) | Wraps external data in `<<<UNTRUSTED_SOURCE_DATA>>> ... <<<END_UNTRUSTED_SOURCE_DATA>>>`, escapes delimiter breakouts, tags metadata with `trusted: False`, `tool_gate_untrusted: True`, `provenance_origin: "external"`. |
| **Runtime authority** | `src/agent_runtime/authority.py` | `interpret_request` (`L583`), `_request_text` (`L933`), `seal_task_authority` (`L1002`), `restore_task_authority` (`L1085`) | Seals and restores `RequestAuthority` strictly from `[task.prompt, task.task_type, task.action]`; ignores messages with `trusted: False` or `tool_gate_untrusted: True`. |
| **Untrusted tool gate** | `src/tool_capabilities.py` | `messages_contain_external_untrusted_context` (`L1080`), `ToolRunSecurityContext.observe_messages` (`L1453`) | Scans message metadata at run start and arms `external_untrusted_context_seen`, `prompt_external_untrusted_seen`, `external_origin_seen`, `untrusted_beyond_note`. |
| **Canonical agent turn** | `src/agent_runtime/canonical_adapter.py`, `src/agent_runtime/canonical_profiles.py`, `src/agent_runtime/completion.py` | `stream_application_turn` (`canonical_adapter.py:L84`), `UNTRUSTED_CONTEXT_POLICY` injection (`canonical_profiles.py:L34-L56`), `_trusted_request_text` (`completion.py:L345`) | Injects `UNTRUSTED_CONTEXT_POLICY` into system prompt, runs agent loop with sealed authority, excludes untrusted messages from trusted request extraction. |
| **Provider wire adapter** | `src/llm_core.py` | Metadata stripping (`L2621`, `L4317`), consecutive user-message merge (`L2729`) | Strips internal `metadata` keys before HTTP dispatch and merges consecutive `role: "user"` messages (datetime + untrusted webhook block + task prompt) for strict-alternation providers. |
| **Frontend & CLI** | `static/js/tasks.js`, `scripts/odysseus-webhook` | URL builder (`tasks.js:L1588`), CLI (`odysseus-webhook:L5,L62`) | Surfaces `${API_BASE}/api/tasks/${id}/webhook/${webhook_token}` in Tasks UI and CLI helper. |
| **Docker local build** | `docker-compose.yml`, `docker-compose.override.yml`, `Dockerfile.bwrap`, `Dockerfile` | `odysseus` service, `odysseus-local-bwrap:latest` | Local compose override builds `Dockerfile.bwrap` on top of `ghcr.io/odysseus-dev/odysseus:latest` with `bubblewrap` and copied local overrides. |

---

## 2. End-to-End Request & Execution Flow

```mermaid
flowchart TD
    A["POST /api/tasks/{task_id}/webhook/{token}"] --> B["app.py AuthMiddleware\nAUTH_EXEMPT_PATTERNS matches"]
    B --> C["routes/task/task_routes.py: webhook_trigger"]
    C --> D{"DB lookup:\nid + token + status=='active'"}
    D -- "Missing / inactive" --> E["HTTP 404 Not found"]
    D -- "Found" --> F{"Admin-only action\n& non-admin owner?"}
    F -- "Yes" --> G["Pause task + HTTP 403"]
    F -- "No" --> H["_read_webhook_payload(request)\n32 KB cap (Content-Length + stream)"]
    H -- "> 32 KB" --> I["HTTP 413 Payload too large"]
    H -- "Bad UTF-8 / JSON / NaN / depth" --> J["HTTP 400 Invalid JSON payload"]
    H -- "Empty / whitespace" --> K["webhook_payload = None"]
    H -- "Valid JSON" --> L["webhook_payload = parsed JSON"]
    K --> M["task_scheduler.run_task_now(task_id)"]
    L --> N["task_scheduler.run_task_now(task_id, webhook_payload=...)"]
    M --> O{"Already in _executing?"}
    N --> O
    O -- "Yes" --> P["HTTP 409 Task is already running"]
    O -- "No" --> Q["_dispatch -> _execute_task -> _execute_task_locked\n(in-memory single-run parameter only)"]
    Q --> R["restore_task_authority(snapshot, task.prompt, ...)\nOriginal DB prompt unchanged"]
    R --> S{"task.task_type"}
    S -- "action" --> T["_execute_action\n(NO webhook_payload passed)"]
    S -- "research" --> U["_execute_research_task\n(NO webhook_payload passed)"]
    S -- "llm (default)" --> V["_execute_llm_task(task, db, webhook_payload=...)"]
    V --> W["RAG tool selection uses task.prompt ONLY"]
    W --> X["_build_webhook_untrusted_message(webhook_payload)\nvia src.prompt_security.untrusted_context_message"]
    X --> Y["_run_agent_loop -> stream_application_turn\nmessages = [system, datetime?, untrusted_webhook?, user(task.prompt)]"]
    Y --> Z["ToolRunSecurityContext.observe_messages\narms external untrusted tool gate"]
    Z --> AA["_deliver_task_result\n(session / notification / email / MCP)\nChained task does NOT receive payload"]
```

---

## 3. Webhook Input & HTTP Status Contract

| Request Case | Content-Type | Result | HTTP Status |
|---|---|---|---|
| Invalid `task_id`, wrong `token`, or `status != "active"` | Any | Rejected before body read | `404` |
| Non-admin owner on admin-only action (`run_local`, `run_script`, `ssh_command`, `cookbook_serve`) | Any | Task paused (`next_run = None`), rejected before body read | `403` |
| Task already in `_executing` | Any | Rejected by `run_task_now` | `409` |
| Empty or whitespace-only body | Omitted or `application/json` | Triggers normally with `webhook_payload=None` | `200` |
| Valid UTF-8 JSON `<= 32 KB` (`32,768` bytes) | `application/json`, `*+json`, `text/plain`, or omitted | Parsed and forwarded to this single run only | `200` |
| JSON literal `null` | Any | Parses as `None` (treated as no payload) | `200` |
| Body `> 32 KB` (via `Content-Length` header or chunked stream) | Any | Aborted mid-stream without unbounded buffering | `413` |
| Malformed JSON, non-JSON text, invalid UTF-8, `NaN`/`Infinity`, extreme nesting | Any | Rejected; task not triggered | `400` |

**Backward compatibility note**: `webhook_trigger(task_id: str, token: str, request: Request = None)` keeps `request` defaulted to `None` so FastAPI still injects `Request` on HTTP calls while legacy unit tests calling `await webhook_trigger("task-id", "secret")` directly continue to pass.

---

## 4. Security & Trust-Boundary Invariants

Keep all of these invariants intact on any future edits:

1. **Token & policy before body**: Never read or parse the request body before verifying `ScheduledTask.webhook_token == token`, `status == "active"`, and admin action policy.
2. **`task.prompt` immutability**: `ScheduledTask.prompt` is never mutated in memory or DB. `restore_task_authority()` checks `value["task_input"] == [prompt, task_type, action]`, so mutating `task.prompt` would also break sealed task authority.
3. **Single-run scope**: `webhook_payload` lives only on the async call stack (`run_task_now` → `_dispatch` → `_execute_task` → `_execute_task_locked` → `_execute_llm_task` / `_execute_checkin`). Chained tasks (`_run_chained`), scheduled ticks (`_check_due_tasks`), and subsequent runs never see it.
4. **Action & research isolation**: Action tasks (`run_script`, `run_local`, `ssh_command`, `cookbook_serve`, etc.) and research tasks do **not** receive `webhook_payload`.
5. **RAG tool selection isolation**: `tool_idx.get_tools_for_query(task.prompt or "", k=8)` runs on `task.prompt` only so untrusted payload keywords cannot pull extra tools into scope.
6. **Untrusted message metadata & framing**: `_build_webhook_untrusted_message` delegates to `src.prompt_security.untrusted_context_message("webhook payload", ..., provenance_origin="external", arm_tool_gate=True)`, which:
   - Neutralizes `<<<UNTRUSTED_SOURCE_DATA>>>` / `<<<END_UNTRUSTED_SOURCE_DATA>>>` breakout strings via `_escape_guard_markers`.
   - Sets `metadata = {"trusted": False, "source": "webhook payload", "tool_gate_untrusted": True, "provenance_origin": "external"}`.
   - Causes `ToolRunSecurityContext.observe_messages()` to set `external_untrusted_context_seen = True`, `prompt_external_untrusted_seen = True`, `external_origin_seen = True`, and `untrusted_beyond_note = True`.
   - Causes `authority._request_text()` and `completion._trusted_request_text()` to skip the webhook message and read only the trusted `task.prompt`.
   - Preserves `_run_agent_loop`'s approval-pause safeguard (`L2292-L2315`): if the model attempts a gated/high-impact action after untrusted context, the scheduled run pauses safely without executing it.

---

## 5. Docker Deployment & Local Testing Cheatsheet

### Important Docker Override Gotcha
- `.env` loads `docker-compose.override.yml`, which builds `odysseus-local-bwrap:latest` from `Dockerfile.bwrap`.
- `Dockerfile.bwrap` starts `FROM ghcr.io/odysseus-dev/odysseus:latest` (pre-built upstream image) rather than running the full multi-stage `Dockerfile`.
- **Any local source files edited in this repo must be `COPY`'d in `Dockerfile.bwrap`** (owned by `root:root`, readable `0644`) so `docker compose up -d --build odysseus` ships them into `/app` inside the container.
- Current `Dockerfile.bwrap` copies:
  - `routes/task/task_routes.py` → `/app/routes/task/task_routes.py`
  - `src/task_scheduler.py` → `/app/src/task_scheduler.py`

### Rebuild, Restart & Health Verify (PowerShell)
```powershell
docker compose up -d --build odysseus
docker exec odysseus-odysseus-1 curl -fsS http://127.0.0.1:7000/api/health
docker exec odysseus-odysseus-1 python -c "import routes.task.task_routes as tr, src.task_scheduler as ts; print(tr.WEBHOOK_PAYLOAD_MAX_BYTES, hasattr(ts, '_build_webhook_untrusted_message'))"
```

### Running Tests in an Ephemeral Container (Windows PowerShell)
The host Python environment lacks runtime deps (`httpx`, etc.), and the container image does not bundle `pytest`. Also note the container entrypoint rejects bind-mounting `/app` unless bypassed with `--entrypoint sh` (avoid `--entrypoint ""` in PowerShell, which strips empty args):

```powershell
docker run --rm --entrypoint sh -v "${PWD}:/app" -w /app odysseus-local-bwrap:latest -c `
  "pip install -q --target /tmp/pydeps pytest pytest-asyncio && PYTHONPATH=/tmp/pydeps:/app python -m pytest -v tests/test_task_webhook_payload.py tests/test_webhook_trigger_auth_exempt.py tests/test_task_scheduler_endpoint_authority.py"
```

### Relevant Test Files
| Test File | What It Verifies |
|---|---|
| `tests/test_task_webhook_payload.py` | Empty POSTs, valid JSON POSTs (with/without JSON Content-Type), 32 KB exact limit + `413` (Content-Length & chunked), `400` malformed/non-JSON/UTF-8/`NaN`, `404` invalid token, end-to-end untrusted prompt framing, guard-marker escaping, `ToolRunSecurityContext` tainting, unchanged `RequestAuthority` & DB `task.prompt`, and isolation from subsequent runs. |
| `tests/test_webhook_trigger_auth_exempt.py` | Pins `AUTH_EXEMPT_PATTERNS` regex in `app.py` and token validation presence in `routes/task/task_routes.py`. |
| `tests/test_task_cookbook_admin_gate.py` | Admin-only task action gating across CRUD, manual run, and webhook trigger (note: `test_webhook_rejects_stale_non_admin_cookbook_serve_task` invokes `webhook_trigger(task_id, token)` directly). |
| `tests/test_task_scheduler_endpoint_authority.py` | Endpoint/credential authorization and owner isolation for scheduled LLM & research runs. |
| `tests/test_task_scheduler_session_delivery.py` | `_deliver_task_result` persistence into chat sessions and `SessionManager`. |

---

## 6. Related Specs

- `specs/auth-security.md` — Public/auth-exempt paths and admin gates for scheduled task actions.
- `specs/calendar-tasks-notes.md` — Task webhook trigger contract, action policy, and `scripts/odysseus-webhook`.
- `specs/integrations.md` — Inbound task webhook triggers vs outbound webhooks (`routes/webhook/webhook_routes.py`).
- `specs/cookbook-hwfit.md` — Admin gating for scheduled `cookbook_serve` tasks.
