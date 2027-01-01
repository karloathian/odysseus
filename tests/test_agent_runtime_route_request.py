"""Direct contract of trim_route_request_messages (extracted from the loop)."""
import ast
import copy
import inspect

import pytest

from src.agent_runtime import route_request
from src.agent_runtime.route_request import (
    MIN_MESSAGE_BUDGET_TOKENS,
    ContextWindowTooSmallForToolsError,
    trim_route_request_messages,
)

URL, MODEL = "https://unknown.invalid/v1", "unknown-model-x"


def _text(message):
    content = message.get("content", "")
    return content if isinstance(content, str) else " ".join(
        part.get("text", "") for part in content if isinstance(part, dict))


def _estimate(messages):
    return sum(len(_text(m)) // 4 + 4 for m in messages)


def _trim(messages, *, budget=100000, last_user="the question", context_length=4096,
          max_tokens=1024, runtime=None, lengths=None, get_setting=None, estimate=_estimate):
    lengths = {} if lengths is None else lengths
    settings = {"agent_input_token_budget": budget}
    result = trim_route_request_messages(
        URL, MODEL, messages,
        last_user=last_user, context_length=context_length, max_tokens=max_tokens,
        client_runtime_context=runtime, route_context_lengths=lengths,
        get_setting=get_setting or (lambda key, default=None: settings.get(key, default)),
        estimate_tokens=estimate, message_text=_text)
    return result, lengths


@pytest.fixture
def model_window(monkeypatch):
    """Pin the model-table lookup; it is a collaborator, not the unit under test."""
    import src.model_context as model_context

    def pin(window):
        monkeypatch.setattr(
            model_context, "budget_context_for_model",
            lambda url, model, fallback=0: window)
    pin(4096)
    return pin


def _conversation():
    return [
        {"role": "system", "content": "sys", "_protected": True},
        {"role": "user", "content": "old " + "o" * 800},
        {"role": "assistant", "content": "older answer " + "a" * 800},
        {"role": "user", "content": "the question"},
    ]


def test_module_does_not_import_the_agent_loop():
    tree = ast.parse(inspect.getsource(route_request))
    imported = {
        node.module if isinstance(node, ast.ImportFrom) else alias.name
        for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom))
        for alias in (node.names if isinstance(node, ast.Import) else [None])
    }
    assert not any(name and name.startswith("src.agent_loop") for name in imported)


def test_disabled_budget_returns_copies_without_protection_markers():
    messages = _conversation()
    original = copy.deepcopy(messages)

    result, _ = _trim(messages, budget=0)

    assert [m["content"] for m in result] == [m["content"] for m in original]
    assert all("_protected" not in m for m in result)
    assert messages == original  # the caller's messages are not mutated
    assert result[0] is not messages[0]


def test_resolved_context_window_is_recorded_for_the_route(model_window):
    _, lengths = _trim(_conversation())

    assert lengths == {(URL, MODEL): 4096}


@pytest.mark.parametrize("model, window, expected", [
    (4096, 2048, 2048),   # a tighter runtime window wins
    (4096, 8192, 4096),   # a looser one never raises the budget
    (0, 2048, 2048),      # unknown model window falls back to the runtime window
    (4096, None, 4096),
    (4096, "garbage", 4096),
    (4096, -5, 4096),
])
def test_runtime_context_window_never_budgets_above_the_tighter_limit(
        model_window, model, window, expected):
    model_window(model)
    runtime = None if window is None else {"model_context_window": window}

    _, lengths = _trim(_conversation(), runtime=runtime)

    assert lengths[(URL, MODEL)] == expected


def test_tight_budget_drops_optional_history_but_keeps_the_direct_request(model_window):
    messages = _conversation()

    result, _ = _trim(messages, budget=200, context_length=4096)

    assert result[-1]["content"] == "the question"
    assert len(result) < len(messages)
    assert all("_protected" not in m for m in result)


def test_direct_user_turn_is_restored_when_it_is_missing_from_the_trimmed_request(model_window):
    messages = [m for m in _conversation() if m["content"] != "the question"]

    result, _ = _trim(messages, last_user="what the user actually asked")

    assert result[-1] == {"role": "user", "content": "what the user actually asked"}



def test_restoring_the_direct_user_turn_does_not_log_its_text(model_window, caplog):
    # SEC 996e7a1e keeps the user's words out of this warning; Harness moved it here.
    messages = [m for m in _conversation() if m["content"] != "the question"]

    with caplog.at_level("WARNING", logger=route_request.logger.name):
        result, _ = _trim(messages, last_user="private-request-fixture")

    assert result[-1] == {"role": "user", "content": "private-request-fixture"}
    assert "lost direct user turn" in caplog.text
    assert "private-request-fixture" not in caplog.text

def test_untrusted_external_user_text_does_not_count_as_the_direct_request(model_window):
    messages = _conversation()[:-1] + [{
        "role": "user", "content": "what the user actually asked",
        "metadata": {"trusted": False, "source": "web_fetch"},
    }]

    result, _ = _trim(messages, last_user="what the user actually asked")

    # The external block is dropped and the real turn restored in its place.
    assert result[-1] == {"role": "user", "content": "what the user actually asked"}
    assert not any((m.get("metadata") or {}).get("source") == "web_fetch" for m in result)


def test_any_failure_degrades_to_the_untrimmed_messages_without_markers(model_window):
    def broken_settings(key, default=None):
        raise RuntimeError("settings unavailable")

    messages = _conversation()

    result, _ = _trim(messages, get_setting=broken_settings)

    assert [m["content"] for m in result] == [m["content"] for m in messages]
    assert all("_protected" not in m for m in result)


def test_estimator_failure_degrades_the_same_way(model_window):
    def broken_estimate(messages):
        raise ValueError("cannot estimate")

    result, _ = _trim(_conversation(), estimate=broken_estimate)

    assert len(result) == len(_conversation())


# --- is_direct_conversation_message -----------------------------------------
@pytest.mark.parametrize("message, expected", [
    ({"role": "user", "content": "hi"}, True),
    ({"role": "assistant", "content": "hello"}, True),
    ({"role": "system", "content": "sys"}, False),
    ({"role": "tool", "content": "out"}, False),
    ({"role": "user", "content": "x", "_agent_injected": True}, False),
    ({"role": "user", "content": "x", "metadata": {"trusted": False, "source": "web_fetch"}}, False),
    # Untrusted without a source, or an explicitly trusted flag, is still a real turn.
    ({"role": "user", "content": "x", "metadata": {"trusted": False}}, True),
    ({"role": "user", "content": "x", "metadata": {"trusted": True, "source": "web_fetch"}}, True),
    ({"role": "user", "content": "x", "metadata": None}, True),
    ("not a dict", False),
    (None, False),
])
def test_is_direct_conversation_message(message, expected):
    assert route_request.is_direct_conversation_message(message) is expected


# --- runtime_candidate -------------------------------------------------------
def test_runtime_candidate_rewrites_only_the_url(monkeypatch):
    import src.endpoint_resolver as resolver
    monkeypatch.setattr(resolver, "_rewrite_docker_host_for_native_runtime",
                        lambda url: url.replace("host.docker.internal", "127.0.0.1"))

    result = route_request.runtime_candidate(
        ("http://host.docker.internal:8000/v1", "m", {"Authorization": "Bearer t"}))

    assert result == ("http://127.0.0.1:8000/v1", "m", {"Authorization": "Bearer t"})


def test_runtime_candidate_survives_a_failing_rewrite(monkeypatch):
    import src.endpoint_resolver as resolver

    def broken(url):
        raise RuntimeError("resolver unavailable")
    monkeypatch.setattr(resolver, "_rewrite_docker_host_for_native_runtime", broken)

    candidate = ("http://example.invalid/v1", "m", None)

    assert route_request.runtime_candidate(candidate) == candidate


def test_tool_schema_reservation_reduces_message_budget(model_window, monkeypatch):
    from src import context_compactor
    from src.model_context import estimate_tokens
    windows = []
    monkeypatch.setattr(context_compactor, 'trim_for_context',
        lambda messages, window, reserve_tokens: windows.append((window, reserve_tokens)) or list(messages))
    options = dict(last_user='the question', context_length=4096, max_tokens=512,
        client_runtime_context=None, route_context_lengths={},
        get_setting=lambda key, default=None: default,
        estimate_tokens=estimate_tokens, message_text=lambda m: m.get('content', ''))
    route_request.trim_route_request_messages(URL, MODEL, _conversation(), **options)
    route_request.trim_route_request_messages(URL, MODEL, _conversation(), tool_schema_tokens=500, **options)
    assert windows[0][0] - windows[1][0] == 500
    assert windows[0][1] == windows[1][1]


def test_auto_small_window_retains_affordable_native_exchange(model_window):
    from src.model_context import estimate_tokens

    model_window(4096)
    messages = [
        dict(role="system", content="s" * 2200),
        dict(role="user", content="the question"),
        dict(role="assistant", content=None, tool_calls=[
            dict(id="r", type="function", function=dict(name="read_file", arguments="{}"))]),
        dict(role="tool", tool_call_id="r", content="basalt"),
    ]
    def project(budget, output=1024, schema=1000):
        return trim_route_request_messages(
            URL, MODEL, messages, last_user="the question", context_length=4096,
            max_tokens=output, client_runtime_context=None, route_context_lengths={},
            get_setting=lambda k, d: budget if k == "agent_input_token_budget" else d,
            estimate_tokens=estimate_tokens, message_text=_text, tool_schema_tokens=schema)
    # 4096 - 1024(out) - 1024(margin) - 1000(schema) = 1048 >= MIN_MESSAGE_BUDGET_TOKENS
    assert project(6000) == messages
    # Explicit budget 1500 is clamped to available_for_messages (1048), still affordable here
    assert project(1500) == messages
    assert project(6000, 0) == messages
    # Output=2048 leaves -176 tokens for messages -> hard overflow
    with pytest.raises(ContextWindowTooSmallForToolsError):
        project(6000, 2048, schema=1200)


def test_restore_clipped_request_in_place_with_original_media(model_window):
    question = "context " * 750
    direct = {"role": "user", "content": [{"type": "text", "text": question},
              {"type": "image_url", "image_url": {"url": "fixture"}}]}
    messages = [dict(role="system", content="system"), direct,
                dict(role="assistant", content=None, tool_calls=[
                    dict(id="r", type="function", function=dict(name="read_file", arguments="{}"))]),
                dict(role="tool", tool_call_id="r", content="basalt")]
    original = copy.deepcopy(messages)
    from src.model_context import estimate_tokens
    result, _ = _trim(messages, budget=1200, last_user=question, estimate=estimate_tokens)
    assert [m["role"] for m in result] == ["system", "user", "assistant", "tool"]
    assert result[1] == direct and result[-1]["content"] == "basalt"
    assert messages == original


def test_request_estimate_counts_retained_reasoning():
    from src.model_context import estimate_tokens, estimate_text_tokens
    msg = dict(role="assistant", content=None)
    assert estimate_tokens([{**msg, "reasoning_content": "chain " * 400}]) == (
        estimate_tokens([msg]) + estimate_text_tokens("chain " * 400))


def test_unknown_context_does_not_collapse_when_tool_schema_exceeds_fallback_budget(
    model_window, monkeypatch
):
    from src import context_compactor
    from src.model_context import estimate_tokens

    model_window(0)
    windows = []
    orig_trim = context_compactor.trim_for_context

    def spy_trim(messages, window, reserve_tokens):
        windows.append((window, reserve_tokens))
        return orig_trim(messages, window, reserve_tokens=reserve_tokens)

    monkeypatch.setattr(context_compactor, "trim_for_context", spy_trim)

    messages = [
        {"role": "system", "content": "sys", "_protected": True},
        {"role": "user", "content": "prior question"},
        {"role": "assistant", "content": "prior answer"},
        {"role": "user", "content": "the question"},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "t1", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}
        ]},
        {"role": "tool", "tool_call_id": "t1", "content": "tool result payload"},
    ]

    result = trim_route_request_messages(
        URL,
        MODEL,
        messages,
        last_user="the question",
        context_length=0,
        max_tokens=1024,
        client_runtime_context=None,
        route_context_lengths={},
        get_setting=lambda key, default=None: default,
        estimate_tokens=estimate_tokens,
        message_text=_text,
        tool_schema_tokens=10000,
    )

    assert len(windows) == 1
    trim_window, reserve_tokens = windows[0]
    assert trim_window >= 6000
    assert reserve_tokens == 1024
    assert [m["role"] for m in result] == [
        "system", "user", "assistant", "user", "assistant", "tool"
    ]
    assert result[1]["content"] == "prior question"
    assert result[-1]["content"] == "tool result payload"


def test_context_notes_tokens_accounted_separately_from_tool_schema_tokens(
    model_window, monkeypatch
):
    from src import context_compactor
    from src.model_context import estimate_tokens

    windows = []
    monkeypatch.setattr(
        context_compactor,
        "trim_for_context",
        lambda messages, window, reserve_tokens: windows.append((window, reserve_tokens)) or list(messages),
    )
    model_window(8192)
    options = dict(
        last_user="the question",
        context_length=8192,
        max_tokens=512,
        client_runtime_context=None,
        route_context_lengths={},
        get_setting=lambda key, default=None: default,
        estimate_tokens=estimate_tokens,
        message_text=lambda m: m.get("content", ""),
    )
    trim_route_request_messages(URL, MODEL, _conversation(), **options)
    trim_route_request_messages(URL, MODEL, _conversation(), context_notes_tokens=0, **options)
    trim_route_request_messages(URL, MODEL, _conversation(), context_notes_tokens=300, **options)
    trim_route_request_messages(URL, MODEL, _conversation(), tool_schema_tokens=500, **options)
    trim_route_request_messages(
        URL, MODEL, _conversation(), tool_schema_tokens=500, context_notes_tokens=300, **options
    )

    assert windows[0] == windows[1]  # omitting context_notes_tokens matches 0
    assert windows[0][0] - windows[2][0] == 300
    assert windows[0][0] - windows[3][0] == 500
    assert windows[0][0] - windows[4][0] == 800
    assert all(reserve == windows[0][1] for _, reserve in windows)


def test_auto_small_window_includes_context_notes_tokens_in_affordability(model_window):
    from src.model_context import estimate_tokens

    model_window(4096)
    messages = [
        dict(role="system", content="s" * 2200),
        dict(role="user", content="the question"),
        dict(role="assistant", content=None, tool_calls=[
            dict(id="r", type="function", function=dict(name="read_file", arguments="{}"))]),
        dict(role="tool", tool_call_id="r", content="basalt"),
    ]

    def project(notes_tokens=0, schema_tokens=1000):
        return trim_route_request_messages(
            URL, MODEL, messages, last_user="the question", context_length=4096,
            max_tokens=1024, client_runtime_context=None, route_context_lengths={},
            get_setting=lambda k, d: 6000 if k == "agent_input_token_budget" else d,
            estimate_tokens=estimate_tokens, message_text=_text,
            tool_schema_tokens=schema_tokens, context_notes_tokens=notes_tokens,
        )

    assert project(notes_tokens=0, schema_tokens=1000) == messages
    assert project(notes_tokens=1000, schema_tokens=0) == messages
    with pytest.raises(ContextWindowTooSmallForToolsError):
        project(notes_tokens=1500, schema_tokens=1200)


def test_unknown_context_does_not_collapse_when_context_notes_exceed_fallback_budget(
    model_window, monkeypatch
):
    from src import context_compactor
    from src.model_context import estimate_tokens

    model_window(0)
    windows = []
    orig_trim = context_compactor.trim_for_context

    def spy_trim(messages, window, reserve_tokens):
        windows.append((window, reserve_tokens))
        return orig_trim(messages, window, reserve_tokens=reserve_tokens)

    monkeypatch.setattr(context_compactor, "trim_for_context", spy_trim)

    messages = [
        {"role": "system", "content": "sys", "_protected": True},
        {"role": "user", "content": "prior question"},
        {"role": "assistant", "content": "prior answer"},
        {"role": "user", "content": "the question"},
    ]

    result = trim_route_request_messages(
        URL,
        MODEL,
        messages,
        last_user="the question",
        context_length=0,
        max_tokens=1024,
        client_runtime_context=None,
        route_context_lengths={},
        get_setting=lambda key, default=None: default,
        estimate_tokens=estimate_tokens,
        message_text=_text,
        tool_schema_tokens=10000,
        context_notes_tokens=10000,
    )

    assert len(windows) == 1
    trim_window, reserve_tokens = windows[0]
    assert trim_window >= 6000
    assert reserve_tokens == 1024
    assert [m["role"] for m in result] == ["system", "user", "assistant", "user"]


# --- Phase 1: Soft-overflow headroom borrowing & hard-overflow route error ---


def test_min_message_budget_constant():
    assert MIN_MESSAGE_BUDGET_TOKENS == 1024


def test_soft_overflow_auto_budget_borrows_from_unused_headroom(model_window, monkeypatch):
    from src import context_compactor
    from src.model_context import estimate_tokens

    # 8192 window: conservative heuristic = int(8192 * 0.40) = 3276
    # safety_margin(8192) = 1024, max_tokens = 1024, schema = 2500
    # effective_budget - reserved_overhead = 3276 - 2500 = 776 < 1024 (soft overflow!)
    # available_for_messages = 8192 - 1024 - 1024 - 2500 = 3644 >= 1024
    model_window(8192)
    windows = []
    orig_trim = context_compactor.trim_for_context

    def spy_trim(messages, window, reserve_tokens):
        windows.append((window, reserve_tokens))
        return orig_trim(messages, window, reserve_tokens=reserve_tokens)

    monkeypatch.setattr(context_compactor, "trim_for_context", spy_trim)

    messages = [
        {"role": "system", "content": "sys", "_protected": True},
        {"role": "user", "content": "prior question " + "p" * 400},
        {"role": "assistant", "content": "prior answer " + "a" * 400},
        {"role": "user", "content": "the question"},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "t1", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}
        ]},
        {"role": "tool", "tool_call_id": "t1", "content": "tool result payload"},
    ]

    result = trim_route_request_messages(
        URL, MODEL, messages,
        last_user="the question",
        context_length=8192,
        max_tokens=1024,
        client_runtime_context=None,
        route_context_lengths={},
        get_setting=lambda key, default=None: default,  # auto budget
        estimate_tokens=estimate_tokens,
        message_text=_text,
        tool_schema_tokens=2500,
    )

    assert len(windows) == 1
    trim_window, reserve_tokens = windows[0]
    assert trim_window >= MIN_MESSAGE_BUDGET_TOKENS
    assert [m["role"] for m in result] == [
        "system", "user", "assistant", "user", "assistant", "tool"
    ]
    assert result[1]["content"].startswith("prior question")
    assert result[-1]["content"] == "tool result payload"


def test_soft_overflow_explicit_budget_clamps_to_available_headroom(model_window, monkeypatch):
    from src import context_compactor
    from src.model_context import estimate_tokens

    # 8192 window: explicit budget = 4000, schema = 3500
    # effective_budget - reserved_overhead = 4000 - 3500 = 500 < 1024 (soft overflow)
    # available_for_messages = 8192 - 1024 - 1024 - 3500 = 2644 >= 1024
    # Explicit budget clamped to min(4000, 2644) = 2644 (not 1!)
    model_window(8192)
    windows = []
    monkeypatch.setattr(
        context_compactor,
        "trim_for_context",
        lambda messages, window, reserve_tokens: windows.append((window, reserve_tokens)) or list(messages),
    )

    trim_route_request_messages(
        URL, MODEL, _conversation(),
        last_user="the question",
        context_length=8192,
        max_tokens=1024,
        client_runtime_context=None,
        route_context_lengths={},
        get_setting=lambda key, default=None: 4000 if key == "agent_input_token_budget" else default,
        estimate_tokens=estimate_tokens,
        message_text=_text,
        tool_schema_tokens=3500,
    )

    assert len(windows) == 1
    trim_window, reserve_tokens = windows[0]
    assert trim_window == 2644 + reserve_tokens


def test_hard_overflow_raises_context_window_too_small_for_tools_error(model_window):
    from src.agent_runtime.canonical_errors import RunValidationError
    from src.model_context import estimate_tokens

    model_window(4096)
    # available_for_messages = 4096 - 1024(max_tokens) - 1024(safety) - 2000(schema) = 48 < 1024
    with pytest.raises(ContextWindowTooSmallForToolsError) as exc_info:
        trim_route_request_messages(
            URL, "small-local-model", _conversation(),
            last_user="the question",
            context_length=4096,
            max_tokens=1024,
            client_runtime_context=None,
            route_context_lengths={},
            get_setting=lambda key, default=None: default,
            estimate_tokens=estimate_tokens,
            message_text=_text,
            tool_schema_tokens=2000,
        )

    err = exc_info.value
    assert isinstance(err, RunValidationError)
    assert err.model == "small-local-model"
    assert err.context_length == 4096
    assert err.tool_schema_tokens == 2000
    assert err.available_for_messages == 48
    assert err.fallback_eligible is True
    msg = str(err)
    assert "small-local-model" in msg
    assert "4096" in msg
    assert "2000" in msg
    assert "num_ctx" in msg
    assert "disable" in msg.lower()
    assert "switch" in msg.lower()


def test_hard_overflow_accounts_for_multimodal_image_tokens(model_window):
    from src.model_context import estimate_tokens

    model_window(4096)
    messages = [
        {"role": "user", "content": [
            {"type": "text", "text": "the question"},
            {"type": "image_url", "image_url": {"url": "https://example.invalid/a.png"}},
        ]},
    ]
    # 4096 - 512(out) - 1024(safety) - 600(schema) - 1024(image) = 936 < 1024
    with pytest.raises(ContextWindowTooSmallForToolsError) as exc_info:
        trim_route_request_messages(
            URL, "vision-4k", messages,
            last_user="the question",
            context_length=4096,
            max_tokens=512,
            client_runtime_context=None,
            route_context_lengths={},
            get_setting=lambda key, default=None: default,
            estimate_tokens=estimate_tokens,
            message_text=_text,
            tool_schema_tokens=600,
        )

    assert exc_info.value.available_for_messages == 936


def test_hard_overflow_explicit_budget_raises_instead_of_wiping_history(model_window):
    from src.model_context import estimate_tokens

    model_window(4096)
    with pytest.raises(ContextWindowTooSmallForToolsError) as exc_info:
        trim_route_request_messages(
            URL, "small-explicit", _conversation(),
            last_user="the question",
            context_length=4096,
            max_tokens=1024,
            client_runtime_context=None,
            route_context_lengths={},
            get_setting=lambda key, default=None: 3000 if key == "agent_input_token_budget" else default,
            estimate_tokens=estimate_tokens,
            message_text=_text,
            tool_schema_tokens=1500,
        )

    assert exc_info.value.available_for_messages == 4096 - 1024 - 1024 - 1500


def test_explicit_budget_clamped_to_available_for_messages_when_overhead_present(
    model_window, monkeypatch
):
    from src import context_compactor
    from src.model_context import estimate_tokens

    # 16384 window, max_tokens=4096, safety_margin=1024, tool_schema_tokens=2000
    # available_for_messages = 16384 - 4096 - 1024 - 2000 = 9264
    # Explicit user budget = 16000 -> effective_budget - overhead = 14000 >= MIN
    # Must still be clamped to available_for_messages (9264), NOT 14000.
    model_window(16384)
    windows = []
    monkeypatch.setattr(
        context_compactor,
        "trim_for_context",
        lambda messages, window, reserve_tokens: windows.append((window, reserve_tokens)) or list(messages),
    )

    trim_route_request_messages(
        URL,
        MODEL,
        _conversation(),
        last_user="the question",
        context_length=16384,
        max_tokens=4096,
        client_runtime_context=None,
        route_context_lengths={},
        get_setting=lambda key, default=None: 16000 if key == "agent_input_token_budget" else default,
        estimate_tokens=estimate_tokens,
        message_text=_text,
        tool_schema_tokens=2000,
    )

    assert len(windows) == 1
    trim_window, reserve_tokens = windows[0]
    assert trim_window - reserve_tokens == 9264
