# Merge `main` (ebc3c10) into `worker-split-20260930`: OpenCPI integration branch

## What this is
This branch is `main` merged into our `worker-split-20260930` work, so the pull request merges without conflicts. It brings in our 20 commits, which include the radiod OpenCPI backend and agent protocol work (see the commit list), and 134 changed files in total.

## Conflicts, all in documentation, and how they were resolved
- `ARCHITECTURE.md`, 2 hunks: kept our text, which says `radiod` can own the PL through the OpenCPI integration. Upstream's text says no OpenCPI integration exists. Please check the wording. The integration is built, but it is not fully verified on hardware.
- `protocol/README.md`, 1 hunk: kept our `HH_RC_MAX_LINE` 2048 plus `HH_RC_MAX_ITEMS`. Upstream still says 512.
- `unknown.md`: removed on `main`, but other files link to it, so it is kept. Drop it here if it is not wanted.
- In the first two files, upstream's non-conflicting changes are kept.

## Tests run (host only, Ubuntu 18.04, Python 3.6.9)
- Build: OK, 0 errors, 21 warnings.
- CTest, 61 tests: 56 pass and 4 are skipped. Failures:
  - `atp_metrics_unit` fails on `datetime.fromisoformat`, which needs Python 3.7 or newer.
  - `hosttest_unit` has files that fail on `from __future__ import annotations` (Python 3.7 or newer). It fails the same way before the merge.
  - `test_radiod_opencpi` is flaky: the `rh_agent` stub sometimes misses a 300 ms deadline. It fails in some runs on the pre-merge branch too (4 of 10 there, about 1 of 6 here).
- `test_rh_agent_dry.sh`: 156 checks OK, 0 failures.

## Not tested
- The two Python suites under Python 3.7 or newer.
- ARM builds, or anything on a board.
- The 21 build warnings, which were not compared with the old branch.

## For review
- Please run the suite under your CI's Python version.
- Because this merge also brings in our 20 commits, you may want to review those and not only the three conflicts.
