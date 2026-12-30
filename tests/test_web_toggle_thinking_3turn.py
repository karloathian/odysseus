"""Regression tests for 3-turn web-search toggle / thinking-flow message hygiene."""

from __future__ import annotations

from datetime import datetime, timezone

from src.llm_core import _sanitize_llm_messages
from src.prompt_security import UNTRUSTED_CONTEXT_POLICY, untrusted_context_message
from src.tool_policy import web_intent_may_enable_for_turn
from src.user_time import current_datetime_context_message


def _consolidate_system_messages(messages: list[dict]) -> list[dict]:
    """Mirror system-message consolidation performed in src/llm_core.py."""
    sys_parts: list[str] = []
    non_sys: list[dict] = []
    for msg in messages:
        if msg.get("role") == "system":
            sys_parts.append(msg.get("content") or "")
        else:
            non_sys.append(msg)
    if sys_parts:
        return [{"role": "system", "content": "\n\n".join(sys_parts)}] + non_sys
    return non_sys


def _build_3turn_messages() -> list[dict]:
    fixed_now = datetime(2026, 12, 30, 14, 0, tzinfo=timezone.utc)
    return [
        {"role": "system", "content": "You are a helpful parenting coach."},
        {"role": "system", "content": UNTRUSTED_CONTEXT_POLICY},
        # Turn 1: web search ON — plain user prompt followed by untrusted prior tool results.
        {
            "role": "user",
            "content": "My 10-year-old gets really upset losing board games. Any advice?",
        },
        untrusted_context_message(
            "prior tool results",
            "Board-game frustration tips from an external article.",
        ),
        {
            "role": "assistant",
            "content": "Stay calm and validate his feelings before reviewing the rules.",
        },
        # Mid-conversation system notice (e.g., web-search error).
        {
            "role": "system",
            "content": "Web search error: upstream search timed out.",
        },
        # Turn 2: web search OFF with per-turn datetime context + pronoun follow-up.
        current_datetime_context_message(fixed_now),
        {
            "role": "user",
            "content": "He threw the dice yesterday when he landed on a penalty space.",
        },
        {
            "role": "assistant",
            "content": "Acknowledge the disappointment, then pause the game until everyone resets.",
        },
        # Turn 3: follow-up request.
        {
            "role": "user",
            "content": "Give me a 1-sentence script for next time.",
        },
    ]


def test_explicit_allow_web_search_false_blocks_intent_enable():
    assert (
        web_intent_may_enable_for_turn("false", message_denies_lookup=False)
        is False
    )


def test_three_turn_web_toggle_sanitization_invariants():
    raw = _build_3turn_messages()
    wire = _sanitize_llm_messages(_consolidate_system_messages(raw))

    # All system instructions stay strictly at index 0.
    assert wire[0]["role"] == "system"
    assert all(msg["role"] != "system" for msg in wire[1:])
    assert "Web search error: upstream search timed out." in wire[0]["content"]

    # No consecutive user messages remain on the wire.
    for prev, curr in zip(wire, wire[1:]):
        assert not (prev["role"] == "user" and curr["role"] == "user")

    # Turn 1 user prompt is NOT merged with UNTRUSTED SOURCE DATA.
    turn1_user_msgs = [
        msg for msg in wire if msg["role"] == "user" and "10-year-old" in str(msg.get("content", ""))
    ]
    assert len(turn1_user_msgs) == 1
    assert "UNTRUSTED SOURCE DATA" not in str(turn1_user_msgs[0]["content"])

    untrusted_msgs = [
        msg for msg in wire if msg["role"] == "user" and "UNTRUSTED SOURCE DATA" in str(msg.get("content", ""))
    ]
    assert len(untrusted_msgs) == 1
    assert "10-year-old" not in str(untrusted_msgs[0]["content"])

    # Turn 1 entity, Turn 2 pronoun follow-up, and Turn 3 prompt all survive cleanly.
    user_contents = [str(msg.get("content", "")) for msg in wire if msg["role"] == "user"]
    assert any("10-year-old" in text for text in user_contents)
    assert any("He threw the dice" in text for text in user_contents)
    assert any("1-sentence script" in text for text in user_contents)


def test_untrusted_context_policy_stays_strictly_in_system_role():
    raw = _build_3turn_messages()
    wire = _sanitize_llm_messages(_consolidate_system_messages(raw))

    assert wire[0]["role"] == "system"
    assert UNTRUSTED_CONTEXT_POLICY in wire[0]["content"]
    for msg in wire:
        if msg["role"] == "user":
            assert UNTRUSTED_CONTEXT_POLICY not in str(msg.get("content", ""))
