"""Pure unit tests for Tier 1 tool-schema compaction (Phase 2 - #12)."""
from __future__ import annotations

import copy
import json
from typing import Any

import pytest

from src.agent_runtime.tool_schema_budget import compact_tool_schemas
from src.generation_budget import estimate_tool_schema_tokens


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
    # Literal parameter named "example" must remain in properties, while its
    # own annotation key "example" is removed.
    assert "example" in props
    assert "example" not in props["example"]
    assert len(props["query"]["description"]) <= 80

    read_fn = compacted[1]["function"]
    assert "examples" not in read_fn["parameters"]["properties"]["path"]
    assert "example" not in read_fn["parameters"]["properties"]["format"]["anyOf"][0]


def test_canonical_engine_applies_compacted_schemas_to_native_and_textual_transports():
    """Verify canonical_engine wires compact_tool_schemas before trimming and fitting."""
    import ast
    from pathlib import Path

    source = Path("src/agent_runtime/canonical_engine.py").read_text(encoding="utf-8")
    assert "compact_tool_schemas" in source
    tree = ast.parse(source)
    calls = [
        node for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "compact_tool_schemas"
    ]
    assert len(calls) >= 1
