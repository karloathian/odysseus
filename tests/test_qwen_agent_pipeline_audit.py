"""Reproduction & wire-verification tests for the Qwen3.5-9B Agent audit."""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch

from routes.chat_helpers import _extract_thinking_meta
from src import model_customization
from src.agent_runtime.authority import RequestAuthority
from src.agent_runtime.canonical_history import validate_raw_history
from src.llm_core import (
    _InlineThinkingStream,
    _openai_stream_payload,
    _sanitize_llm_messages,
)
from src.prompt_security import UNTRUSTED_CONTEXT_POLICY
from src.user_time import current_datetime_context_message


def test_datetime_context_message_drops_contradictory_disclaimer():
    msg = current_datetime_context_message(
        datetime(2026, 12, 30, 15, 0, tzinfo=timezone.utc)
    )
    assert msg["role"] == "user"
    assert "Current date and time" in msg["content"]
    assert "not part of your instructions" not in msg["content"].lower()


def test_sanitize_drops_empty_gate_carrier_user_message():
    msgs = [
        {"role": "system", "content": "You are helpful."},
        {"role": "user", "content": "Turn 1: My 7-year-old son Sam hates losing."},
        {
            "role": "user",
            "content": "",
            "metadata": {
                "trusted": False,
                "source": "tool",
                "tool_gate_untrusted": True,
            },
        },
        {"role": "assistant", "content": "That is common at age 7."},
        {"role": "user", "content": "Turn 2: How should I talk to him?"},
    ]
    wire = _sanitize_llm_messages(msgs)
    assert all(m.get("content", "") != "" for m in wire)
    assert [m["role"] for m in wire] == ["system", "user", "assistant", "user"]


def test_three_turn_pronoun_tracking_history_integrity():
    """3-turn competitive-child scenario: validate_raw_history must not duplicate
    history, duplicate repeated system messages, or inject a mid-conversation
    system message when incoming starts with system prefaces and has been
    compacted/normalized.
    """
    session_messages = [
        {
            "role": "system",
            "content": "Base system prompt.",
        },
        {
            "role": "user",
            "content": "My son Leo is super competitive and gets upset when he loses board games.",
        },
        {
            "role": "assistant",
            "content": "Competitive kids often need help separating effort from outcome.",
        },
        {
            "role": "user",
            "content": "He threw the dice yesterday when we played Uno.",
        },
        {
            "role": "assistant",
            "content": "Try pausing the game calmly and naming the feeling before moving on.",
        },
        {
            "role": "user",
            "content": "What phrase can I say to him right when that happens?",
        },
    ]

    # Simulate HTTP ingress with leading system prefaces (including duplicate)
    # and only the trailing turn so exact span matching misses.
    incoming = [
        {"role": "system", "content": UNTRUSTED_CONTEXT_POLICY},
        {"role": "system", "content": UNTRUSTED_CONTEXT_POLICY},
        {"role": "system", "content": "You are Odysseus."},
        session_messages[-1],
    ]

    session = SimpleNamespace(id="sess-1", owner="tester", project_id=None)
    authority = RequestAuthority(owner="tester", session_id="sess-1", request_id="req-1", workspace="/tmp")
    combined = validate_raw_history(
        incoming,
        history_session=session,
        authority=authority,
        load_persisted=lambda: [dict(m) for m in session_messages],
    )

    roles = [m["role"] for m in combined]
    first_non_sys = next(i for i, r in enumerate(roles) if r != "system")
    assert all(r != "system" for r in roles[first_non_sys:]), roles

    # Existing system prompt stays first; new system prompts are deduplicated.
    sys_contents = [m["content"] for m in combined if m["role"] == "system"]
    assert sys_contents[0] == "Base system prompt."
    assert sys_contents.count(UNTRUSTED_CONTEXT_POLICY) == 1
    assert "You are Odysseus." in sys_contents

    # Turn 1 entity ("Leo") and Turn 3 user prompt must both appear once.
    user_contents = [m["content"] for m in combined if m["role"] == "user"]
    assert sum("Leo" in c for c in user_contents) == 1
    assert sum("What phrase can I say to him" in c for c in user_contents) == 1


def test_validate_raw_history_handles_unhashable_system_content():
    session_messages = [
        {"role": "system", "content": [{"type": "text", "text": "Base"}]},
        {"role": "user", "content": "Hello"},
    ]
    incoming = [
        {"role": "system", "content": [{"type": "text", "text": "Extra"}]},
        {"role": "user", "content": "World"},
    ]
    session = SimpleNamespace(id="sess-1", owner="tester", project_id=None)
    authority = RequestAuthority(owner="tester", session_id="sess-1", request_id="req-1", workspace="/tmp")
    combined = validate_raw_history(
        incoming,
        history_session=session,
        authority=authority,
        load_persisted=lambda: [dict(m) for m in session_messages],
    )
    assert [m["role"] for m in combined[:2]] == ["system", "system"]


def test_inline_thinking_stream_preserves_stray_closing_tag():
    stream = _InlineThinkingStream()
    parts = stream.feed(
        "Let me think about Leo.</think>Try saying: 'I see you wanted to win.'",
        final=True,
    )
    emitted_visible = "".join(text for text, is_think in parts if not is_think)
    assert "</think>" in emitted_visible

    extracted = _extract_thinking_meta(emitted_visible)
    assert extracted is not None
    assert "Let me think about Leo." in extracted["thinking"]
    assert extracted["reply"] == "Try saying: 'I see you wanted to win.'"


def test_extract_thinking_meta_merges_leading_blocks_and_skips_code():
    text = "<think>First check.</think> <think>Second check.</think>Final answer."
    extracted = _extract_thinking_meta(text)
    assert extracted is not None
    assert "First check." in extracted["thinking"]
    assert "Second check." in extracted["thinking"]
    assert extracted["reply"] == "Final answer."

    # Must not strip literal <think> tags inside prose/code examples.
    code_example = "Use `<think>...</think>` in templates:\n```xml\n<think>example</think>\n```"
    assert _extract_thinking_meta(code_example) is None


def test_wire_payload_thinking_toggle_and_top_k_passthrough():
    url = "http://127.0.0.1:8080/v1/chat/completions"
    model = "Qwen3.5-9B-Q4_K_M.gguf"
    messages = [
        {"role": "system", "content": "You are helpful."},
        {"role": "user", "content": "Hello"},
    ]

    def fake_apply_sampling(payload, _url, _model):
        payload["temperature"] = 0.6
        payload["top_p"] = 0.95
        payload["top_k"] = 20
        payload["min_p"] = 0.0
        payload["presence_penalty"] = 0.5
        payload["repeat_penalty"] = 1.05

    with patch.object(model_customization, "apply_sampling", side_effect=fake_apply_sampling):
        payload_on = _openai_stream_payload(
            url, url, "local", model, messages, 0.6, 512,
            None, "sess-1", False, "on",
        )
        payload_off = _openai_stream_payload(
            url, url, "local", model, messages, 0.6, 512,
            None, "sess-1", False, "off",
        )

    assert payload_on["chat_template_kwargs"] == {"enable_thinking": True}
    assert payload_off["chat_template_kwargs"] == {"enable_thinking": False}
    for p in (payload_on, payload_off):
        assert p["top_k"] == 20
        assert p["min_p"] == 0.0
        assert p["top_p"] == 0.95
        assert p["presence_penalty"] == 0.5
        assert p["repeat_penalty"] == 1.05
        assert p["temperature"] == 0.6


def test_ollama_v1_respects_explicit_thinking_mode_on():
    url = "http://127.0.0.1:11434/v1/chat/completions"
    model = "qwen3.5:9b"
    messages = [{"role": "user", "content": "Hello"}]

    payload_on = _openai_stream_payload(
        url, url, "ollama", model, messages, 0.6, 512,
        None, "sess-1", False, "on",
    )
    payload_off = _openai_stream_payload(
        url, url, "ollama", model, messages, 0.6, 512,
        None, "sess-1", False, "off",
    )

    assert "think" not in payload_on
    assert payload_off.get("think") is False
