"""Tests for ODYSSEUS_RESPECT_EXPLICIT_TEMPERATURE opt-in env var."""
import os
import unittest
from unittest.mock import patch

from src.agent_runtime.canonical_profiles import ExecutionProfile
from src.llm_core import _apply_local_generation_stability


class TestRespectExplicitTemperature(unittest.TestCase):
    def test_llm_core_default_forces_zero_for_ajax_local(self):
        payload = {"temperature": 0.7, "top_p": 0.9}
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ODYSSEUS_RESPECT_EXPLICIT_TEMPERATURE", None)
            _apply_local_generation_stability(
                payload, "http://127.0.0.1:8080/v1/chat/completions", "ajax-9b"
            )
        self.assertEqual(payload["temperature"], 0.0)
        self.assertEqual(payload["top_p"], 1.0)
        self.assertIn("stop", payload)

    def test_llm_core_respects_explicit_temp_when_env_enabled(self):
        payload = {"temperature": 0.7, "top_p": 0.9}
        with patch.dict(os.environ, {"ODYSSEUS_RESPECT_EXPLICIT_TEMPERATURE": "1"}):
            _apply_local_generation_stability(
                payload, "http://127.0.0.1:8080/v1/chat/completions", "ajax-9b"
            )
        self.assertEqual(payload["temperature"], 0.7)
        self.assertEqual(payload["top_p"], 0.9)
        self.assertIn("stop", payload)

    def test_llm_core_still_defaults_to_zero_when_temp_missing(self):
        payload = {}
        with patch.dict(os.environ, {"ODYSSEUS_RESPECT_EXPLICIT_TEMPERATURE": "1"}):
            _apply_local_generation_stability(
                payload, "http://127.0.0.1:8080/v1/chat/completions", "ajax-9b"
            )
        self.assertEqual(payload["temperature"], 0.0)
        self.assertEqual(payload["top_p"], 1.0)

    def test_canonical_profile_respects_explicit_temp_when_env_enabled(self):
        profile = ExecutionProfile(name="main", compact=True)
        options = {
            "model": "ajax-9b",
            "endpoint_url": "http://llama-cuda:8080/v1/chat/completions",
            "temperature": 0.7,
        }
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ODYSSEUS_RESPECT_EXPLICIT_TEMPERATURE", None)
            _, _, temp_default = profile.fixed_prompt(options, [])
        self.assertEqual(temp_default, 0.0)

        with patch.dict(os.environ, {"ODYSSEUS_RESPECT_EXPLICIT_TEMPERATURE": "true"}):
            _, _, temp_opt_in = profile.fixed_prompt(options, [])
        self.assertEqual(temp_opt_in, 0.7)


if __name__ == "__main__":
    unittest.main()
