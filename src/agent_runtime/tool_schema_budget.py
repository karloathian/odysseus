"""Pure, side-effect-free tool-schema budgeting (Phase 2 - Tier 1).

When a known model's measured tool schemas exceed the configured fraction of
its context window (default 40%), Tier 1 compaction returns a deep-copied view
with trimmed descriptions and stripped ``example``/``examples`` metadata while
preserving every tool name, parameter name, type, enum, and ``required`` array.

When the context window is unknown (``<= 0``) or the schemas already fit within
the budget, the caller's object is returned untouched so provider prompt
caching remains byte-identical.
"""
from __future__ import annotations

import copy
import re
from typing import Any, List, Optional, Sequence

from src.generation_budget import estimate_tool_schema_tokens

DEFAULT_SCHEMA_BUDGET_RATIO = 0.40
DEFAULT_MAX_TOOL_DESCRIPTION_CHARS = 160
DEFAULT_MAX_PARAM_DESCRIPTION_CHARS = 80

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
