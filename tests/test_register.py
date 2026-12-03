"""Unit tests for the register engine: parsing, numbers, units, verifiers."""

from __future__ import annotations

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import register  # noqa: E402


class ParsingTest(unittest.TestCase):
    """The register arrives as model text and must become typed rows."""

    def test_parses_fenced_object(self):
        """A code fence and trailing prose around the JSON are tolerated."""
        text = (
            "Here is the register:\n```json\n"
            '{"requirements": [{"id": "R1", "requirement": "Min egress 1200 mm",'
            ' "source": "spec.pdf", "locator": "A5", "threshold": "1,200",'
            ' "unit": "mm", "deliverable": "/app/out/memo.md", "verify": "number_present"}]}'
            "\n```\nLet me know if you need more."
        )
        rows = register.parse_register(text)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["threshold"], "1,200")
        self.assertEqual(rows[0]["verify"], "number_present")

    def test_parses_bare_list_and_infers_verifier(self):
        """A bare list works, and a threshold implies number_present."""
        rows = register.parse_register(
            '[{"requirement": "Area meets 1800 m2", "threshold": 1800}]'
        )
        self.assertEqual(rows[0]["id"], "R1")
        self.assertEqual(rows[0]["verify"], "number_present")

    def test_rejects_text_without_json(self):
        """Prose with no JSON raises, so the caller can retry."""
        with self.assertRaises(register.RegisterError):
            register.parse_register("I could not find any requirements.")

    def test_rejects_empty_register(self):
        """An object with no usable rows raises rather than returning []."""
        with self.assertRaises(register.RegisterError):
            register.parse_register('{"requirements": [{"id": "R1"}]}')


class NumberTest(unittest.TestCase):
    """Numbers are written by engineers, not by a serializer."""

    def test_parses_engineering_formats(self):
        """Thousands separators, units, and exponents all parse."""
        self.assertEqual(register.parse_number("1,200.5 mm"), 1200.5)
        self.assertEqual(register.parse_number("1.2e3"), 1200.0)
        self.assertEqual(register.parse_number(42), 42.0)

    def test_rounding_is_not_a_failure(self):
        """1200 vs 1,200.0 and 1204 (rounded) must compare equal."""
        self.assertTrue(register.same_number(1200.0, 1200))
        self.assertTrue(register.same_number(1204.0, 1200))
        self.assertFalse(register.same_number(1500.0, 1200))

    def test_nan_is_not_a_match(self):
        """A NaN or zero/inf result must compare false, never raise."""
        self.assertFalse(register.same_number(float("nan"), 1200.0))
        self.assertFalse(register.same_number(float("inf"), 1200.0))
        self.assertTrue(register.same_number(0.0, 0.0))

    def test_evaluate_is_sandboxed(self):
        """Arithmetic works; code execution does not."""
        self.assertEqual(register.evaluate("(1200*1.5)+340"), 2140.0)
        with self.assertRaises(ValueError):
            register.evaluate("__import__('os').system('true')")


class VerifierTest(unittest.TestCase):
    """Closure is decided by code, not by the model's opinion."""

    MEMO = "/app/out/memo.md"

    def rows(self, **overrides):
        """Builds one normalized row with sensible defaults."""
        row = {
            "id": "R1", "requirement": "Min egress 1200 mm", "source": "spec",
            "locator": "4.2", "threshold": "1200", "unit": "mm",
            "deliverable": self.MEMO, "expression": "", "expected": "",
            "verify": "number_present", "index": 0,
        }
        row.update(overrides)
        return [row]

    def test_missing_file_fails(self):
        """A declared deliverable that was never written is a failure."""
        checks = register.check(self.rows(verify="file_exists"), {})
        self.assertEqual(checks[0]["severity"], register.FAIL)

    def test_present_number_passes(self):
        """The threshold appearing in the deliverable closes the row."""
        checks = register.check(
            self.rows(), {self.MEMO: "Clear width 1,200 mm at the dock."}
        )
        self.assertEqual(checks[0]["severity"], register.PASS)

    def test_absent_number_fails(self):
        """A memo that never states the requirement leaves the row open."""
        checks = register.check(
            self.rows(), {self.MEMO: "Clear width looks adequate."}
        )
        self.assertEqual(checks[0]["severity"], register.FAIL)

    def test_zero_threshold_passes(self):
        """A zero threshold is a real value, not a missing one."""
        checks = register.check(
            self.rows(threshold="0", unit="mm"),
            {self.MEMO: "Permitted deviation is 0 mm."},
        )
        self.assertEqual(checks[0]["severity"], register.PASS)

    def test_arithmetic_mismatch_fails(self):
        """A formula that does not reproduce the stated value fails."""
        checks = register.check(
            self.rows(verify="arithmetic", expression="1200*1.5", expected="1700"),
            {},
        )
        self.assertEqual(checks[0]["severity"], register.FAIL)
        self.assertIn("1800", checks[0]["detail"])

    def test_manual_rows_never_block(self):
        """A row only a reader can judge warns instead of inventing a verdict."""
        checks = register.check(self.rows(verify="manual"), {})
        self.assertEqual(checks[0]["severity"], register.WARN)

    def test_mixed_units_warn(self):
        """Heavy imperial and metric mixing is flagged, not failed."""
        text = "600 mm pipe, 4 in valve, 300 mm duct, 2 ft drop, 12 mm rod, 3 psi"
        checks = register.unit_warnings({"/app/plan.md": text})
        self.assertTrue(checks and checks[0]["severity"] == register.WARN)

    def test_conversion_block_is_exempt(self):
        """A stated unit basis explains the mix, so no warning is raised."""
        text = "600 mm pipe, 4 in valve, 300 mm duct, 2 ft drop; conversion: 1 in = 25.4 mm"
        self.assertEqual(register.unit_warnings({"/app/plan.md": text}), [])

    def test_render_marks_open_items_first(self):
        """The final message leads with what is unresolved."""
        checks = register.check(self.rows(), {self.MEMO: "no width stated"})
        table = register.render_table(checks)
        self.assertIn("fail", table)
        self.assertIn("Min egress", table)


if __name__ == "__main__":
    unittest.main(verbosity=2)
