from pathlib import Path


APP_JS = Path("static/app.js")


def _slice(source, start_marker, end_marker):
    start = source.index(start_marker)
    end = source.index(end_marker, start)
    return source[start:end]


def test_new_chat_prefers_default_model_before_pending_and_current():
    source = APP_JS.read_text(encoding="utf-8")
    helper = _slice(
        source,
        "async function _createDirectChatFromPreferredModel(",
        "// ============================================",
    )

    default_pos = helper.index("const dc = await _refreshDefaultChat();")
    assert default_pos < helper.index("sessionModule.getPendingChat")
    assert default_pos < helper.index("current.endpoint_url")
    assert default_pos < helper.index("const withModel = sessions.filter")
    assert "force: true" in helper
    assert "preservePendingWorkspace: false" in helper


def test_new_chat_resets_tool_prefs_to_default():
    source = APP_JS.read_text(encoding="utf-8")
    reset_helper = _slice(
        source,
        "function resetToolPrefsToDefault(",
        "function applyModeToToggles(",
    )
    shared_handler = _slice(
        source,
        "async function _handleNewChatAction",
        "// New session button on icon rail",
    )

    assert "delete state[_modeKey(stateKey, 'agent')];" in reset_helper
    assert "delete state[_modeKey(stateKey, 'chat')];" in reset_helper
    assert "applyModeToToggles(" in reset_helper
    assert "resetToolPrefsToDefault();" in shared_handler


def test_send_button_newchat_mode_delegates_to_shared_new_chat_action():
    source = APP_JS.read_text(encoding="utf-8")
    handler = _slice(
        source,
        "if (!hasText && !hasFiles && sendBtn.dataset.mode === 'newchat')",
        "// If input is empty and STT is enabled",
    )

    assert "el('rail-new-session')" in handler
    assert "sessionModule.createDirectChat" not in handler


def test_desktop_new_chat_actions_use_shared_preference_helper():
    source = APP_JS.read_text(encoding="utf-8")

    shared_handler = _slice(
        source,
        "async function _handleNewChatAction",
        "// New session button on icon rail",
    )
    rail_handler = _slice(
        source,
        "// New session button on icon rail",
        "// Mobile new chat button",
    )
    brand_handler = _slice(
        source,
        "// Logo click \u2192 new chat",
        "const sidebarNewChatBtn = el('sidebar-new-chat-btn');",
    )

    assert "if (preferModel && await _createDirectChatFromPreferredModel(" in shared_handler
    assert "await _handleNewChatAction();" in rail_handler
    assert "await _handleNewChatAction();" in brand_handler
    assert "const dc = await _refreshDefaultChat();" not in rail_handler
    assert "const dc = await _refreshDefaultChat();" not in brand_handler
