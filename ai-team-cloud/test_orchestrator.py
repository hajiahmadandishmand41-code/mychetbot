import unittest
from pathlib import Path

import main


class AgentRoutingTests(unittest.TestCase):
    def test_team_routing_does_not_spend_a_model_call_on_json_selection(self):
        source = Path("main.py").read_text(encoding="utf-8")
        team_source = source.split("def run_code_managed_team(", 1)[1].split(
            "\\ndef session_token_from_header", 1
        )[0]
        self.assertIn("heuristic_specialist_selection(message)", team_source)
        self.assertNotIn("router_prompt", team_source)
        self.assertNotIn("router_answer", team_source)

    def test_parser_accepts_only_known_specialists_and_deduplicates(self):
        raw = (
            '{"specialists":["Security Auditor","unknown","Security Auditor",'
            '"Programmer","Research Analyst","Quality Engineer"]}'
        )
        self.assertEqual(
            main.parse_specialist_selection(raw),
            ["Security Auditor", "Programmer", "Research Analyst"],
        )

    def test_parser_rejects_malformed_json(self):
        self.assertEqual(main.parse_specialist_selection("not json"), [])

    def test_parser_caps_specialists_at_three(self):
        raw = (
            '{"specialists":["Research Analyst","Software Architect",'
            '"Programmer","Security Auditor","Quality Engineer"]}'
        )
        self.assertEqual(
            len(main.parse_specialist_selection(raw)),
            main.MAX_SPECIALISTS_PER_TASK,
        )

    def test_heuristic_selects_relevant_roles(self):
        selected = main.heuristic_specialist_selection(
            "برای بررسی امنیت اسکریپت پایتون و پیدا کردن آسیب‌پذیری‌ها کمک کن"
        )
        self.assertIn("Programmer", selected)
        self.assertIn("Security Auditor", selected)
        self.assertLessEqual(len(selected), 3)

    def test_model_route_is_fixed_to_free_router(self):
        self.assertEqual(main.OPENROUTER_MODEL, "openrouter/free")
        self.assertFalse(hasattr(main, "selected_zero_price_model"))

    def test_no_specialist_requires_tool_calling(self):
        source = Path("main.py").read_text(encoding="utf-8")
        self.assertIn("def run_specialist", source)
        self.assertNotIn("tools=", source)

    def test_model_response_supports_text_parts_and_logs_empty_metadata(self):
        source = Path("main.py").read_text(encoding="utf-8")
        self.assertIn("elif isinstance(content, list):", source)
        self.assertIn("finish_reason=%s", source)
        self.assertIn("content_type=%s", source)


if __name__ == "__main__":
    unittest.main()
