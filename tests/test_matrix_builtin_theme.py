from pathlib import Path

from src.theme_palette import (
    BACKGROUND_PATTERNS,
    THEME_PRESETS,
    normalize_theme_background,
)


ROOT = Path(__file__).resolve().parents[1]


def test_matrix_preset_and_pattern_registered_in_palette():
    assert "matrix" in THEME_PRESETS
    assert "matrix-rain" in BACKGROUND_PATTERNS


def test_matrix_and_matrix_rain_registered_in_backend_schemas_and_prompts():
    interaction = (ROOT / "src/ai_interaction.py").read_text(encoding="utf-8")
    schemas = (ROOT / "src/tool_schemas.py").read_text(encoding="utf-8")
    prompt_tools = (ROOT / "backend/agent/prompt_tools.py").read_text(encoding="utf-8")

    assert "blueprint, monolith, yoyo, matrix" in interaction
    assert '"matrix-rain"' in interaction
    assert "matrix-rain" in interaction

    assert "blueprint, monolith, yoyo, matrix" in schemas
    assert '"matrix-rain"' in schemas

    assert "blueprint, monolith, yoyo, matrix." in prompt_tools
    assert "matrix-rain" in prompt_tools


def test_normalize_theme_background_accepts_matrix_rain():
    result = normalize_theme_background({"pattern": "matrix-rain"}, "#00ff41")

    assert result["bgPattern"] == "matrix-rain"
    assert result["bgEffectColor"] == "#00ff41"


def test_matrix_and_matrix_rain_registered_in_frontend():
    theme_js = (ROOT / "static/js/theme.js").read_text(encoding="utf-8")
    css = (ROOT / "static/css/01-agent-chat.css").read_text(encoding="utf-8")
    html = (ROOT / "static/index.html").read_text(encoding="utf-8")

    assert "matrix:     { bg:'#030804'" in theme_js
    assert "matrix:     'matrix-rain'" in theme_js
    assert "matrix:     '#00ff41'" in theme_js
    assert "'bg-pattern-matrix-rain'" in theme_js
    assert "'matrix-rain': _initMatrixRain" in theme_js
    assert "#matrix-rain-canvas" in css
    assert "body.bg-pattern-matrix-rain" in css
    assert '<option value="matrix-rain">Matrix Rain</option>' in html
