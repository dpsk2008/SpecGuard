"""Tests for AST parameter type inference and Hypothesis strategy generation."""

import ast
import unittest

from hypothesis import HealthCheck, Phase, given, settings

from specguard.type_inference import infer_function_params, strategy_for_params


class TestTypeInference(unittest.TestCase):
    def test_infers_annotations_defaults_and_heuristics(self) -> None:
        src = (
            "def process(user_id: int, rate=0.5, tier='', items=None, count=1):\n"
            "    if items:\n"
            "        return items[0]\n"
            "    return tier.lower()\n"
        )
        node = ast.parse(src).body[0]
        assert isinstance(node, ast.FunctionDef)
        params = {p.name: p for p in infer_function_params(node)}

        self.assertEqual(params["user_id"].inferred_type, "int")
        self.assertEqual(params["user_id"].confidence, "annotation")

        self.assertEqual(params["rate"].inferred_type, "float")
        self.assertEqual(params["rate"].confidence, "default")

        self.assertEqual(params["tier"].inferred_type, "str")
        self.assertEqual(params["count"].inferred_type, "int")

        strategy = strategy_for_params(list(params.values()))
        samples = []

        @settings(max_examples=5, phases=[Phase.generate], suppress_health_check=list(HealthCheck), database=None)
        @given(strategy)
        def _check(sample):
            samples.append(sample)

        _check()
        self.assertTrue(len(samples) > 0)
        self.assertIsInstance(samples[0], dict)
        self.assertIn("user_id", samples[0])
        self.assertIsInstance(samples[0]["user_id"], int)


if __name__ == "__main__":
    unittest.main()
