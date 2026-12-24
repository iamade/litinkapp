#!/usr/bin/env python3
"""Run one PR check and fail only on problems missing from its baseline.

Usage: python .github/ci/ci_gate.py CHECK [--update]

Standard library only. Exit codes: 0 pass, 1 new problems, 2 the check could
not be trusted (crash, empty or unreadable output, nothing checked). See
.github/ci/README.md.
"""

import argparse
import ast
import json
import os
import platform
import re
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASELINES = Path(__file__).resolve().parent / "baselines"
SEP = " | "
NODE_BIN = "./node_modules/.bin/"
PY = sys.executable
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


class GateError(Exception):
    """The result cannot be trusted, so the gate must fail."""


class Result:
    def __init__(self):
        self.found = Counter()  # identity -> count
        self.lines = defaultdict(list)  # identity -> original output lines
        self.checked = 0  # files analysed, or tests collected
        self.notes = []  # informational only, never gates

    def add(self, identity, line):
        self.found[identity] += 1
        self.lines[identity].append(line)


# --- normalisation ---------------------------------------------------------


def rel(path, area):
    """Repo-relative POSIX path for a path printed by a tool run in `area`."""
    base = ROOT / area
    absolute = Path(os.path.normpath(base / path))
    try:
        return absolute.relative_to(ROOT).as_posix()
    except ValueError:
        raise GateError(f"path outside the repository: {path}") from None


def message(text, area):
    """Drop the parts of a message that move when unrelated lines change."""
    text = text.replace(f"{ROOT / area}/", "").replace(f"{ROOT}/", "")
    text = re.sub(r"\blines? \d+", "line N", text)
    text = re.sub(r"line too long \(\d+ >", "line too long (N >", text)
    return " ".join(text.split())


def require_rc(rc, allowed):
    if rc not in allowed:
        raise GateError(f"unexpected exit code {rc} (expected one of {allowed})")


def require_agreement(rc, result):
    """Exit 0 must mean no problems, and non-zero must mean some."""
    if (rc != 0) != bool(result.found):
        raise GateError(
            f"exit code {rc} disagrees with {sum(result.found.values())} parsed problems"
        )


# --- parsers: (rc, stdout, stderr, report_text, area) -> Result ------------


def parse_eslint(rc, out, err, report, area):
    require_rc(rc, (0, 1))
    result = Result()
    warnings = 0
    for entry in json.loads(out):
        path = rel(entry["filePath"], area)
        result.checked += path.endswith((".ts", ".tsx"))
        for item in entry["messages"]:
            if item["severity"] != 2:
                warnings += 1
                continue
            rule = item["ruleId"] or "parse-error"
            first = item["message"].splitlines()[0]
            result.add(
                SEP.join((path, rule, message(first, area))),
                f"{path}:{item.get('line')}:{item.get('column')} {rule} {first}",
            )
    result.notes.append(f"{warnings} warnings (reported only, not gated)")
    require_agreement(rc, result)
    return result


TSC_ERROR = re.compile(r"(.+?)\((\d+),(\d+)\): error (TS\d+): (.*)")


def parse_tsc(rc, out, err, report, area):
    # --listFiles prints every input file, so clean output is never empty.
    require_rc(rc, (0, 1, 2))
    result = Result()
    for line in out.splitlines():
        match = TSC_ERROR.fullmatch(line)
        if match:
            path, _, _, code, text = match.groups()
            # Continuation lines only elaborate, so the first line is the identity.
            result.add(SEP.join((rel(path, area), code, message(text, area))), line)
        elif line.startswith("/"):
            result.checked += (
                "/node_modules/" not in line and Path(line).is_relative_to(ROOT)
            )
        elif line.strip() and not (line.startswith("  ") and result.found):
            raise GateError(f"unrecognised tsc output: {line}")
    require_agreement(rc, result)
    return result


FLAKE8_ERROR = re.compile(r"(.+?):(\d+):(\d+): ([A-Z]+\d+) (.*)")
FLAKE8_STAT = re.compile(r"\s*([\d.]+)\s+(\D.*)")


def parse_flake8(rc, out, err, report, area):
    # --benchmark adds the number of files processed.
    require_rc(rc, (0, 1))
    result = Result()
    for line in out.splitlines():
        match = FLAKE8_ERROR.fullmatch(line)
        stat = FLAKE8_STAT.fullmatch(line)
        if match:
            path, _, _, code, text = match.groups()
            result.add(SEP.join((rel(path, area), code, message(text, area))), line)
        elif stat:
            if stat[2] == "total files processed":
                result.checked = int(float(stat[1]))
        elif line.strip():
            raise GateError(f"unrecognised flake8 output: {line}")
    require_agreement(rc, result)
    return result


BLACK_COUNTS = (
    (r"(\d+) files? would be reformatted", "would reformat"),
    (r"(\d+) files? would fail to reformat", "cannot format"),
    (r"(\d+) files? would be left unchanged", None),
)


def parse_black(rc, out, err, report, area):
    require_rc(rc, (0, 1, 123))
    result = Result()
    for line in err.splitlines():
        match = re.match(r"would reformat (.+)", line)
        failed = re.match(r"error: cannot format (.+?): ", line)
        if match:
            result.add(SEP.join((rel(match[1], area), "would reformat")), line)
        elif failed:
            result.add(SEP.join((rel(failed[1], area), "cannot format")), line)
    for pattern, kind in BLACK_COUNTS:
        match = re.search(pattern, err)
        count = int(match[1]) if match else 0
        result.checked += count
        parsed = sum(n for key, n in result.found.items() if kind and key.endswith(kind))
        if kind and parsed != count:
            raise GateError(f"black reports {count} '{kind}', parsed {parsed}")
    require_agreement(rc, result)
    return result


MYPY_LINE = re.compile(r"(.+?):(?:(\d+):)?(?:\d+:)? (error|note): (.*)")
MYPY_CODE = re.compile(r"(.*?)\s+\[([a-z0-9-]+)\]")


def parse_mypy(rc, out, err, report, area):
    # Exit 2 is a crash or an error that stopped mypy analysing the rest.
    require_rc(rc, (0, 1))
    result = Result()
    total = None
    for line in out.splitlines():
        found = re.match(r"Found (\d+) errors? in \d+ files? \(checked (\d+)", line)
        clean = re.match(r"Success: no issues found in (\d+) source", line)
        match = MYPY_LINE.fullmatch(line)
        if found:
            total, result.checked = int(found[1]), int(found[2])
        elif clean:
            total, result.checked = 0, int(clean[1])
        elif match:
            if match[3] == "error":
                coded = MYPY_CODE.fullmatch(match[4])
                text, code = coded.groups() if coded else (match[4], "no-code")
                path = rel(match[1], area)
                result.add(SEP.join((path, code, message(text, area))), line)
        elif line.strip():
            raise GateError(f"unrecognised mypy output: {line}")
    if total != sum(result.found.values()):
        raise GateError(f"mypy reports {total} errors, parsed {sum(result.found.values())}")
    require_agreement(rc, result)
    return result


def parse_vitest(rc, out, err, report, area):
    require_rc(rc, (0, 1))
    data = json.loads(report)
    result = Result()
    skipped = 0
    for suite in data["testResults"]:
        path = rel(suite["name"], area)
        tests = suite["assertionResults"]
        failed = [t for t in tests if t["status"] == "failed"]
        if not tests or (suite["status"] == "failed" and not failed):
            raise GateError(f"test file failed to run: {path}: {suite.get('message')}")
        result.checked += len(tests)
        skipped += sum(t["status"] not in ("passed", "failed") for t in tests)
        for test in failed:
            name = " > ".join([*test["ancestorTitles"], test["title"]])
            result.add(SEP.join((path, name)), f"{path} > {name}")
    if result.checked != data["numTotalTests"]:
        raise GateError("vitest total disagrees with the listed tests")
    # The JSON report omits errors thrown outside a test; the summary has them.
    text = ANSI.sub("", out + "\n" + err)
    if not re.search(r"^\s*Test Files\s+\d", text, re.M):
        raise GateError("vitest summary not found")
    if re.search(r"^\s*Errors\s+\d+ error", text, re.M):
        raise GateError("vitest reported unhandled errors outside a test")
    result.notes.append(f"{skipped} tests skipped or todo")
    require_agreement(rc, result)
    return result


def parse_pytest(rc, out, err, report, area):
    # Exit 2 covers collection errors; 5 means nothing was collected.
    require_rc(rc, (0, 1))
    result = Result()
    seen = set()
    for case in ET.fromstring(report).iter("testcase"):
        path = case.get("file")
        if not path:
            raise GateError(f"test without a file: {case.attrib}")
        module = path.removesuffix(".py").replace("/", ".")
        owner = (case.get("classname") or "").removeprefix(module).strip(".")
        node = "::".join(
            [rel(path, area), *filter(None, owner.split(".")), case.get("name")]
        )
        seen.add(node)
        if case.find("skipped") is not None:
            result.notes.append(f"skipped: {node}")
        # A setup or teardown error counts as a failure of that test.
        for _ in case.findall("failure") + case.findall("error"):
            result.add(node, node)
    result.checked = len(seen)
    require_agreement(rc, result)
    return result


def run_syntax(area):
    """Parse every backend file with the CI interpreter, without importing it."""
    result = Result()
    for folder in ("app", "tests"):
        files = sorted((ROOT / area / folder).rglob("*.py"))
        if not files:
            raise GateError(f"no Python files under {area}/{folder}")
        for file in files:
            result.checked += 1
            path = file.relative_to(ROOT).as_posix()
            try:
                ast.parse(file.read_bytes(), filename=path)
            except (SyntaxError, ValueError) as exc:
                text = getattr(exc, "msg", None) or str(exc)
                line = f"{path}:{getattr(exc, 'lineno', '?')}: {text}"
                kind = type(exc).__name__
                result.add(SEP.join((path, kind, message(text, area))), line)
    return result


# --- checks ----------------------------------------------------------------
# name: (directory, command, parser, timeout seconds, show full output)
# "{report}" is replaced by a temporary file path that the parser then reads.


def _tsc(project):
    return [NODE_BIN + "tsc", "-p", project, "--noEmit", "--pretty", "false", "--listFiles"]


CHECKS = {
    "eslint": (
        "frontend", [NODE_BIN + "eslint", ".", "--format", "json"],
        parse_eslint, 600, False,
    ),
    "tsc-app": ("frontend", _tsc("tsconfig.app.json"), parse_tsc, 600, False),
    "tsc-node": ("frontend", _tsc("tsconfig.node.json"), parse_tsc, 600, False),
    "vitest": (
        "frontend",
        [NODE_BIN + "vitest", "run", "--reporter=default", "--reporter=json",
         "--outputFile.json={report}"],
        parse_vitest, 900, True,
    ),
    "syntax": ("backend", None, None, 0, False),
    "flake8": (
        "backend", [PY, "-m", "flake8", "--benchmark", "app", "tests"],
        parse_flake8, 600, False,
    ),
    "black": (
        "backend", [PY, "-m", "black", "--check", "app", "tests"],
        parse_black, 600, False,
    ),
    "mypy": (
        "backend",
        [PY, "-m", "mypy", "--config-file", "../.github/ci/mypy.ini", "app", "tests"],
        parse_mypy, 1200, False,
    ),
    "pytest": (
        "backend",
        [PY, "-m", "pytest", "tests", "-o", "junit_family=xunit1",
         "--junitxml={report}"],
        parse_pytest, 1200, True,
    ),
}
TEST_CHECKS = ("vitest", "pytest")


def run_check(name):
    area, command, parser, timeout, show = CHECKS[name]
    if command is None:
        return run_syntax(area)
    with tempfile.TemporaryDirectory() as tmp:
        report = Path(tmp) / "report"
        argv = [arg.replace("{report}", str(report)) for arg in command]
        print("$ (cd %s && %s)" % (area, " ".join(argv)), flush=True)
        try:
            done = subprocess.run(
                argv, cwd=ROOT / area, timeout=timeout, capture_output=True,
                encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise GateError(f"could not run {name}: {exc}") from exc
        if show:
            print(done.stdout + done.stderr)
        print(f"{name} exit code: {done.returncode}")
        try:
            text = ""
            if any("{report}" in arg for arg in command):
                text = report.read_text(encoding="utf-8")
            return parser(done.returncode, done.stdout, done.stderr, text, area)
        except Exception as exc:  # any parsing problem must fail the gate
            if not show:
                tail = (done.stdout + done.stderr).splitlines()[-40:]
                print("\n".join(line[:500] for line in tail))
            raise GateError(f"{type(exc).__name__}: {exc}") from exc


# --- baseline --------------------------------------------------------------


def load_baseline(name):
    try:
        data = json.loads((BASELINES / f"{name}.json").read_text(encoding="utf-8"))
        entries, checked = data["entries"], data["checked"]
        valid = (
            data["check"] == name
            and type(checked) is int
            and checked > 0
            and all(type(n) is int and n > 0 for n in entries.values())
        )
    except (OSError, ValueError, KeyError, AttributeError, TypeError) as exc:
        raise GateError(f"baseline for {name} is unusable: {exc!r}") from exc
    if not valid:
        raise GateError(f"baseline for {name} is malformed")
    return data


def write_baseline(name, result):
    runtime = f"Python {platform.python_version()}"
    if CHECKS[name][0] == "frontend":
        runtime = "Node " + subprocess.check_output(["node", "-v"], text=True).strip()
    data = {
        "check": name,
        "runtime": runtime,
        "checked": result.checked,
        "entries": dict(sorted(result.found.items())),
    }
    BASELINES.mkdir(exist_ok=True)
    text = json.dumps(data, indent=1, ensure_ascii=False) + "\n"
    (BASELINES / f"{name}.json").write_text(text, encoding="utf-8")


def compare(name, result, baseline):
    """Print the comparison and return True when nothing is worse."""
    if result.checked <= 0:
        raise GateError("nothing was checked")
    known = Counter(baseline["entries"])
    new, gone = result.found - known, known - result.found
    for note in result.notes:
        print(f"note: {note}")
    for identity, count in sorted(gone.items()):
        print(f"no longer reported ({count}): {identity}")
    for identity, count in sorted(new.items()):
        print(f"NEW ({count} above baseline of {known[identity]}): {identity}")
        # Line numbers move, so every current occurrence is a candidate.
        for line in result.lines[identity][:10]:
            print(f"    {line}")
    print(
        f"{name}: checked {result.checked}, found {sum(result.found.values())}, "
        f"baseline {sum(known.values())}, new {sum(new.values())}, "
        f"no longer reported {sum(gone.values())}"
    )
    passed = not new
    if name in TEST_CHECKS and result.checked < baseline["checked"]:
        print(f"FEWER TESTS: {result.checked} collected, baseline {baseline['checked']}")
        passed = False
    return passed


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("check", choices=CHECKS)
    parser.add_argument("--update", action="store_true", help="rewrite the baseline")
    args = parser.parse_args(argv)
    try:
        baseline = None if args.update else load_baseline(args.check)
        result = run_check(args.check)
        if args.update:
            if result.checked <= 0:
                raise GateError("nothing was checked")
            write_baseline(args.check, result)
            print(f"{args.check}: baseline written, {sum(result.found.values())} entries")
            return 0
        passed = compare(args.check, result, baseline)
    except GateError as exc:
        print(f"GATE ERROR ({args.check}): {exc}")
        return 2
    print(f"{args.check}: {'PASS' if passed else 'FAIL'}")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
