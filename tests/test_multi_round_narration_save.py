"""Verify _AgentRenderState handles multi-round narration resets and save content.

Loads the production _AgentRenderState class directly from routes/chat_routes.py
via AST isolation (matching tests/test_agent_render_ownership.py) without importing
app services or reimplementing the state machine.
Also runnable with `python tests/test_multi_round_narration_save.py`.
"""
import ast
from pathlib import Path
import unittest


CHAT_ROUTES_PATH = Path(__file__).resolve().parents[1] / "routes/chat_routes.py"
tree = ast.parse(CHAT_ROUTES_PATH.read_text(encoding="utf-8"))
node = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "_AgentRenderState")
namespace = {}
exec(compile(ast.Module(body=[node], type_ignores=[]), str(CHAT_ROUTES_PATH), "exec"), namespace)
State = namespace["_AgentRenderState"]


class MultiRoundNarrationSaveTests(unittest.TestCase):
    def test_single_round_normal_chat_keeps_content(self):
        state = State()
        event = state.consume({"delta": "Hello world."})
        self.assertEqual(event["render_owner"], "streamed")
        self.assertEqual(state.content, "Hello world.")

    def test_two_round_web_search_replaces_round_one_narration(self):
        state = State()
        state.consume({"delta": "I'll search for information about ghouls in the Fallout lore."})
        state.consume({"type": "agent_step", "round": 2})
        state.consume({"delta": "Based on the search results, here's what Fallout lore says about ghouls."})
        self.assertEqual(
            state.content,
            "Based on the search results, here's what Fallout lore says about ghouls.",
        )
        self.assertNotIn("I'll search", state.content)
        self.assertNotIn("lore.Based", state.content)

    def test_four_round_agent_loop_keeps_only_final_round(self):
        state = State()
        state.consume({"delta": "Round 1: checking the repository structure."})
        state.consume({"type": "agent_step", "round": 2})
        state.consume({"delta": "Round 2: reading the relevant source file."})
        state.consume({"type": "agent_step", "round": 3})
        state.consume({"delta": "Round 3: running the verification command."})
        state.consume({"type": "agent_step", "round": 4})
        state.consume({"delta": "Final synthesized answer."})
        self.assertEqual(state.content, "Final synthesized answer.")
        self.assertNotIn("Round 1", state.content)
        self.assertNotIn("Round 2", state.content)
        self.assertNotIn("Round 3", state.content)

    def test_agent_step_with_stage_does_not_wipe_content(self):
        state = State()
        state.consume({"delta": "Partial answer already streamed."})
        state.consume({"type": "agent_step", "round": 2, "stage": "thinking"})
        self.assertEqual(state.content, "Partial answer already streamed.")
        state.consume({"delta": " Continued."})
        self.assertEqual(state.content, "Partial answer already streamed. Continued.")

    def test_agent_step_empty_or_thinking_only_delta_preserves_prior_content(self):
        state = State()
        state.consume({"delta": "Round 1 answer."})
        state.consume({"type": "agent_step", "round": 2})
        state.consume({"delta": ""})
        state.consume({"delta": "thinking step", "thinking": True})
        self.assertEqual(state.content, "Round 1 answer.")
        state.consume({"delta": "Round 2 real answer."})
        self.assertEqual(state.content, "Round 2 real answer.")


if __name__ == "__main__":
    unittest.main()
