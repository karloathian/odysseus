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
    options = request(security_admin, "main", **extra)
    options["max_rounds"] = 1
    options["turn_contract"] = resolve_full_inventory_contract(
        schemas=_verbose_read_file_schema(),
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
    # Use a small context window so the verbose read_file schema exceeds 40%.
    options = _setup_canonical_engine_options(
        security_admin,
        monkeypatch,
        model_context_window=200,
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
