#!/usr/bin/env python3
"""Run one PR check and fail only on problems missing from its baseline.

Usage: python .github/ci/ci_gate.py CHECK [--update]

Standard library only. Exit codes: 0 pass, 1 new problems, 2 the check could
not be trusted (crash, empty or unreadable output, nothing checked). See
.github/ci/README.md.

CI logs are public: never print tool output, messages, source or values.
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
import warnings
import xml.etree.ElementTree as ET
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASELINES = Path(__file__).resolve().parent / "baselines"
KNOWN_SKIPS = Path(__file__).resolve().parent / "known-skips.json"
SEP = " | "
NODE_BIN = "./node_modules/.bin/"
PY = sys.executable
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


class GateError(Exception):
    """The result cannot be trusted. The text is printed, so keep it safe."""


class Result:
    def __init__(self):
        self.found = Counter()  # identity -> count
        self.places = defaultdict(list)  # identity -> safe text to print
        self.skipped = set()  # identities of tests that did not run
        self.checked = 0  # files analysed, or tests collected
        self.notes = []  # informational only, never gates

    def add(self, identity, place):
        self.found[identity] += 1
        self.places[identity].append(place)


# --- normalisation ---------------------------------------------------------


def rel(path, area):
    """Repo-relative POSIX path for a path printed by a tool run in `area`."""
    base = ROOT / area
    absolute = Path(os.path.normpath(base / path))
    try:
        return absolute.relative_to(ROOT).as_posix()
    except ValueError:
        raise GateError("the output names a path outside the repository") from None


def message(text, area):
    """Drop the parts of a message that move when unrelated lines change."""
    text = text.replace(f"{ROOT / area}/", "").replace(f"{ROOT}/", "")
    text = re.sub(r"\blines? \d+", "line N", text)
    text = re.sub(r"line too long \(\d+ >", "line too long (N >", text)
    return " ".join(text.split())


# --- safe output -----------------------------------------------------------


CODE = re.compile(r"[\w@/.-]{1,80}")
UNKNOWN_ERROR = "unknown error type"


def label(name, identity):
    """The printable part of an identity, without message text or parameters."""
    if name == "pytest":
        head, bracket, _ = identity.partition("[")
        text = head + ("[...]" if bracket else "")
    elif name in ("vitest", "black"):
        text = identity
    else:
        path, code = (identity.split(SEP) + [""])[:2]
        text = SEP.join((path, code if CODE.fullmatch(code) else "unknown code"))
    return "".join(char if char.isprintable() else "?" for char in text)


def repo_file(path, area):
    """Repo-relative path of an existing first-party file, or None."""
    try:
        path = rel(path, area)
    except GateError:
        return None
    if {"node_modules", "site-packages"} & set(path.split("/")):
        return None
    return path if (ROOT / path).is_file() else None


PY_FRAME = re.compile(r"([\w./-]+\.py):(\d+):(?: ([A-Za-z_]\w{0,79})?)?")
JS_ERROR = re.compile(r"((?:[A-Za-z]\w{0,70})?(?:Error|Exception))(?=:|\s|$)")
JS_FRAME = re.compile(r"\s+at (?:.*\()?(?:file://)?(/[^():]+):(\d+):(\d+)\)?")


def pytest_place(text, area):
    """'file:line error type' from a junit traceback."""
    lines = (text or "").rstrip().splitlines()
    last = PY_FRAME.fullmatch(lines[-1]) if lines else None
    kind = (last and last[3]) or UNKNOWN_ERROR
    for match in filter(None, map(PY_FRAME.fullmatch, reversed(lines))):
        path = repo_file(match[1], area)
        if path:
            return f"{path}:{match[2]} {kind}"
    return kind


def vitest_place(text, area):
    """'file:line:column error type' from a JavaScript stack."""
    found = JS_ERROR.match(text or "")
    kind = found[1] if found else UNKNOWN_ERROR
    for match in filter(None, map(JS_FRAME.fullmatch, (text or "").splitlines())):
        path = repo_file(match[1], area)
        if path:
            return f"{path}:{match[2]}:{match[3]} {kind}"
    return kind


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
                f"{path}:{item.get('line')}:{item.get('column')}",
            )
    result.notes.append(f"{warnings} warnings (reported only, not gated)")
    require_agreement(rc, result)
    return result


TSC_ERROR = re.compile(r"(.+?)\((\d+),(\d+)\): error (TS\d+): (.*)")


def parse_tsc(rc, out, err, report, area):
    # --listFiles prints every input file, so clean output is never empty.
    require_rc(rc, (0, 1, 2))
    result = Result()
    for number, line in enumerate(out.splitlines(), 1):
        match = TSC_ERROR.fullmatch(line)
        if match:
            path, row, col, code, text = match.groups()
            path = rel(path, area)
            # Continuation lines only elaborate, so the first line is the identity.
            result.add(
                SEP.join((path, code, message(text, area))), f"{path}:{row}:{col}"
            )
        elif line.startswith("/"):
            result.checked += (
                "/node_modules/" not in line and Path(line).is_relative_to(ROOT)
            )
        elif line.strip() and not (line.startswith("  ") and result.found):
            raise GateError(f"unrecognised tsc output on line {number}")
    require_agreement(rc, result)
    return result


FLAKE8_ERROR = re.compile(r"(.+?):(\d+):(\d+): ([A-Z]+\d+) (.*)")
FLAKE8_STAT = re.compile(r"\s*([\d.]+)\s+(\D.*)")


def parse_flake8(rc, out, err, report, area):
    # --benchmark adds the number of files processed.
    require_rc(rc, (0, 1))
    result = Result()
    for number, line in enumerate(out.splitlines(), 1):
        match = FLAKE8_ERROR.fullmatch(line)
        stat = FLAKE8_STAT.fullmatch(line)
        if match:
            path, row, col, code, text = match.groups()
            path = rel(path, area)
            result.add(
                SEP.join((path, code, message(text, area))), f"{path}:{row}:{col}"
            )
        elif stat:
            if stat[2] == "total files processed":
                result.checked = int(float(stat[1]))
        elif line.strip():
            raise GateError(f"unrecognised flake8 output on line {number}")
    require_agreement(rc, result)
    return result


BLACK_FAILED = re.compile(
    r"error: cannot format (.+?): "
    r"(?:Cannot parse(?: for target version [\w ,.]+)?: (\d+):(\d+): )?"
)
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
        failed = BLACK_FAILED.match(line)
        if match:
            path = rel(match[1], area)
            result.add(SEP.join((path, "would reformat")), path)
        elif failed:
            path = rel(failed[1], area)
            place = f"{path}:{failed[2]}:{failed[3]}" if failed[2] else path
            result.add(SEP.join((path, "cannot format")), place)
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
    for number, line in enumerate(out.splitlines(), 1):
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
                result.add(
                    SEP.join((path, code, message(text, area))),
                    f"{path}:{match[2] or '?'}",
                )
        elif line.strip():
            raise GateError(f"unrecognised mypy output on line {number}")
    if total != sum(result.found.values()):
        raise GateError(f"mypy reports {total} errors, parsed {sum(result.found.values())}")
    require_agreement(rc, result)
    return result


def parse_vitest(rc, out, err, report, area):
    require_rc(rc, (0, 1))
    data = json.loads(report)
    result = Result()
    for suite in data["testResults"]:
        path = rel(suite["name"], area)
        tests = suite["assertionResults"]
        failed = [t for t in tests if t["status"] == "failed"]
        if not tests or (suite["status"] == "failed" and not failed):
            place = vitest_place(suite.get("message"), area)
            raise GateError(f"test file failed to run: {path} ({place})")
        result.checked += len(tests)
        for test in tests:
            name = " > ".join([*test["ancestorTitles"], test["title"]])
            identity = SEP.join((path, name))
            if test["status"] == "failed":
                messages = test.get("failureMessages") or [""]
                result.add(identity, vitest_place(messages[0], area))
            elif test["status"] != "passed":  # skipped, pending, todo, disabled
                result.skipped.add(identity)
    if result.checked != data["numTotalTests"]:
        raise GateError("vitest total disagrees with the listed tests")
    # The JSON report omits errors thrown outside a test; the summary has them.
    text = ANSI.sub("", out + "\n" + err)
    if not re.search(r"^\s*Test Files\s+\d", text, re.M):
        raise GateError("vitest summary not found")
    if re.search(r"^\s*Errors\s+\d+ error", text, re.M):
        raise GateError("vitest reported unhandled errors outside a test")
    require_agreement(rc, result)
    return result


def parse_pytest(rc, out, err, report, area):
    # Exit 2 covers collection errors; 5 means nothing was collected.
    require_rc(rc, (0, 1))
    result = Result()
    seen = set()
    for number, case in enumerate(ET.fromstring(report).iter("testcase"), 1):
        path = case.get("file")
        if not path:
            raise GateError(f"testcase {number} in the report has no file")
        module = path.removesuffix(".py").replace("/", ".")
        owner = (case.get("classname") or "").removeprefix(module).strip(".")
        node = "::".join(
            [rel(path, area), *filter(None, owner.split(".")), case.get("name")]
        )
        seen.add(node)
        if case.find("skipped") is not None:  # includes xfail
            result.skipped.add(node)
        # A setup or teardown error counts as a failure of that test.
        for problem in case.findall("failure") + case.findall("error"):
            result.add(node, pytest_place(problem.text, area))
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
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore")  # they would print source
                    ast.parse(file.read_bytes(), filename=path)
            except (SyntaxError, ValueError) as exc:
                text = getattr(exc, "msg", None) or str(exc)
                row, col = getattr(exc, "lineno", None), getattr(exc, "offset", None)
                kind = type(exc).__name__
                result.add(
                    SEP.join((path, kind, message(text, area))),
                    f"{path}:{row or '?'}:{col or '?'}",
                )
    return result


# --- checks ----------------------------------------------------------------
# name: (directory, command, parser, timeout seconds)
# "{report}" is replaced by a temporary file path that the parser then reads.


def _tsc(project):
    return [NODE_BIN + "tsc", "-p", project, "--noEmit", "--pretty", "false", "--listFiles"]


CHECKS = {
    "eslint": (
        "frontend", [NODE_BIN + "eslint", ".", "--format", "json"],
        parse_eslint, 600,
    ),
    "tsc-app": ("frontend", _tsc("tsconfig.app.json"), parse_tsc, 600),
    "tsc-node": ("frontend", _tsc("tsconfig.node.json"), parse_tsc, 600),
    "vitest": (
        "frontend",
        [NODE_BIN + "vitest", "run", "--reporter=default", "--reporter=json",
         "--outputFile.json={report}"],
        parse_vitest, 900,
    ),
    "syntax": ("backend", None, None, 0),
    "flake8": (
        "backend", [PY, "-m", "flake8", "--benchmark", "app", "tests"],
        parse_flake8, 600,
    ),
    "black": (
        "backend", [PY, "-m", "black", "--check", "app", "tests"],
        parse_black, 600,
    ),
    "mypy": (
        "backend",
        [PY, "-m", "mypy", "--config-file", "../.github/ci/mypy.ini", "app", "tests"],
        parse_mypy, 1200,
    ),
    "pytest": (
        "backend",
        [PY, "-m", "pytest", "tests", "-o", "junit_family=xunit1",
         "--junitxml={report}"],
        parse_pytest, 1200,
    ),
}
TEST_CHECKS = ("vitest", "pytest")


def run_check(name):
    area, command, parser, timeout = CHECKS[name]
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
            raise GateError(f"could not run {name}: {type(exc).__name__}") from None
        print(f"{name} exit code: {done.returncode}")
        try:
            text = ""
            if any("{report}" in arg for arg in command):
                text = report.read_text(encoding="utf-8")
            return parser(done.returncode, done.stdout, done.stderr, text, area)
        except GateError:
            raise
        except Exception as exc:  # any parsing problem must fail the gate
            raise GateError(
                f"could not read the {name} result: {type(exc).__name__}"
            ) from None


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
        raise GateError(f"baseline for {name} is unusable: {type(exc).__name__}") from None
    if not valid:
        raise GateError(f"baseline for {name} is malformed")
    return data


def load_known_skips(name):
    """Tests of this check that may be skipped. The file is edited by hand."""
    try:
        data = json.loads(KNOWN_SKIPS.read_text(encoding="utf-8"))
        valid = set(data) == set(TEST_CHECKS) and all(
            type(skips) is dict
            and list(skips) == sorted(skips)
            and not any("*" in item or "?" in item for item in skips)
            and all(type(why) is str and why.strip() for why in skips.values())
            for skips in data.values()
        )
    except (OSError, ValueError, AttributeError, TypeError) as exc:
        raise GateError(f"known-skips.json is unusable: {type(exc).__name__}") from None
    if not valid:
        raise GateError("known-skips.json needs sorted exact test ids, each with a reason")
    return set(data[name])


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


def compare(name, result, baseline, known_skips=frozenset()):
    """Print the comparison and return True when nothing is worse."""
    if result.checked <= 0:
        raise GateError("nothing was checked")
    known = Counter(baseline["entries"])
    new, gone = result.found - known, known - result.found
    for note in result.notes:
        print(f"note: {note}")
    for identity, count in sorted(gone.items()):
        print(f"no longer reported ({count}): {label(name, identity)}")
    for identity, count in sorted(new.items()):
        print(
            f"NEW ({count} above baseline of {known[identity]}): {label(name, identity)}"
        )
        # Line numbers move, so every current occurrence is a candidate.
        for place in result.places[identity][:10]:
            print(f"    {place}")
    new_skips = result.skipped - known_skips
    for identity in sorted(new_skips):
        print(f"NEW SKIP: {label(name, identity)}")
    if name in TEST_CHECKS:
        print(f"skipped {len(result.skipped)}, not in known-skips.json {len(new_skips)}")
    print(
        f"{name}: checked {result.checked}, found {sum(result.found.values())}, "
        f"baseline {sum(known.values())}, new {sum(new.values())}, "
        f"no longer reported {sum(gone.values())}"
    )
    passed = not new and not new_skips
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
        known_skips = load_known_skips(args.check) if args.check in TEST_CHECKS else set()
        result = run_check(args.check)
        if args.update:
            if result.checked <= 0:
                raise GateError("nothing was checked")
            write_baseline(args.check, result)
            print(f"{args.check}: baseline written, {sum(result.found.values())} entries")
            return 0
        passed = compare(args.check, result, baseline, known_skips)
    except GateError as exc:
        print(f"GATE ERROR ({args.check}): {exc}")
        return 2
    except Exception as exc:  # a traceback could print values
        print(f"GATE ERROR ({args.check}): unexpected {type(exc).__name__}")
        return 2
    print(f"{args.check}: {'PASS' if passed else 'FAIL'}")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())
