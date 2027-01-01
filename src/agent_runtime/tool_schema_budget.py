"""Pure, side-effect-free tool-schema budgeting (Phase 2 - Tiers 1 & 2).

When a known model's measured tool schemas exceed the configured fraction of
its context window (default 40%), Tier 1 compaction returns a deep-copied view
with trimmed descriptions and stripped ``example``/``examples`` metadata while
preserving every tool name, parameter name, type, enum, and ``required`` array.

When Tier 1 compaction still exceeds the budget and there are non-core
authorized tools that can be hidden, Tier 2 progressive disclosure reduces the
offered toolset to core tools (only those present in the authorized schemas),
any already-activated authorized tools (capped deterministically), and the
``search_tools`` meta-tool schema.

When the context window is unknown (``<= 0``) or the schemas already fit within
the budget, the caller's object is returned untouched so provider prompt
caching remains byte-identical.
"""
from __future__ import annotations

import copy
import re
from typing import Any, Collection, List, Optional, Sequence, Tuple

from src.generation_budget import estimate_tool_schema_tokens

DEFAULT_SCHEMA_BUDGET_RATIO = 0.40
DEFAULT_MAX_TOOL_DESCRIPTION_CHARS = 160
DEFAULT_MAX_PARAM_DESCRIPTION_CHARS = 80
SEARCH_TOOLS_NAME = "search_tools"
MAX_ACTIVATED_TOOLS = 12

CORE_TOOL_NAMES: frozenset[str] = frozenset({
    "read_file",
    "write_file",
    "edit_file",
    "glob",
    "grep",
    "ls",
    "bash",
    "shell",
    "run_command",
    "get_workspace",
})

SEARCH_TOOLS_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": SEARCH_TOOLS_NAME,
        "description": (
            "Search authorized tools by keyword and activate matching tools "
            "for the next round."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Keywords matching tool names, descriptions, or parameters.",
                },
                "limit": {
                    "type": "integer",
                    "description": "Max tools to return (1-10, default 5).",
                    "minimum": 1,
                    "maximum": 10,
                    "default": 5,
                },
            },
            "required": ["query"],
        },
    },
}

_SEARCH_TOKEN_RE = re.compile(r"[a-z0-9_]+")

_DOCSTRING_SECTION_RE = re.compile(
    r"(?:^|\n)[ \t]*(?:examples?|usage|returns?|notes?|args?|parameters?)[ \t]*:",
    re.IGNORECASE,
)
_FIRST_SENTENCE_RE = re.compile(r"^(.+?[.!?])(?:\s|$)")


def _compact_text(text: str, max_chars: int) -> str:
    """Shorten a description to its first sentence within ``max_chars``."""
    stripped = _DOCSTRING_SECTION_RE.split(text, maxsplit=1)[0]
    collapsed = re.sub(r"\s+", " ", stripped).strip()
    if not collapsed:
        collapsed = re.sub(r"\s+", " ", text).strip()
    if not collapsed:
        return ""
    match = _FIRST_SENTENCE_RE.match(collapsed)
    sentence = match.group(1).strip() if match else collapsed
    if max_chars <= 0 or len(sentence) <= max_chars:
        return sentence
    if max_chars == 1:
        return sentence[:1]
    limit = max_chars - 1
    truncated = sentence[:limit].rstrip()
    if " " in truncated:
        word_boundary = truncated.rsplit(" ", 1)[0].rstrip(" ,;:-")
        if word_boundary:
            truncated = word_boundary
    return f"{truncated}…"


def _compact_json_schema(node: Any, max_param_description_chars: int) -> None:
    """Compact descriptions and strip example annotations inside a copied JSON Schema."""
    if isinstance(node, list):
        for item in node:
            _compact_json_schema(item, max_param_description_chars)
        return
    if not isinstance(node, dict):
        return

    # Remove JSON Schema annotation fields without touching parameter names
    # inside `properties` (a tool may legitimately define a param named
    # `example` or `examples`).
    node.pop("examples", None)
    node.pop("example", None)

    if isinstance(node.get("description"), str):
        node["description"] = _compact_text(
            node["description"], max_param_description_chars
        )

    for map_key in ("properties", "patternProperties", "$defs", "definitions"):
        submap = node.get(map_key)
        if isinstance(submap, dict):
            for value in submap.values():
                _compact_json_schema(value, max_param_description_chars)

    if "items" in node:
        _compact_json_schema(node["items"], max_param_description_chars)
    if isinstance(node.get("prefixItems"), list):
        _compact_json_schema(node["prefixItems"], max_param_description_chars)
    if isinstance(node.get("additionalProperties"), dict):
        _compact_json_schema(node["additionalProperties"], max_param_description_chars)

    for combiner in ("anyOf", "oneOf", "allOf"):
        items = node.get(combiner)
        if isinstance(items, list):
            _compact_json_schema(items, max_param_description_chars)

    for branch in ("not", "if", "then", "else"):
        sub = node.get(branch)
        if isinstance(sub, dict):
            _compact_json_schema(sub, max_param_description_chars)


def compact_tool_schemas(
    schemas: Optional[Sequence[dict[str, Any]]],
    context_length: int,
    *,
    budget_ratio: float = DEFAULT_SCHEMA_BUDGET_RATIO,
    max_tool_description_chars: int = DEFAULT_MAX_TOOL_DESCRIPTION_CHARS,
    max_param_description_chars: int = DEFAULT_MAX_PARAM_DESCRIPTION_CHARS,
) -> Optional[List[dict[str, Any]]]:
    """Return ``schemas`` untouched when under budget, else a Tier-1 compacted copy."""
    if not schemas:
        return schemas  # type: ignore[return-value]
    try:
        ctx = int(context_length or 0)
    except (TypeError, ValueError):
        return schemas  # type: ignore[return-value]
    if ctx <= 0:
        return schemas  # type: ignore[return-value]

    budget_tokens = int(ctx * budget_ratio)
    if estimate_tool_schema_tokens(list(schemas)) <= budget_tokens:
        return schemas  # type: ignore[return-value]

    compacted = copy.deepcopy(list(schemas))
    for entry in compacted:
        if not isinstance(entry, dict):
            continue
        target = entry.get("function") if isinstance(entry.get("function"), dict) else entry
        if isinstance(target.get("description"), str):
            target["description"] = _compact_text(
                target["description"], max_tool_description_chars
            )
        if isinstance(target.get("parameters"), dict):
            _compact_json_schema(target["parameters"], max_param_description_chars)
    return compacted


def _schema_target(entry: Any) -> dict[str, Any]:
    if not isinstance(entry, dict):
        return {}
    fn = entry.get("function")
    return fn if isinstance(fn, dict) else entry


def _schema_name(entry: Any) -> str:
    name = _schema_target(entry).get("name")
    return name if isinstance(name, str) else ""


def _summarize_parameters(parameters: Any) -> dict[str, Any]:
    """Return a compact, model-friendly summary of a JSON Schema parameter object."""
    if not isinstance(parameters, dict):
        return {}
    summary: dict[str, Any] = {}
    required = parameters.get("required")
    if isinstance(required, list) and required:
        summary["required"] = [item for item in required if isinstance(item, str)]
    props = parameters.get("properties")
    if isinstance(props, dict) and props:
        prop_summary: dict[str, str] = {}
        for key, spec in props.items():
            if not isinstance(key, str):
                continue
            if isinstance(spec, dict):
                ptype = spec.get("type")
                if isinstance(ptype, list):
                    type_label = "|".join(str(t) for t in ptype)
                elif isinstance(ptype, str):
                    type_label = ptype
                else:
                    type_label = "any"
                enum_vals = spec.get("enum")
                if isinstance(enum_vals, list) and enum_vals and len(enum_vals) <= 6:
                    enum_text = ",".join(str(v) for v in enum_vals)
                    prop_summary[key] = f"{type_label}[{enum_text}]"
                else:
                    prop_summary[key] = type_label
            else:
                prop_summary[key] = "any"
        if prop_summary:
            summary["properties"] = prop_summary
    return summary


def search_authorized_tools(
    schemas: Optional[Sequence[dict[str, Any]]],
    query: str,
    *,
    limit: int = 5,
    max_description_chars: int = DEFAULT_MAX_TOOL_DESCRIPTION_CHARS,
) -> List[dict[str, Any]]:
    """Deterministically search already-authorized ``schemas`` by keyword.

    Zero LLM calls. Never mutates ``schemas`` and never returns entries absent
    from ``schemas``.
    """
    if not schemas or not isinstance(query, str):
        return []
    normalized_query = query.strip().lower()
    if not normalized_query:
        return []
    tokens = _SEARCH_TOKEN_RE.findall(normalized_query)
    if not tokens:
        return []
    try:
        max_results = int(limit)
    except (TypeError, ValueError):
        max_results = 5
    if max_results <= 0:
        max_results = 5
    max_results = min(max_results, 10)

    scored: List[Tuple[int, str, dict[str, Any]]] = []
    seen_names: set[str] = set()
    for entry in schemas:
        target = _schema_target(entry)
        name = target.get("name")
        if not isinstance(name, str) or not name or name == SEARCH_TOOLS_NAME or name in seen_names:
            continue
        seen_names.add(name)
        name_lower = name.lower()
        name_parts = set(name_lower.split("_"))
        description = target.get("description") if isinstance(target.get("description"), str) else ""
        desc_lower = description.lower()
        parameters = target.get("parameters")
        param_names = (
            [k.lower() for k in parameters.get("properties", {}).keys() if isinstance(k, str)]
            if isinstance(parameters, dict) and isinstance(parameters.get("properties"), dict)
            else []
        )

        score = 0
        if normalized_query == name_lower:
            score += 100
        elif normalized_query in name_lower:
            score += 40
        for tok in tokens:
            if tok in name_parts:
                score += 12
            elif tok in name_lower:
                score += 8
            if any(tok in pname for pname in param_names):
                score += 5
            if tok in desc_lower:
                score += 2
        if score <= 0:
            continue
        scored.append((
            score,
            name,
            {
                "name": name,
                "description": _compact_text(description, max_description_chars),
                "parameters": _summarize_parameters(parameters),
            },
        ))

    scored.sort(key=lambda item: (-item[0], item[1]))
    return [item[2] for item in scored[:max_results]]


def _select_progressive_disclosure_entries(
    compacted_schemas: Sequence[dict[str, Any]],
    *,
    activated_tools: Optional[Collection[str]] = None,
    core_tool_names: Collection[str] = CORE_TOOL_NAMES,
    max_activated_tools: int = MAX_ACTIVATED_TOOLS,
) -> Optional[List[dict[str, Any]]]:
    """Build a Tier-2 reduced schema list, or ``None`` if nothing would be hidden."""
    core_set = set(core_tool_names)
    authorized_names = {_schema_name(entry) for entry in compacted_schemas}
    authorized_names.discard("")

    cap = max(0, int(max_activated_tools))
    # Only allow activated tools that are ALREADY present in authorized schemas.
    # Sort before slicing so capping is fully deterministic across runs.
    candidate_activated = sorted(
        name
        for name in (activated_tools or ())
        if isinstance(name, str)
        and name in authorized_names
        and name not in core_set
        and name != SEARCH_TOOLS_NAME
    )
    allowed_activated = set(candidate_activated[:cap])

    kept: List[dict[str, Any]] = []
    has_search_tool = False
    for entry in compacted_schemas:
        name = _schema_name(entry)
        if name == SEARCH_TOOLS_NAME:
            kept.append(entry)
            has_search_tool = True
        elif name in core_set or name in allowed_activated:
            kept.append(entry)

    # If no authorized tool would be hidden, adding search_tools can only hurt.
    if len(kept) >= len(compacted_schemas):
        return None
    if not has_search_tool:
        kept.append(copy.deepcopy(SEARCH_TOOLS_SCHEMA))
    # Never escalate to Tier 2 if it is not actually smaller than Tier 1.
    if estimate_tool_schema_tokens(kept) >= estimate_tool_schema_tokens(list(compacted_schemas)):
        return None
    return kept


def apply_progressive_disclosure_if_needed(
    original_schemas: Sequence[dict[str, Any]],
    compacted_schemas: List[dict[str, Any]],
    context_length: int,
    *,
    activated_tools: Optional[Collection[str]] = None,
    budget_ratio: float = DEFAULT_SCHEMA_BUDGET_RATIO,
    core_tool_names: Collection[str] = CORE_TOOL_NAMES,
    max_activated_tools: int = MAX_ACTIVATED_TOOLS,
) -> Tuple[List[dict[str, Any]], bool]:
    """Escalate a Tier-1 compacted list to Tier 2 when it still exceeds budget.

    Returns ``(schemas, tier2_applied)``.
    """
    del original_schemas  # Signature mirrors budget pipeline for caller clarity.
    try:
        ctx = int(context_length or 0)
    except (TypeError, ValueError):
        return compacted_schemas, False
    if ctx <= 0:
        return compacted_schemas, False
    budget_tokens = int(ctx * budget_ratio)
    if estimate_tool_schema_tokens(compacted_schemas) <= budget_tokens:
        return compacted_schemas, False
    reduced = _select_progressive_disclosure_entries(
        compacted_schemas,
        activated_tools=activated_tools,
        core_tool_names=core_tool_names,
        max_activated_tools=max_activated_tools,
    )
    if reduced is None:
        return compacted_schemas, False
    return reduced, True


def fit_tool_schemas_for_budget(
    schemas: Optional[Sequence[dict[str, Any]]],
    context_length: int,
    *,
    activated_tools: Optional[Collection[str]] = None,
    budget_ratio: float = DEFAULT_SCHEMA_BUDGET_RATIO,
    max_tool_description_chars: int = DEFAULT_MAX_TOOL_DESCRIPTION_CHARS,
    max_param_description_chars: int = DEFAULT_MAX_PARAM_DESCRIPTION_CHARS,
    core_tool_names: Collection[str] = CORE_TOOL_NAMES,
    max_activated_tools: int = MAX_ACTIVATED_TOOLS,
) -> Tuple[Optional[List[dict[str, Any]]], int]:
    """Fit ``schemas`` into ``context_length * budget_ratio``.

    Returns ``(fitted_schemas, tier)`` where ``tier`` is:
    - ``0``: untouched original object (under budget or unknown context window)
    - ``1``: Tier-1 description compaction applied
    - ``2``: Tier-2 progressive disclosure applied (core + activated + search_tools)
    """
    if not schemas:
        return schemas, 0  # type: ignore[return-value]
    try:
        ctx = int(context_length or 0)
    except (TypeError, ValueError):
        return schemas, 0  # type: ignore[return-value]
    if ctx <= 0:
        return schemas, 0  # type: ignore[return-value]

    compacted = compact_tool_schemas(
        schemas,
        ctx,
        budget_ratio=budget_ratio,
        max_tool_description_chars=max_tool_description_chars,
        max_param_description_chars=max_param_description_chars,
    )
    if compacted is schemas:
        return schemas, 0  # type: ignore[return-value]
    assert compacted is not None
    fitted, tier2_applied = apply_progressive_disclosure_if_needed(
        schemas,
        compacted,
        ctx,
        activated_tools=activated_tools,
        budget_ratio=budget_ratio,
        core_tool_names=core_tool_names,
        max_activated_tools=max_activated_tools,
    )
    return fitted, (2 if tier2_applied else 1)
