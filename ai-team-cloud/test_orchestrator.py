import unittest

import main


class AgentRoutingTests(unittest.TestCase):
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
        self.assertIn("def run_specialist", open("main.py", encoding="utf-8").read())
        source = open("main.py", encoding="utf-8").read()
        self.assertNotIn("tools=", source)


if __name__ == "__main__":
    unittest.main()
