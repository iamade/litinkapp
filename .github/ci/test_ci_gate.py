"""Unit tests for ci_gate.py: python -m unittest discover -s .github/ci"""

import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import ci_gate as gate

FE, BE = gate.ROOT / "frontend", gate.ROOT / "backend"


def eslint(messages, path="src/a.ts"):
    return json.dumps([{"filePath": f"{FE}/{path}", "messages": messages}])


def lint_error(line=1, text="Unexpected any."):
    return {"ruleId": "no-any", "severity": 2, "message": text, "line": line, "column": 1}


def vitest(tests, suite_status="passed", total=None):
    return json.dumps({
        "numTotalTests": len(tests) if total is None else total,
        "testResults": [{
            "name": f"{FE}/src/a.test.ts",
            "status": suite_status,
            "message": "",
            "assertionResults": [
                {"ancestorTitles": ["suite"], "title": title, "status": status}
                for title, status in tests
            ],
        }],
    })


def junit(cases):
    return f"<testsuites><testsuite>{cases}</testsuite></testsuites>"


CASE = '<testcase classname="tests.test_a.TestX" name="{0}" file="tests/test_a.py">{1}</testcase>'
VITEST_SUMMARY = " Test Files  1 failed (1)\n"


class Parsers(unittest.TestCase):
    def rejects(self, parser, *args):
        with self.assertRaises(Exception):
            parser(*args)

    def test_eslint_counts_errors_and_ignores_line_numbers(self):
        out = eslint([lint_error(3), lint_error(90), {**lint_error(), "severity": 1}])
        result = gate.parse_eslint(1, out, "", "", "frontend")
        self.assertEqual(dict(result.found), {"frontend/src/a.ts | no-any | Unexpected any.": 2})
        self.assertEqual(result.checked, 1)

    def test_eslint_rejects_crash_empty_and_disagreement(self):
        self.rejects(gate.parse_eslint, 2, eslint([]), "", "", "frontend")
        self.rejects(gate.parse_eslint, 0, "", "", "", "frontend")
        self.rejects(gate.parse_eslint, 1, eslint([]), "", "", "frontend")
        self.rejects(gate.parse_eslint, 0, eslint([lint_error()]), "", "", "frontend")

    def test_tsc_errors_continuations_and_file_list(self):
        out = (
            "src/a.ts(3,4): error TS2322: Type 'A' is not assignable.\n"
            "  Detail line.\n"
            f"{FE}/node_modules/typescript/lib/lib.d.ts\n{FE}/src/a.ts\n"
        )
        result = gate.parse_tsc(2, out, "", "", "frontend")
        self.assertEqual(
            dict(result.found),
            {"frontend/src/a.ts | TS2322 | Type 'A' is not assignable.": 1},
        )
        self.assertEqual(result.checked, 1)

    def test_tsc_rejects_crash_and_config_errors(self):
        self.rejects(gate.parse_tsc, 1, "TypeError: boom", "", "", "frontend")
        self.rejects(gate.parse_tsc, 2, "error TS18003: No inputs.", "", "", "frontend")
        self.rejects(gate.parse_tsc, 134, "", "", "", "frontend")
        self.assertEqual(gate.parse_tsc(0, "", "", "", "frontend").checked, 0)

    def test_flake8_normalises_lengths_and_line_references(self):
        out = (
            "app/a.py:1:80: E501 line too long (82 > 79 characters)\n"
            "app/a.py:9:80: E501 line too long (99 > 79 characters)\n"
            "app/a.py:7:1: F811 redefinition of unused 'x' from line 2\n"
            "0.5   seconds elapsed\n2     total files processed\n"
        )
        result = gate.parse_flake8(1, out, "", "", "backend")
        self.assertEqual(sorted(result.found.values()), [1, 2])
        self.assertIn("backend/app/a.py | F811 | redefinition of unused 'x' from line N", result.found)
        self.assertEqual(result.checked, 2)

    def test_flake8_rejects_traceback(self):
        self.rejects(gate.parse_flake8, 1, "Traceback (most recent call last):", "", "", "backend")

    def test_black_files_and_summary_mismatch(self):
        err = (
            f"would reformat {BE}/app/a.py\n"
            f"error: cannot format {BE}/app/b.py: Cannot parse: 1:0: x\n"
            "1 file would be reformatted, 3 files would be left unchanged, "
            "1 file would fail to reformat.\n"
        )
        result = gate.parse_black(123, "", err, "", "backend")
        self.assertEqual(
            sorted(result.found),
            ["backend/app/a.py | would reformat", "backend/app/b.py | cannot format"],
        )
        self.assertEqual(result.checked, 5)
        self.rejects(gate.parse_black, 1, "", err.replace("1 file would be", "2 files would be"),
                     "", "backend")

    def test_mypy_errors_and_rejections(self):
        out = (
            'app/a.py:3: error: Name "x" already defined on line 1  [no-redef]\n'
            "app/a.py:3: note: See docs\nFound 1 error in 1 file (checked 9 source files)\n"
        )
        result = gate.parse_mypy(1, out, "", "", "backend")
        self.assertEqual(
            list(result.found),
            ['backend/app/a.py | no-redef | Name "x" already defined on line N'],
        )
        self.assertEqual(result.checked, 9)
        self.rejects(gate.parse_mypy, 2, out, "", "", "backend")
        self.rejects(gate.parse_mypy, 0, "", "", "", "backend")
        self.rejects(gate.parse_mypy, 1, out.replace("Found 1", "Found 2"), "", "", "backend")

    def test_vitest_failures(self):
        report = vitest([("ok", "passed"), ("bad", "failed")], "failed")
        result = gate.parse_vitest(1, VITEST_SUMMARY, "", report, "frontend")
        self.assertEqual(list(result.found), ["frontend/src/a.test.ts | suite > bad"])
        self.assertEqual(result.checked, 2)

    def test_vitest_rejects_suite_and_unhandled_errors(self):
        good = vitest([("bad", "failed")], "failed")
        unhandled = VITEST_SUMMARY + "\x1b[2m     Errors \x1b[22m \x1b[31m1 error\x1b[39m\n"
        self.rejects(gate.parse_vitest, 1, unhandled, "", good, "frontend")
        self.rejects(gate.parse_vitest, 1, VITEST_SUMMARY, "", vitest([], "failed"), "frontend")
        self.rejects(gate.parse_vitest, 1, "", "", good, "frontend")
        self.rejects(gate.parse_vitest, 1, VITEST_SUMMARY, "", "", "frontend")

    def test_pytest_failures_errors_and_skips(self):
        report = junit(
            CASE.format("a", "<failure/>") + CASE.format("b", "<error/>")
            + CASE.format("c", "<skipped/>") + CASE.format("d", "")
        )
        result = gate.parse_pytest(1, "", "", report, "backend")
        prefix = "backend/tests/test_a.py::TestX::"
        self.assertEqual(sorted(result.found), [prefix + "a", prefix + "b"])
        self.assertEqual(result.checked, 4)

    def test_pytest_rejects_bad_exit_codes_and_reports(self):
        ok = junit(CASE.format("a", ""))
        for rc in (2, 3, 4, 5, -9):
            self.rejects(gate.parse_pytest, rc, "", "", ok, "backend")
        self.rejects(gate.parse_pytest, 1, "", "", ok, "backend")
        self.rejects(gate.parse_pytest, 0, "", "", "", "backend")

    def test_paths_outside_the_repository_are_rejected(self):
        self.rejects(gate.rel, "/etc/passwd", "backend")


class Compare(unittest.TestCase):
    def compare(self, found, baseline, checked=5, floor=5, name="flake8"):
        result = gate.Result()
        for identity, count in found.items():
            for _ in range(count):
                result.add(identity, identity)
        result.checked = checked
        with contextlib.redirect_stdout(io.StringIO()):
            return gate.compare(name, result, {"checked": floor, "entries": baseline})

    def test_same_and_fixed_pass(self):
        self.assertTrue(self.compare({"a": 2}, {"a": 2}))
        self.assertTrue(self.compare({"a": 1}, {"a": 2, "b": 1}))

    def test_new_identity_and_added_duplicate_fail(self):
        self.assertFalse(self.compare({"a": 2, "b": 1}, {"a": 2}))
        self.assertFalse(self.compare({"a": 3}, {"a": 2}))

    def test_a_fix_does_not_offset_a_new_problem(self):
        self.assertFalse(self.compare({"b": 1}, {"a": 1}))

    def test_nothing_checked_is_an_error(self):
        with self.assertRaises(gate.GateError):
            self.compare({}, {}, checked=0)

    def test_fewer_tests_fail_only_for_test_checks(self):
        self.assertFalse(self.compare({}, {}, checked=4, name="pytest"))
        self.assertTrue(self.compare({}, {}, checked=6, name="pytest"))
        self.assertTrue(self.compare({}, {}, checked=4, name="flake8"))


class Main(unittest.TestCase):
    """End to end through a stub command and a temporary baseline directory."""

    def run_main(self, script, baseline='{"check": "flake8", "checked": 1, "entries": {}}'):
        area, _, parser, _, show = gate.CHECKS["flake8"]
        check = (area, [gate.PY, "-c", script], parser, 1, show)
        with tempfile.TemporaryDirectory() as tmp:
            if baseline is not None:
                (Path(tmp) / "flake8.json").write_text(baseline)
            with mock.patch.object(gate, "BASELINES", Path(tmp)), \
                    mock.patch.dict(gate.CHECKS, {"flake8": check}), \
                    contextlib.redirect_stdout(io.StringIO()):
                return gate.main(["flake8"])

    CLEAN = "print('2     total files processed')"

    def test_clean_passes(self):
        self.assertEqual(self.run_main(self.CLEAN), 0)

    def test_crash_empty_output_and_timeout_fail(self):
        self.assertEqual(self.run_main("raise SystemExit(3)"), 2)
        self.assertEqual(self.run_main("raise RuntimeError"), 2)
        self.assertEqual(self.run_main("pass"), 2)
        self.assertEqual(self.run_main("import time; time.sleep(5)"), 2)

    def test_missing_or_malformed_baseline_fails(self):
        for text in (None, "", "{}", "[]", '{"check": "black", "checked": 1, "entries": {}}',
                     '{"check": "flake8", "checked": 0, "entries": {}}',
                     '{"check": "flake8", "checked": 1, "entries": {"a": "1"}}'):
            self.assertEqual(self.run_main(self.CLEAN, text), 2, text)


if __name__ == "__main__":
    unittest.main()
