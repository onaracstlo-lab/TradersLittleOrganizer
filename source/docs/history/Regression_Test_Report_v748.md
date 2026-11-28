# Build 748 regression report

TLO v1.7 Build 748 — SOURCE CANDIDATE / NOT RELEASE-ATTESTED
Companion Build Process v171.

Staged local application suite (using previous Build 747 SQLite masters only as test fixtures):
- Full initial run: 3282 passed, 3 failed, 41 skipped, 1 deselected, 2 warnings, 8 subtests passed in 118.94 seconds.
- All three failures were current-document assertions still expecting Build Process v170; updated to v171 without changing the behavior being tested. Final targeted rerun of all three affected modules: 28 passed, 1 warning. All 3285 previously passing or corrected selected test cases have passing evidence across the runs; a second complete suite was not run after the assertion-only correction.
- Full command: env -u XDG_DATA_HOME PYTHONDONTWRITEBYTECODE=1 python -m pytest -q -p no:cacheprovider -k 'not test_process_pool_crash_retains_completed_groups'
- The one deselected test is the known environment-restricted multiprocessing socket test (separate Build 747 retry confirmed PermissionError). All tests retained; native CI still required.
- Application logic unchanged apart from release-version stamp. Prior supplied SQLite masters were staged for local regression only, then moved completely outside the delivered source tree.
- Process v171: 215 passed, 21 skipped, 1 warning in 2.33s; the new native PowerShell staging test was skipped because PowerShell is unavailable here.
- Ruff, source hygiene, independent release readiness, raw source database-free preflight: PASS.
- The only permitted CSVs are requirements/test-documentation CSVs. Verify the ZIP itself and its checksum manifest before delivery.
- Actual C:\dev\ArtistDB-Master workstation contents are not accessible here. Native staging, schema checks, hosted release, Windows signing and installation remain mandatory.
- Raw evidence: docs/validation/full748.txt, docs748.txt, preflight748.txt; process validation/process171-final.txt.
