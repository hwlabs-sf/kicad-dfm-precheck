"""Tests for dfm_check. Run with: python -m unittest -v"""

import json
import os
import subprocess
import sys
import tempfile
import unittest

import dfm_check

HERE = os.path.dirname(os.path.abspath(__file__))
PCB = os.path.join(HERE, "fixtures", "sample.kicad_pcb")
SCH = os.path.join(HERE, "fixtures", "sample.kicad_sch")


class ParserTests(unittest.TestCase):
    def test_nested_lists(self):
        root = dfm_check.parse_sexp('(a (b "x y") (c 1.5))')
        self.assertEqual(len(root), 1)
        self.assertEqual(root[0][0], "a")
        self.assertEqual(root[0][1], ["b", "x y"])
        self.assertEqual(root[0][2], ["c", "1.5"])

    def test_escaped_quote_and_paren_in_string(self):
        root = dfm_check.parse_sexp(r'(x "a \"quote\" and (paren)")')
        self.assertEqual(root[0][1], 'a "quote" and (paren)')

    def test_unbalanced_raises(self):
        with self.assertRaises(dfm_check.SexprError):
            dfm_check.parse_sexp("(a (b 1)")

    def test_stray_closing_paren_raises(self):
        with self.assertRaises(dfm_check.SexprError):
            dfm_check.parse_sexp("(a 1))")

    def test_unterminated_string_raises(self):
        with self.assertRaises(dfm_check.SexprError):
            dfm_check.parse_sexp('(a "unterminated)')


class BoardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = dfm_check.check_file(PCB)

    def test_counts(self):
        self.assertEqual(self.result.vias, 3)
        self.assertEqual(self.result.through_hole_pads, 2)
        self.assertEqual(self.result.symbols, 0)

    def test_via_annular_ring(self):
        hits = [f for f in self.result.findings if f.code == "DFM001"]
        self.assertEqual(len(hits), 1)
        self.assertIn("(30, 40)", hits[0].where)
        self.assertIn("0.100", hits[0].message)

    def test_through_hole_pad_annular_ring(self):
        hits = [f for f in self.result.findings if f.code == "DFM002"]
        self.assertEqual(len(hits), 1)
        self.assertIn("U2 pad A1", hits[0].where)

    def test_unconnected_nets(self):
        hits = {f.where: f.severity for f in self.result.findings if f.code == "DFM011"}
        self.assertEqual(hits["U2 pad A1"], "error")
        self.assertEqual(hits["R1 pad 2"], "warning")

    def test_tighter_limit_catches_more(self):
        strict = dfm_check.check_file(PCB, min_annular=0.18)
        vias = [f for f in strict.findings if f.code == "DFM001"]
        self.assertEqual(len(vias), 2)  # 0.100 and 0.150 mm both fail at 0.18 mm

    def test_fails_overall(self):
        self.assertFalse(self.result.ok)
        self.assertEqual(len(self.result.errors), 3)  # DFM001, DFM002, DFM011 (U2)
        self.assertEqual(len(self.result.warnings), 1)

    def test_combined_report_has_six_errors(self):
        merged = dfm_check.merge([self.result, dfm_check.check_file(SCH)])
        self.assertEqual(len(merged.errors), 6)
        self.assertEqual(merged.vias, 3)
        self.assertEqual(merged.symbols, 6)


class SchematicTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = dfm_check.check_file(SCH)

    def test_symbols_counted(self):
        self.assertEqual(self.result.symbols, 6)

    def test_placeholder_values(self):
        hits = {f.where: f.message for f in self.result.findings if f.code == "DFM010"}
        self.assertEqual(set(hits), {"R3", "C5", "R4"})
        self.assertIn("R_US", hits["R3"])
        self.assertIn("TBD", hits["R4"])

    def test_real_part_values_pass(self):
        self.assertNotIn("R1", {f.where for f in self.result.findings})
        self.assertNotIn("U1", {f.where for f in self.result.findings})


class CleanBoardTests(unittest.TestCase):
    CLEAN = """(kicad_pcb (version 20240108)
      (net 0 "")
      (footprint "Resistor_SMD:R_0402" (layer "F.Cu") (at 0 0)
        (property "Reference" "R1")
        (property "Value" "10k")
        (pad "1" smd roundrect (at 0 0) (size 0.6 0.7) (net 1 "GND"))
      )
      (via (at 1 1) (size 0.8) (drill 0.4) (layers "F.Cu" "B.Cu") (net 1))
    )"""

    def test_clean_board_passes(self):
        with tempfile.NamedTemporaryFile("w", suffix=".kicad_pcb", delete=False, encoding="utf-8") as tmp:
            tmp.write(self.CLEAN)
            path = tmp.name
        try:
            result = dfm_check.check_file(path)
        finally:
            os.unlink(path)
        self.assertTrue(result.ok)
        self.assertEqual(result.findings, [])
        self.assertIn("ready for fab review", dfm_check.render(result))

    def test_non_kicad_file_rejected(self):
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as tmp:
            tmp.write("(hello (world))")
            path = tmp.name
        try:
            with self.assertRaises(dfm_check.SexprError):
                dfm_check.check_file(path)
        finally:
            os.unlink(path)


class CliTests(unittest.TestCase):
    def run_cli(self, *args):
        return subprocess.run(
            [sys.executable, os.path.join(HERE, "dfm_check.py"), *args],
            capture_output=True,
            text=True,
            check=False,
        )

    def test_exit_one_on_errors(self):
        result = self.run_cli(PCB, SCH)
        self.assertEqual(result.returncode, 1)
        self.assertIn("6 error(s)", result.stdout)
        self.assertIn("DFM010", result.stdout)

    def test_json_output(self):
        result = self.run_cli(PCB, SCH, "--json")
        payload = json.loads(result.stdout)
        self.assertEqual(payload["verdict"], "fail")
        self.assertEqual(payload["counts"]["errors"], 6)
        codes = {f["code"] for f in payload["findings"]}
        self.assertEqual(codes, {"DFM001", "DFM002", "DFM010", "DFM011"})

    def test_strict_treats_warnings_as_failure(self):
        with tempfile.NamedTemporaryFile("w", suffix=".kicad_pcb", delete=False, encoding="utf-8") as tmp:
            tmp.write(
                '(kicad_pcb (version 20240108) (net 0 "")'
                ' (footprint "X" (layer "F.Cu") (property "Reference" "R1")'
                '   (pad "2" smd rect (at 0 0) (size 1 1) (net 3 "unconnected-(R1-Pad2)"))))'
            )
            path = tmp.name
        try:
            self.assertEqual(self.run_cli(path).returncode, 0)
            self.assertEqual(self.run_cli(path, "--strict").returncode, 1)
        finally:
            os.unlink(path)

    def test_missing_file_exits_two(self):
        result = self.run_cli(os.path.join(HERE, "nope.kicad_pcb"))
        self.assertEqual(result.returncode, 2)
        self.assertIn("cannot read", result.stderr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
