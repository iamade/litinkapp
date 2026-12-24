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

    def test_traceback_places_are_strict(self):
        unknown = gate.UNKNOWN_ERROR
        for text in (None, "", "boom", "tests/conftest.py:3: two words"):
            self.assertEqual(gate.pytest_place(text, "backend"), unknown)
        for text in (None, "", "secret: x", "secretError-ish: x"):
            self.assertEqual(gate.vitest_place(text, "frontend"), unknown)
        outside = "tests/conftest.py:3: \n\n/usr/lib/x.py:9: KeyError"
        self.assertEqual(
            gate.pytest_place(outside, "backend"), "backend/tests/conftest.py:3 KeyError"
        )
        self.assertEqual(gate.vitest_place("Error: x", "frontend"), "Error")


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
        area, _, parser, _ = gate.CHECKS["flake8"]
        check = (area, [gate.PY, "-c", script], parser, 1)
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


MARK = "DUMMY-SENTINEL-534"
PY_FILE, TS_FILE = "tests/conftest.py", "src/App.tsx"  # any files that exist
STUB = """
import sys
out, err, report, rc = {!r}
sys.stdout.write(out)
sys.stderr.write(err)
open(sys.argv[1], "w").write(report)
sys.exit(rc)
"""
TRACEBACK = f"""def test_x():
&gt;       assert value == "{MARK}"
E       AssertionError: assert '{MARK}'

{PY_FILE}:12: AssertionError"""


def case(name, body=""):
    return f'<testcase classname="tests.conftest" name="{name}" file="{PY_FILE}">{body}</testcase>'


def failure(text=TRACEBACK):
    return f'<failure message="{MARK}">{text}</failure>'


def vitest_report(status, message="", suite_message=""):
    data = json.loads(vitest([("works", status)], "passed"))
    suite = data["testResults"][0]
    suite.update(name=f"{FE}/{TS_FILE}", message=suite_message)
    suite["assertionResults"][0]["failureMessages"] = [message] if message else []
    if suite_message:
        suite.update(status="failed", assertionResults=[])
    return json.dumps(data)


class Output(unittest.TestCase):
    """Everything gate.main prints, for a stub tool that leaks a marker."""

    def run_gate(self, name, rc, out="", err="", report="", entries=(), skips=()):
        area, _, parser, _ = gate.CHECKS[name]
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "stub.py").write_text(STUB.format((out, err, report, rc)))
            (tmp / f"{name}.json").write_text(json.dumps(
                {"check": name, "checked": 1, "entries": dict.fromkeys(entries, 1)}))
            known = tmp / "known-skips.json"
            if isinstance(skips, str):
                known.write_text(skips)
            elif skips is not None:
                known.write_text(json.dumps(
                    {"pytest": {}, "vitest": {}, name: dict.fromkeys(sorted(skips), "Reason.")}
                    if name in gate.TEST_CHECKS else {}))
            check = (area, [gate.PY, str(tmp / "stub.py"), "{report}"], parser, 30)
            printed = io.StringIO()
            with mock.patch.object(gate, "BASELINES", tmp), \
                    mock.patch.object(gate, "KNOWN_SKIPS", known), \
                    mock.patch.dict(gate.CHECKS, {name: check}), \
                    contextlib.redirect_stdout(printed), \
                    contextlib.redirect_stderr(printed):
                code = gate.main([name])
        self.assertNotIn(MARK, printed.getvalue())
        return code, printed.getvalue()

    def check(self, expected, shown, *args, **kwargs):
        code, text = self.run_gate(*args, **kwargs)
        self.assertEqual(code, expected, text)
        for part in shown:
            self.assertIn(part, text)
        return text

    def test_pytest_failure(self):
        body = case(f"test_x[{MARK}]", failure()) + case("test_y", failure(MARK))
        self.check(
            1,
            [f"backend/{PY_FILE}::test_x[...]", f"backend/{PY_FILE}:12 AssertionError",
             f"backend/{PY_FILE}::test_y", gate.UNKNOWN_ERROR],
            "pytest", 1, MARK, MARK, junit(body),
        )

    def test_pytest_untrusted(self):
        self.check(2, ["exit code 2"], "pytest", 2, MARK, MARK, junit(case("test_x", failure())))
        self.check(2, ["ParseError"], "pytest", 1, MARK, MARK, f"<{MARK}")
        no_file = f'<testcase name="{MARK}"/>'
        self.check(2, ["testcase 1 "], "pytest", 0, MARK, MARK, junit(no_file))

    def test_vitest_failure(self):
        stack = (
            f"AssertionError: {MARK}\n    at {FE}/node_modules/a.js:1:1\n"
            f"    at {FE}/{TS_FILE}:7:9"
        )
        self.check(
            1, [f"frontend/{TS_FILE} | suite > works", f"frontend/{TS_FILE}:7:9 AssertionError"],
            "vitest", 1, VITEST_SUMMARY + MARK, MARK, vitest_report("failed", stack),
        )

    def test_vitest_untrusted(self):
        report = vitest_report("failed", suite_message=f"SyntaxError: {MARK}")
        self.check(2, [f"frontend/{TS_FILE}", "SyntaxError"],
                   "vitest", 1, VITEST_SUMMARY + MARK, MARK, report)
        self.check(2, ["JSONDecodeError"], "vitest", 1, MARK, MARK, MARK)

    def test_black_failure_and_untrusted(self):
        err = (
            f"error: cannot format {BE}/app/b.py: Cannot parse for target version "
            f"Python 3.13: 4:7: x = '{MARK}'\n1 file would fail to reformat.\n"
        )
        shown = ["backend/app/b.py | cannot format", "backend/app/b.py:4:7"]
        self.check(1, shown, "black", 123, MARK, err)
        self.check(2, ["exit code 1 "], "black", 1, MARK, MARK)

    def test_unreadable_results_show_only_the_error_type(self):
        def broken(*args):
            raise ValueError(MARK)

        for name, report, reason in (
            ("pytest", f"<{MARK}", "could not read the pytest result: ParseError"),
            ("vitest", MARK, "could not read the vitest result: JSONDecodeError"),
            ("black", "", "exit code 1 disagrees with 0 parsed problems"),
        ):
            with self.subTest(name):
                args = (name, 1, MARK, MARK, report)
                self.check(2, [f"GATE ERROR ({name}): {reason}\n"], *args)
                area, command, _, timeout = gate.CHECKS[name]
                check = (area, command, broken, timeout)
                with mock.patch.dict(gate.CHECKS, {name: check}):
                    shown = f"GATE ERROR ({name}): could not read the {name} result: ValueError\n"
                    self.check(2, [shown], *args)

    def test_message_text_of_linters_is_not_printed(self):
        tsc = f"src/a.ts(3,4): error TS2322: Type '{MARK}'.\n  {MARK}\n{FE}/{TS_FILE}\n"
        self.check(1, ["frontend/src/a.ts | TS2322", "src/a.ts:3:4"], "tsc-app", 2, tsc, MARK)
        self.check(2, ["tsc output on line 1"], "tsc-app", 2, MARK, MARK)
        lint = eslint([lint_error(5, MARK)])
        self.check(1, ["frontend/src/a.ts | no-any", "src/a.ts:5:1"], "eslint", 1, lint, MARK)
        self.check(2, ["JSONDecodeError"], "eslint", 1, MARK, MARK)
        mypy = (
            f'app/a.py:3: error: Name "{MARK}"  [misc]\n'
            "Found 1 error in 1 file (checked 2 source files)\n"
        )
        self.check(1, ["backend/app/a.py | misc", "app/a.py:3"], "mypy", 1, mypy, MARK)
        self.check(2, ["mypy output on line 1"], "mypy", 1, MARK, MARK)
        flake8 = f"app/a.py:3:1: F821 undefined name '{MARK}'\n2     total files processed\n"
        self.check(1, ["backend/app/a.py | F821", "app/a.py:3:1"], "flake8", 1, flake8, MARK)
        self.check(2, ["flake8 output on line 1"], "flake8", 1, MARK, MARK)

    def test_fixed_problems_are_listed_without_message_text(self):
        old = [f"backend/app/a.py | F821 | undefined name '{MARK}'"]
        self.check(0, ["no longer reported (1): backend/app/a.py | F821\n"],
                   "flake8", 0, "2     total files processed\n", entries=old)

    def test_pytest_skips(self):
        node = f"backend/{PY_FILE}::test_x[{MARK}]"
        report = junit(case(f"test_x[{MARK}]", f'<skipped message="{MARK}"/>'))
        shown = [f"NEW SKIP: backend/{PY_FILE}::test_x[...]"]
        self.check(1, shown, "pytest", 0, report=report)
        self.check(1, shown, "pytest", 0, report=report, entries=[node])
        text = self.check(0, [], "pytest", 0, report=report, skips=[node])
        self.assertNotIn("NEW SKIP", text)
        ran = junit(case(f"test_x[{MARK}]"))
        self.check(0, [], "pytest", 0, report=ran, skips=[node])

    def test_vitest_skips(self):
        node = f"frontend/{TS_FILE} | suite > works"
        for status in ("skipped", "pending", "todo", "disabled"):
            args = ("vitest", 0, VITEST_SUMMARY, "", vitest_report(status))
            self.check(1, [f"NEW SKIP: {node}"], *args)
            self.check(1, [f"NEW SKIP: {node}"], *args, entries=[node])
            self.check(0, [], *args, skips=[node])

    def test_missing_or_malformed_known_skips_fail(self):
        report = junit(case("test_x"))
        for skips in (None, MARK, "[]", "{}", '{"pytest": {}}', '{"pytest": {}, "vitest": []}',
                      '{"pytest": {"b": "x", "a": "x"}, "vitest": {}}'):
            self.check(2, ["known-skips.json"], "pytest", 0, report=report, skips=skips)

    def test_known_skips_need_exact_ids_with_reasons(self):
        node = f"backend/{PY_FILE}::test_x[{MARK}]"
        report = junit(case(f"test_x[{MARK}]", "<skipped/>"))
        shown = ["GATE ERROR (pytest): known-skips.json needs sorted exact test ids, "
                 "each with a reason\n"]
        for name, skips in (
            ("old list shape", [node]),
            ("missing reason", {node: None}),
            ("reason is not text", {node: [MARK]}),
            ("empty reason", {node: ""}),
            ("blank reason", {node: " \t\n"}),
            ("wildcard *", {f"backend/{PY_FILE}::*{MARK}": "Reason."}),
            ("wildcard ?", {f"backend/{PY_FILE}::test_?[{MARK}]": "Reason."}),
        ):
            with self.subTest(name):
                text = json.dumps({"pytest": skips, "vitest": {}})
                self.check(2, shown, "pytest", 0, report=report, skips=text)

    def test_committed_known_skips_load(self):
        self.assertEqual(len(gate.load_known_skips("pytest")), 5)
        self.assertEqual(gate.load_known_skips("vitest"), set())


if __name__ == "__main__":
    unittest.main()
