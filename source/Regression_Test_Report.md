# Build 777 / Process v187: Portable event regression and audit dependency refresh

Build 776 hosted run 47731001843 exposed two independent release blockers. The Windows test_managed_file_reload_and_no_fallback used an LF-only byte replacement against a CRLF checkout; it silently failed to edit the fixture. The regression now explicitly constructs, modifies and reloads both LF and CRLF masters, verifies the modified bytes, and asserts old/new recognition and no fallback. Production event parsing was already line-ending-independent and is unchanged. The strict Linux/macOS audit reported 30 filelock 4.2.1 vulnerabilities; the audit-only lock now pins the universal filelock 4.3.3 wheel at its verified PyPI SHA-256. The wheel was downloaded with hash enforcement and declares Python >=3.11. All vulnerability, signing and native acceptance gates remain mandatory. The independently maintained events.txt and SQLite masters are unchanged.

Local CPython 3.13.5 pinned application suite: 3665 passed, 191 skipped, zero failures. Process: 231 passed, 24 skipped, zero failures. All three strict audits passed.

See REGRESSION_RESULTS_v777.txt for current evidence; previous reports remain in docs/history.
