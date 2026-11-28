# TLO Build 749 / Process v172 — regression test report

## Application

Final local Python 3.12 test suite:
- 3,357 passed, 41 skipped, one deselected; eight subtests passed.
- 128.80 seconds; two warnings (pytest dependency deprecation and an intentional duplicate ZIP member fixture).
- 72 new review-finding parameterized tests passed.
- The single excluded test, test_process_pool_crash_retains_completed_groups, was attempted separately; the environment denies AF_UNIX socket creation for the multiprocessing manager, so that test failed to start (PermissionError/EOFError). No application result for that test is claimed.
- Other skips are native Windows, PowerShell/Forms, Tk/display and unavailable FLAC fixture-encoder tests; these remain required when the platform/dependencies exist.

Ruff 0.17.6 with project configuration, current document/canonical requirements-catalog consistency, release-readiness and source hygiene all passed locally. The test suite used copies of the earlier external master data, repaired using the included tool; none of those databases is delivered in the source ZIP.

The new suite covers immutable Tag Copy operation completion and archival rewrites, fail-closed legacy operations, hardware placeholders, markerless subfolders, storage names/history/migration, Windows path case, foreign UNC evidence, Add Shows logger isolation, archive token validation, SQL data guard and installer exclusions. Existing artist/venue/date and transfer regression cases also pass.

## Reference masters

All three SQLite integrity and foreign-key checks passed. The staged city master has 11,676 canonical records, 3,579 alternate city names, 7,071 alternate region names and 1,142 fuzzy review guards. The venue master has 56,316 distinct anchors. The repair tool merged 375 equivalent city rows, normalized 19 region records and removed one dead guard; 17 malformed venue displays were corrected or removed. Retention of genuinely distinct or unresolved historical places is intentional.

Run the report-first tool against the actual external master folder before invoking the native process. The workspace baseline copies are test-only. Do not ship them or overwrite more recent master data with them.

## Companion process

216 tests passed, 21 skipped, no failures. Native PowerShell and companion package checks remain required on supported hosts. ZIP artifacts have exact member/checksum verification and no database payload files.

## Native acceptance remaining

Native hosted platform tests and pinned lint, native PowerShell/WiX and signed MSI upgrade, security scanning, release signing and publication checks remain mandatory. This is a complete source candidate, not an attestation that signed binaries have been built or installed.
