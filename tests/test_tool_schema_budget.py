"""Pure unit tests for Tier 1 tool-schema compaction (Phase 2 - #12)."""
from __future__ import annotations

import copy
import json
from typing import Any

import pytest

from src.agent_runtime.tool_schema_budget import compact_tool_schemas
from src.generation_budget import estimate_tool_schema_tokens
from tests.approval_security_helpers import security_admin  # noqa: F401


def _json_bytes(schemas: Any) -> bytes:
    return json.dumps(schemas, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _verbose_schemas() -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": "search_documents",
                "description": (
                    "Search indexed workspace documents using full-text or semantic queries. "
                    "Use this tool whenever you need to locate facts across multiple files, "
                    "specifications, meeting notes, or historical archives.\n\n"
                    "Returns ranked snippets with file paths and line offsets. "
                    "Example:\n"
                    '  search_documents(query="auth timeout", limit=5)\n'
                    "Do not use this tool when you already know the exact file path."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "query": {
                            "type": "string",
                            "description": (
                                "The search query string to match against indexed documents. "
                                "Supports quoted phrases, boolean operators, and keyword terms "
                                "for narrowing results precisely."
                            ),
                            "examples": ["auth timeout", "retry policy"],
                        },
                        "mode": {
                            "type": "string",
                            "enum": ["keyword", "semantic", "hybrid"],
                            "description": (
                                "Retrieval strategy to use when ranking candidate chunks. "
                                "Prefer hybrid for general questions and keyword for exact identifiers."
                            ),
                            "example": "hybrid",
                        },
                        "example": {
                            "type": "string",
                            "description": (
                                "Optional example text parameter literally named example. "
                                "Must never be dropped from properties even though metadata "
                                "example fields are stripped."
                            ),
                            "example": "sample literal value",
                        },
                        "examples": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": (
                                "Optional examples list parameter literally named examples. "
                                "Must never be dropped from properties even though metadata "
                                "examples fields are stripped."
                            ),
                            "examples": [["one", "two"]],
                        },
                        "filters": {
                            "type": "object",
                            "properties": {
                                "tags": {
                                    "type": "array",
                                    "items": {
                                        "type": "string",
                                        "description": (
                                            "Tag label to require on returned documents. "
                                            "Multiple tags are combined with logical AND semantics."
                                        ),
                                        "examples": ["architecture", "security"],
                                    },
                                    "description": (
                                        "List of document tags to filter results by. "
                                        "Leave empty to search across all indexed tags."
                                    ),
                                },
                            },
                            "required": ["tags"],
                        },
                    },
                    "required": ["query", "mode"],
                },
            },
        },
        {
            "type": "function",
            "function": {
                "name": "read_document",
                "description": (
                    "Read a specific document by path or identifier with optional line bounds. "
                    "This tool returns numbered lines so subsequent edits can reference exact positions. "
                    "Always prefer bounded ranges for large files to conserve context window space."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {
                            "type": "string",
                            "description": "Relative or absolute path to the target document inside the workspace.",
                            "examples": ["docs/architecture.md", "src/app.py"],
                        },
                        "max_lines": {
                            "type": "integer",
                            "description": "Maximum number of lines to return from the requested starting offset.",
                        },
                        "format": {
                            "anyOf": [
                                {
                                    "type": "string",
                                    "enum": ["plain", "numbered"],
                                    "description": "Output formatting mode for the returned document text.",
                                    "example": "numbered",
                                },
                                {
                                    "type": "null",
                                    "description": "Use the server default formatting mode.",
                                },
                            ],
                        },
                    },
                    "required": ["path"],
                },
            },
        },
    ]


def _extract_invariants(schemas: list[dict[str, Any]]) -> list[dict[str, Any]]:
    def _schema_shape(node: Any) -> Any:
        if not isinstance(node, dict):
            return node
        shape: dict[str, Any] = {}
        for key in ("type", "enum", "required", "const", "default"):
            if key in node:
                shape[key] = node[key]
        if "properties" in node and isinstance(node["properties"], dict):
            shape["properties"] = {
                prop: _schema_shape(val) for prop, val in node["properties"].items()
            }
        if "items" in node:
            shape["items"] = _schema_shape(node["items"])
        for combiner in ("anyOf", "oneOf", "allOf"):
            if combiner in node and isinstance(node[combiner], list):
                shape[combiner] = [_schema_shape(item) for item in node[combiner]]
        return shape

    out = []
    for entry in schemas:
        fn = entry.get("function", {})
        out.append({
            "type": entry.get("type"),
            "name": fn.get("name"),
            "parameters": _schema_shape(fn.get("parameters", {})),
        })
    return out


def test_under_budget_returns_exact_same_schemas_untouched():
    schemas = _verbose_schemas()
    before_bytes = _json_bytes(schemas)
    tokens = estimate_tool_schema_tokens(schemas)
    # 40% of context_length is strictly above `tokens`.
    context_length = int(tokens / 0.40) + 100

    result = compact_tool_schemas(schemas, context_length)

    assert result is schemas
    assert _json_bytes(result) == before_bytes


@pytest.mark.parametrize("context_length", [0, -1, -4096])
def test_unknown_context_returns_exact_same_schemas_untouched(context_length):
    schemas = _verbose_schemas()
    before_bytes = _json_bytes(schemas)

    result = compact_tool_schemas(schemas, context_length)

    assert result is schemas
    assert _json_bytes(result) == before_bytes


def test_empty_schemas_returns_untouched():
    empty: list[dict[str, Any]] = []
    assert compact_tool_schemas(empty, 4096) is empty
    assert compact_tool_schemas(None, 4096) is None


def test_boundary_equal_to_budget_stays_untouched():
    schemas = _verbose_schemas()
    tokens = estimate_tool_schema_tokens(schemas)
    # Pick context_length so int(context_length * 0.40) == tokens.
    context_length = int(tokens / 0.40)
    while int(context_length * 0.40) < tokens:
        context_length += 1
    assert int(context_length * 0.40) == tokens

    assert compact_tool_schemas(schemas, context_length) is schemas


def test_over_budget_tier1_compacts_descriptions_and_strips_examples():
    schemas = _verbose_schemas()
    snapshot = copy.deepcopy(schemas)
    before_tokens = estimate_tool_schema_tokens(schemas)
    # Force budget below current schema size.
    context_length = max(100, int(before_tokens / 0.40) - 50)

    compacted = compact_tool_schemas(schemas, context_length)

    assert compacted is not schemas
    # Caller input must not be mutated.
    assert schemas == snapshot
    # Token size must be meaningfully reduced.
    after_tokens = estimate_tool_schema_tokens(compacted)
    assert after_tokens < before_tokens

    # All structural invariants must be preserved identically.
    assert _extract_invariants(compacted) == _extract_invariants(snapshot)

    search_fn = compacted[0]["function"]
    search_desc = search_fn["description"]
    assert "\n" not in search_desc
    assert len(search_desc) <= 160
    assert "Example:" not in search_desc

    props = search_fn["parameters"]["properties"]
    assert "examples" not in props["query"]
    assert "example" not in props["mode"]
    assert "examples" not in props["filters"]["properties"]["tags"]["items"]
    # Literal parameters named "example" / "examples" must remain in
    # properties, while their own annotation keys are removed.
    assert "example" in props
    assert "example" not in props["example"]
    assert "examples" in props
    assert "examples" not in props["examples"]
    assert len(props["query"]["description"]) <= 80

    read_fn = compacted[1]["function"]
    assert "examples" not in read_fn["parameters"]["properties"]["path"]
    assert "example" not in read_fn["parameters"]["properties"]["format"]["anyOf"][0]


def _verbose_read_file_schema() -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": "read_file",
                "description": (
                    "Read a local workspace file by path with optional line bounds. "
                    "Returns numbered lines so subsequent edits can reference exact offsets.\n\n"
                    "Example:\n"
                    '  read_file(path="notes.md", offset=1, limit=50)\n'
                    "Do not use this tool for HTTP URLs; use web_fetch instead."
                ),
                "parameters": {
                    "type": "object",
                    "properties": {
                        "path": {
                            "type": "string",
                            "description": "Relative or absolute path to the target local file inside the workspace.",
                            "examples": ["docs/architecture.md", "src/app.py"],
                        },
                        "offset": {
                            "type": "integer",
                            "description": "Optional first line number (1-based) to begin reading from the target file.",
                            "example": 1,
                        },
                        "limit": {
                            "type": "integer",
                            "description": "Optional maximum number of lines to return from the requested offset.",
                            "example": 50,
                        },
                    },
                    "required": ["path"],
                },
            },
        }
    ]


def _setup_canonical_engine_options(
    security_admin,
    monkeypatch,
    *,
    model_context_window: int,
    force_textual: bool = False,
    fallbacks=None,
    schemas=None,
    max_tokens: int | None = None,
):
    from src.turn_contract import resolve_full_inventory_contract
    from tests.test_canonical_execution_candidate import request

    monkeypatch.setenv("ODYSSEUS_CANONICAL_ENGINE_CANDIDATE", "true")
    extra: dict[str, Any] = {
        "defer_context_shaping": True,
        "client_runtime_context": {"model_context_window": model_context_window},
        "force_textual_tool_transport": force_textual,
    }
    if fallbacks is not None:
        extra["fallbacks"] = fallbacks
        extra["fallback_statuses"] = {503}
        extra["fallback_on_empty"] = False
    if max_tokens is not None:
        extra["max_tokens"] = max_tokens
    options = request(security_admin, "main", **extra)
    options["max_rounds"] = 1
    options["turn_contract"] = resolve_full_inventory_contract(
        schemas=schemas if schemas is not None else _verbose_read_file_schema(),
        policy=options["tool_policy"],
    )
    return options


def _install_provider_and_spies(monkeypatch):
    from src import llm_core
    from src.agent_runtime import route_request, tool_schema_budget
    from src import generation_budget
    from tests.test_canonical_execution_candidate import DONE, event

    state: dict[str, Any] = {
        "order": [],
        "compact_calls": [],
        "trim_calls": [],
        "fit_calls": [],
        "provider_calls": [],
        "prepared_requests": [],
    }

    real_compact = tool_schema_budget.compact_tool_schemas
    real_trim = route_request.trim_route_request_messages
    real_fit = generation_budget.fit_output_token_budget
    real_stream_with_fallback = llm_core.stream_llm_with_fallback

    def spy_compact(schemas, context_length, *args, **kwargs):
        result = real_compact(schemas, context_length, *args, **kwargs)
        state["order"].append("compact")
        state["compact_calls"].append({
            "input": schemas,
            "context_length": context_length,
            "output": result,
        })
        return result

    def spy_trim(candidate_url, candidate_model, messages, *args, **kwargs):
        state["order"].append("trim")
        state["trim_calls"].append({
            "tool_schema_tokens": kwargs.get("tool_schema_tokens"),
            "messages": copy.deepcopy(messages),
        })
        return real_trim(candidate_url, candidate_model, messages, *args, **kwargs)

    def spy_fit(requested, context_length, messages, tools=None, *args, **kwargs):
        state["order"].append("fit")
        state["fit_calls"].append({"tools": tools, "context_length": context_length})
        return real_fit(requested, context_length, messages, tools, *args, **kwargs)

    async def fake_stream_llm(*args, **kwargs):
        captured = copy.deepcopy(kwargs)
        if "messages" not in captured and len(args) >= 3:
            captured["messages"] = copy.deepcopy(args[2])
        state["provider_calls"].append(captured)
        yield event({"delta": "ok"})
        yield DONE

    def spy_stream_with_fallback(candidates, messages, **kwargs):
        factory = kwargs.get("candidate_request_factory")
        if factory is not None:
            orig_factory = factory

            def wrapped_factory(index, url, model, headers):
                prepared = orig_factory(index, url, model, headers)
                state["prepared_requests"].append(prepared)
                return prepared

            kwargs["candidate_request_factory"] = wrapped_factory
        return real_stream_with_fallback(candidates, messages, **kwargs)

    monkeypatch.setattr(tool_schema_budget, "compact_tool_schemas", spy_compact)
    monkeypatch.setattr(route_request, "trim_route_request_messages", spy_trim)
    monkeypatch.setattr(generation_budget, "fit_output_token_budget", spy_fit)
    monkeypatch.setattr(llm_core, "stream_llm", fake_stream_llm)
    monkeypatch.setattr(llm_core, "stream_llm_with_fallback", spy_stream_with_fallback)
    return state


async def test_canonical_engine_under_budget_omits_tools_override_and_preserves_bytes(
    monkeypatch, security_admin
):
    from tests.test_canonical_execution_candidate import run

    state = _install_provider_and_spies(monkeypatch)
    options = _setup_canonical_engine_options(
        security_admin,
        monkeypatch,
        model_context_window=200_000,
        fallbacks=[("http://alternate.invalid", "alternate-model", {})],
    )

    await run(options)

    assert len(state["compact_calls"]) >= 1
    original_schemas = state["compact_calls"][0]["input"]
    assert original_schemas, "expected offered tool schemas"
    assert state["compact_calls"][0]["output"] is original_schemas
    assert state["prepared_requests"], "expected candidate_request_factory to run"
    assert "tools" not in state["prepared_requests"][0]["kwargs"]

    provider_tools = state["provider_calls"][0]["tools"]
    assert _json_bytes(provider_tools) == _json_bytes(original_schemas)
    assert state["trim_calls"][0]["tool_schema_tokens"] == estimate_tool_schema_tokens(
        original_schemas
    )
    assert _json_bytes(state["fit_calls"][0]["tools"]) == _json_bytes(original_schemas)


async def test_canonical_engine_over_budget_native_compacts_before_trim_and_fit(
    monkeypatch, security_admin
):
    from tests.test_canonical_execution_candidate import run

    state = _install_provider_and_spies(monkeypatch)
    # Use a realistic small window (4096) with max_tokens=256 and a verbose
    # read_file schema whose pre-compaction size exceeds 40% (>1638 tokens)
    # while Tier 1 compaction leaves >= 1024 tokens available for messages.
    schemas = _verbose_read_file_schema()
    schemas[0]["function"]["description"] += "\n" + (
        '  read_file(path="notes/archive/example-document.md", offset=1, limit=50)\n' * 80
    )
    options = _setup_canonical_engine_options(
        security_admin,
        monkeypatch,
        model_context_window=4096,
        max_tokens=256,
        schemas=schemas,
    )

    await run(options)

    assert state["order"][:3] == ["compact", "trim", "fit"]
    compact_call = state["compact_calls"][0]
    original_schemas = compact_call["input"]
    compacted_schemas = compact_call["output"]
    assert compacted_schemas is not original_schemas

    original_tokens = estimate_tool_schema_tokens(original_schemas)
    compacted_tokens = estimate_tool_schema_tokens(compacted_schemas)
    assert compacted_tokens < original_tokens

    assert state["trim_calls"][0]["tool_schema_tokens"] == compacted_tokens
    assert _json_bytes(state["fit_calls"][0]["tools"]) == _json_bytes(compacted_schemas)
    assert _json_bytes(state["provider_calls"][0]["tools"]) == _json_bytes(compacted_schemas)


async def test_canonical_engine_over_budget_textual_embeds_compacted_schemas_without_native_tools(
    monkeypatch, security_admin
):
    from tests.test_canonical_execution_candidate import run

    state = _install_provider_and_spies(monkeypatch)
    options = _setup_canonical_engine_options(
        security_admin,
        monkeypatch,
        model_context_window=200,
        force_textual=True,
        fallbacks=[("http://alternate.invalid", "alternate-model", {})],
    )

    await run(options)

    assert state["order"][:3] == ["compact", "trim", "fit"]
    compact_call = state["compact_calls"][0]
    original_schemas = compact_call["input"]
    compacted_schemas = compact_call["output"]
    assert compacted_schemas is not original_schemas

    prepared = state["prepared_requests"][0]
    assert "tools" not in prepared["kwargs"]

    provider_call = state["provider_calls"][0]
    assert provider_call["tools"] is None
    # Verify the exact full compacted JSON was embedded into messages[0]
    # before trim_route_request_messages ran (at model_context_window=200 the
    # trimmer subsequently truncates the tail of the system prompt).
    pre_trim_system = state["trim_calls"][0]["messages"][0]["content"]
    compacted_json = json.dumps(compacted_schemas, ensure_ascii=False, separators=(",", ":"))
    original_json = json.dumps(original_schemas, ensure_ascii=False, separators=(",", ":"))
    assert f"\nOffered tool schemas: {compacted_json}" in pre_trim_system
    assert original_json not in pre_trim_system

    provider_system = provider_call["messages"][0]["content"]
    assert "\nOffered tool schemas: " in provider_system
    assert original_json not in provider_system


# ---------------------------------------------------------------------------
# Phase 2 - Tier 2 progressive disclosure & search_tools (#13)
# ---------------------------------------------------------------------------


def _large_authorized_schemas() -> list[dict[str, Any]]:
    """Build a schema list with core tools + several verbose domain tools."""
    def _make_tool(name: str, desc: str, props: dict[str, Any]) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": name,
                "description": desc,
                "parameters": {
                    "type": "object",
                    "properties": props,
                    "required": list(props.keys())[:1],
                },
            },
        }

    return [
        _make_tool(
            "read_file",
            "Read a local workspace file by path.",
            {"path": {"type": "string", "description": "Path to file."}},
        ),
        _make_tool(
            "manage_calendar",
            "Create, update, list, or delete calendar events and schedules for the user.",
            {
                "action": {"type": "string", "enum": ["list", "create", "update", "delete"], "description": "Calendar action."},
                "title": {"type": "string", "description": "Event title or summary."},
                "start_time": {"type": "string", "description": "ISO-8601 event start timestamp."},
            },
        ),
        _make_tool(
            "send_email",
            "Compose and send an outbound email message to one or more recipients.",
            {
                "to": {"type": "string", "description": "Recipient email address."},
                "subject": {"type": "string", "description": "Email subject line."},
                "body": {"type": "string", "description": "Message body text."},
            },
        ),
        _make_tool(
            "manage_notes",
            "Create, read, update, archive, or pin persistent user notes and checklists.",
            {
                "action": {"type": "string", "description": "Note operation."},
                "content": {"type": "string", "description": "Markdown note body."},
            },
        ),
        _make_tool(
            "manage_tasks",
            "Schedule recurring background automation tasks and webhook triggers.",
            {
                "action": {"type": "string", "description": "Task operation."},
                "schedule": {"type": "string", "description": "Cron schedule expression."},
            },
        ),
        _make_tool(
            "weather_forecast",
            "Fetch current weather conditions and multi-day forecast for a location.",
            {
                "location": {"type": "string", "description": "City name or coordinates."},
            },
        ),
        _make_tool(
            "translate_text",
            "Translate text passages between natural languages with auto-detection.",
            {
                "text": {"type": "string", "description": "Source text to translate."},
                "target_language": {"type": "string", "description": "Target language code."},
            },
        ),
    ]


def _schema_names(schemas: list[dict[str, Any]]) -> list[str]:
    return [entry["function"]["name"] for entry in schemas]


def test_search_tools_schema_contract():
    from src.agent_runtime.tool_schema_budget import SEARCH_TOOLS_NAME, SEARCH_TOOLS_SCHEMA

    fn = SEARCH_TOOLS_SCHEMA["function"]
    assert SEARCH_TOOLS_SCHEMA["type"] == "function"
    assert fn["name"] == SEARCH_TOOLS_NAME == "search_tools"
    assert fn["parameters"]["required"] == ["query"]
    assert set(fn["parameters"]["properties"].keys()) == {"query", "limit"}


def test_search_authorized_tools_deterministic_and_scoped():
    from src.agent_runtime.tool_schema_budget import search_authorized_tools

    authorized = _large_authorized_schemas()
    snapshot = copy.deepcopy(authorized)

    # Case-insensitive match across name, description, and parameter names.
    matches = search_authorized_tools(authorized, "CALENDAR event", limit=3)
    assert [m["name"] for m in matches] == ["manage_calendar"]
    assert matches[0]["description"]
    assert "parameters" in matches[0]
    assert "start_time" in json.dumps(matches[0]["parameters"])

    # Parameter name match ranks manage_tasks first (above description-only match).
    param_matches = search_authorized_tools(authorized, "schedule", limit=5)
    assert param_matches[0]["name"] == "manage_tasks"

    # Unauthorized tools are never returned.
    assert search_authorized_tools(authorized, "secret_admin_drop_db", limit=5) == []

    # Empty/blank query returns nothing.
    assert search_authorized_tools(authorized, "   ", limit=5) == []

    # Limit is respected and clamped.
    many = search_authorized_tools(authorized, "action", limit=2)
    assert len(many) == 2

    # Repeated calls are deterministic and never mutate input.
    assert matches == search_authorized_tools(authorized, "CALENDAR event", limit=3)
    assert authorized == snapshot


def test_fit_tool_schemas_fast_path_and_tier1():
    from src.agent_runtime.tool_schema_budget import fit_tool_schemas_for_budget

    schemas = _verbose_schemas()
    # Unknown context -> untouched (tier 0).
    fitted, tier = fit_tool_schemas_for_budget(schemas, 0)
    assert fitted is schemas
    assert tier == 0

    # Under budget -> untouched (tier 0).
    big_ctx = int(estimate_tool_schema_tokens(schemas) / 0.40) + 500
    fitted, tier = fit_tool_schemas_for_budget(schemas, big_ctx)
    assert fitted is schemas
    assert tier == 0

    # Slightly over budget where Tier 1 fits -> tier 1.
    full_tokens = estimate_tool_schema_tokens(schemas)
    compacted_tokens = estimate_tool_schema_tokens(compact_tool_schemas(schemas, 100))
    assert compacted_tokens < full_tokens
    mid_ctx = int((compacted_tokens + 20) / 0.40)
    fitted, tier = fit_tool_schemas_for_budget(schemas, mid_ctx)
    assert tier == 1
    assert fitted is not schemas
    assert _schema_names(fitted) == _schema_names(schemas)


def test_fit_tool_schemas_tier2_progressive_disclosure_and_activation():
    from src.agent_runtime.tool_schema_budget import (
        MAX_ACTIVATED_TOOLS,
        SEARCH_TOOLS_NAME,
        fit_tool_schemas_for_budget,
    )

    schemas = _large_authorized_schemas()
    snapshot = copy.deepcopy(schemas)

    # Small context forces Tier 2 progressive disclosure.
    fitted, tier = fit_tool_schemas_for_budget(
        schemas,
        400,
        activated_tools={"manage_calendar", "unauthorized_super_tool"},
    )
    assert tier == 2
    names = _schema_names(fitted)
    # Core tool present in authorized schemas is kept.
    assert "read_file" in names
    # Authorized activated tool is included.
    assert "manage_calendar" in names
    # Unauthorized tool in activated_tools is NEVER injected.
    assert "unauthorized_super_tool" not in names
    # Unactivated non-core tools are hidden.
    assert "send_email" not in names
    assert "weather_forecast" not in names
    # search_tools meta-tool is offered.
    assert SEARCH_TOOLS_NAME in names
    # Caller input never mutated.
    assert schemas == snapshot

    # Activation cap prevents unbounded schema growth.
    many_schemas = [
        {
            "type": "function",
            "function": {
                "name": f"extra_tool_{i:02d}",
                "description": f"Perform domain action number {i}.",
                "parameters": {"type": "object", "properties": {"x": {"type": "string"}}},
            },
        }
        for i in range(MAX_ACTIVATED_TOOLS + 6)
    ]
    all_names = {s["function"]["name"] for s in many_schemas}
    fitted_capped, tier_capped = fit_tool_schemas_for_budget(
        many_schemas,
        400,
        activated_tools=all_names,
    )
    assert tier_capped == 2
    offered_names = _schema_names(fitted_capped)
    activated_offered = [n for n in offered_names if n != SEARCH_TOOLS_NAME]
    assert len(activated_offered) == MAX_ACTIVATED_TOOLS
    # Deterministic cap keeps the lexicographically first names.
    assert activated_offered == sorted(all_names)[:MAX_ACTIVATED_TOOLS]


def test_fit_tool_schemas_stays_tier1_when_no_hidden_tools_exist():
    from src.agent_runtime.tool_schema_budget import SEARCH_TOOLS_NAME, fit_tool_schemas_for_budget

    # Only read_file (a core tool) is authorized; nothing to hide.
    schemas = _verbose_read_file_schema()
    fitted, tier = fit_tool_schemas_for_budget(schemas, 200)
    assert tier == 1
    assert SEARCH_TOOLS_NAME not in _schema_names(fitted)


def _setup_tier2_options(
    security_admin,
    monkeypatch,
    authorized_schemas: list[dict[str, Any]],
    *,
    model_context_window: int,
    max_rounds: int = 3,
    force_textual: bool = False,
):
    from src.agent_runtime.authority import (
        OperationGrant,
        RequestAuthority,
        create_request_authority,
    )
    from src.tool_policy import ToolPolicy
    from src.turn_contract import resolve_full_inventory_contract
    from tests.test_canonical_execution_candidate import request

    monkeypatch.setenv("ODYSSEUS_CANONICAL_ENGINE_CANDIDATE", "true")
    options = request(
        security_admin,
        "main",
        defer_context_shaping=True,
        force_textual_tool_transport=force_textual,
        client_runtime_context={"model_context_window": model_context_window},
    )
    options["max_rounds"] = max_rounds
    options["tool_policy"] = ToolPolicy()
    options["external_tool_schemas"] = authorized_schemas
    options["turn_contract"] = resolve_full_inventory_contract(
        schemas=authorized_schemas,
        policy=options["tool_policy"],
    )
    base_authority = create_request_authority(
        options["messages"][0]["content"],
        owner=options["owner"],
        session_id=options["session_id"],
        workspace=str(security_admin),
        execution_allowed=True,
        client_runtime_context=options["client_runtime_context"],
    )
    # Build explicit grants for the test's authorized tool inventory only.
    from dataclasses import replace

    names = _schema_names(authorized_schemas)
    grants = tuple(OperationGrant(name, inputs=None) for name in names)
    options["request_authority"] = replace(base_authority, grants=grants)
    return options


async def test_canonical_engine_tier2_search_tools_multi_round_activation(
    monkeypatch, security_admin
):
    from src import llm_core
    from tests.test_canonical_execution_candidate import DONE, event, run

    authorized_schemas = _large_authorized_schemas()
    options = _setup_tier2_options(
        security_admin,
        monkeypatch,
        authorized_schemas,
        model_context_window=400,
        max_rounds=3,
    )

    provider_calls: list[dict[str, Any]] = []

    async def fake_stream_llm(*args, **kwargs):
        provider_calls.append(copy.deepcopy(kwargs))
        round_idx = len(provider_calls)
        if round_idx == 1:
            # Invoke search_tools to discover calendar tool.
            yield event({
                "type": "tool_calls",
                "calls": [{
                    "id": "call_search_1",
                    "name": "search_tools",
                    "arguments": json.dumps({"query": "calendar", "limit": 5}),
                }],
            })
            yield DONE
        else:
            yield event({"delta": "Activated manage_calendar."})
            yield DONE

    monkeypatch.setattr(llm_core, "stream_llm", fake_stream_llm)

    # Spy on trim_route_request_messages to verify it runs with the small
    # Tier 2 budget rather than overflowing on the full tool list.
    from src.agent_runtime import route_request

    observed_tool_tokens: list[int] = []

    def spy_trim(candidate_url, candidate_model, messages, *args, **kwargs):
        observed_tool_tokens.append(kwargs.get("tool_schema_tokens"))
        return list(messages)

    monkeypatch.setattr(route_request, "trim_route_request_messages", spy_trim)

    await run(options)

    assert len(provider_calls) == 2
    round1_names = _schema_names(provider_calls[0]["tools"])
    round2_names = _schema_names(provider_calls[1]["tools"])

    # Round 1: Tier 2 core + search_tools only.
    assert "read_file" in round1_names
    assert "search_tools" in round1_names
    assert "manage_calendar" not in round1_names
    assert "weather_forecast" not in round1_names

    # Round 2: manage_calendar is now activated and offered; other tools stay hidden.
    assert "manage_calendar" in round2_names
    assert "search_tools" in round2_names
    assert "weather_forecast" not in round2_names

    # Tool schema tokens measured on the reduced Tier 2 transport, not full list.
    full_tokens = estimate_tool_schema_tokens(authorized_schemas)
    assert observed_tool_tokens[0] < full_tokens
    assert observed_tool_tokens[0] == estimate_tool_schema_tokens(provider_calls[0]["tools"])
    assert observed_tool_tokens[1] == estimate_tool_schema_tokens(provider_calls[1]["tools"])


async def test_canonical_engine_tier2_textual_transport_matches_reduced_schemas(
    monkeypatch, security_admin
):
    from src import llm_core
    from src.agent_runtime import route_request
    from tests.test_canonical_execution_candidate import DONE, event, run

    authorized_schemas = _large_authorized_schemas()[:4]
    options = _setup_tier2_options(
        security_admin,
        monkeypatch,
        authorized_schemas,
        model_context_window=400,
        max_rounds=1,
        force_textual=True,
    )

    provider_calls: list[dict[str, Any]] = []

    async def fake_stream_llm(*args, **kwargs):
        captured = copy.deepcopy(kwargs)
        if "messages" not in captured and len(args) >= 3:
            captured["messages"] = copy.deepcopy(args[2])
        provider_calls.append(captured)
        yield event({"delta": "ok"})
        yield DONE

    monkeypatch.setattr(llm_core, "stream_llm", fake_stream_llm)
    monkeypatch.setattr(
        route_request,
        "trim_route_request_messages",
        lambda _u, _m, messages, *args, **kwargs: list(messages),
    )

    await run(options)

    assert len(provider_calls) == 1
    assert provider_calls[0]["tools"] is None
    system_prompt = provider_calls[0]["messages"][0]["content"]
    marker = "\nOffered tool schemas: "
    assert marker in system_prompt
    embedded = json.loads(system_prompt.split(marker, 1)[1].splitlines()[0])
    embedded_names = _schema_names(embedded)
    assert "read_file" in embedded_names
    assert "search_tools" in embedded_names
    assert "manage_calendar" not in embedded_names
    assert "send_email" not in embedded_names


async def test_canonical_engine_tier2_hard_overflow_reports_compaction_and_disclosure(
    monkeypatch, security_admin
):
    from src import llm_core
    from tests.test_canonical_execution_candidate import run

    authorized_schemas = _large_authorized_schemas()
    # Very small window: even Tier 2 reduced toolset cannot leave 1024 tokens for messages.
    options = _setup_tier2_options(
        security_admin,
        monkeypatch,
        authorized_schemas,
        model_context_window=400,
        max_rounds=1,
    )

    called = False

    async def fake_stream_llm(*args, **kwargs):
        nonlocal called
        called = True
        yield "data: [DONE]\n\n"

    monkeypatch.setattr(llm_core, "stream_llm", fake_stream_llm)

    chunks, _events = await run(options)
    combined = "".join(chunks)
    assert not called, "provider should not be called when Tier 2 still overflows hard window"
    assert "event: error" in combined
    assert "too small" in combined.lower()
    assert "progressive disclosure" in combined.lower()
