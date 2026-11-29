# Build 750 / Process v173 regression test report

## Final application regression
- Python 3.12, pinned Ruff 0.16.10 and disposable reference catalog copies.
- **3,398 passed, 41 skipped, 1 deselected, 2 warnings, 8 subtests passed** in 131.17 seconds. No failures in the final runnable suite.
- The excluded test `test_process_pool_crash_retains_completed_groups` was attempted; the sandbox prohibits AF_UNIX socket creation (PermissionError 1 followed by EOFError). Native CI remains responsible for it.
- Skips are native Windows/PowerShell/Forms, Tk/display, and unavailable fixture FLAC encoder. Two warnings are pytest dependency deprecation and intentional duplicate ZIP fixture.
- New review suite: 39 parameterized tests; new reference provenance suite: 2 cases. Regressions for storage, migration, log routing, artist matching, venue punctuation and copy reversal all passed.
- In a separate real-catalog probe on the disposable copies, all four cited exact artist names identified themselves; all five cited false-positive examples returned no matches at both helper levels.
- Ruff 0.16.10 passed. Current document metadata, canonical catalog text, and source readiness gates passed. Rendered DOCX pages reviewed.

## Reference data scope
The external masters were not changed. The prior disposable fixture copies passed SQLite integrity and foreign-key checks plus the existing city/venue staging validators. These files were removed from the source before packaging. No test database hash is represented as a production master hash. Process v173 records the actual native staged SHA-256 values.

## Companion process
217 passed, 21 skipped, one dependency warning in 3.24 seconds; no failures. The process suite exercises the database-free gate and the new provenance invocation order.

## Native acceptance
No native signed MSI, executable or hosted release was built here. Retained mandatory acceptance includes native Windows/Linux/macOS tests, pinned lint, scan, signed MSI install/upgrade/uninstall and integrity checks. The build cannot be promoted based on local tests alone.
