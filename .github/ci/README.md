# PR checks

`frontend-pr.yml` and `backend-pr.yml` run on pull requests into `main`, `dev_branch` and `staging`.
The code already has lint, type and test failures, so `ci_gate.py` compares each
check with `baselines/<check>.json` and fails only on new problems.

## What fails

- A problem that is not in the baseline, or more copies of one that is.
- Fewer collected tests than the baseline records (`vitest`, `pytest`).
- A skipped test that is not in `known-skips.json` (`vitest`, `pytest`).
- A result that cannot be trusted: a crash, an unexpected exit code, empty or
  unreadable output, nothing checked, a test file that does not load, or a
  missing or malformed baseline or `known-skips.json`.

Problems that disappear are listed and do not fail. For tests, that means
passed, removed or renamed, or skipped and in `known-skips.json`.

Line and column numbers are not compared, so moving code is safe. A problem is
its file, rule and message, so renaming a file, or changing a name or type that
appears in the message, makes an old problem count as new. ESLint warnings are
only counted. The build, the app import and the gate's own tests have no
baseline and must succeed.

## Known skips

`known-skips.json` lists the tests that may be skipped. For `pytest` and
`vitest` it maps each full test id to the reason for the skip, sorted by id. The
reason is required. Ids are matched exactly, and an id with `*` or `?` is
rejected. Pytest `xfail` counts as skipped, and so do Vitest `skip` and `todo`.
A listed test that runs is fine. `--update` never writes this file: edit it by
hand, and review additions like baseline changes.

## Logs

The repository is public, so its CI logs are too. The gate prints only file,
line, test name, rule or error code, and error type. It never prints tool
output, messages or source, and shows pytest parameters as `[...]`. For the
detail, run the tool itself locally, for example `python -m pytest` in
`backend`.

## Running a check

Checks: `eslint`, `tsc-app`, `tsc-node`, `vitest`, `syntax`, `flake8`, `black`,
`mypy`, `pytest`. From the repository root, with the same tool versions and
environment variables as the workflow:

    python .github/ci/ci_gate.py eslint
    python -m unittest discover -s .github/ci

## Updating a baseline

    python .github/ci/ci_gate.py eslint --update

A pull request is checked against the baseline in its own branch, so **review
every baseline change**. Added entries accept new problems, and a lower
`checked` value accepts fewer tests. Removing entries after a fix is
encouraged: until then, the same problem can come back unnoticed.

Use Node 20 with `npm ci`, or Python 3.13.13 with a fresh requirements install
plus the mypy version in the workflow. Do not generate the `pytest` baseline on
a machine that has `/opt/openclaw/fixtures/litinkai/KAN-440-444`.

## Known environment-dependent tests

| Tests | On a runner |
| --- | --- |
| 5 PDF tests in `test_kan440_444_445_persisted_bookview_evidence.py` | Fail: the fixture PDFs are not in the repository. In the baseline. |
| Tests marked `requires_exact_pdfs` in `test_kan440_444_exact_pdf_fixtures.py` | Skipped for the same reason. |
| 2 `TestCreateSafeOpenAIMessages` tests in `test_kan379_prompt_isolation.py` | Download a tokenizer file. In the baseline because it was generated offline; expected to pass, and be listed as no longer reported, with network access. |

`backend/app/user_profile/utils.py` has a syntax error. It is in the `syntax`
baseline and excluded in `mypy.ini`; remove both when the file is fixed.
