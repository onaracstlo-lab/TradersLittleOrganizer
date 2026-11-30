# Build 761 / Process v184 — native MSI progress smoke remediation

## Evidence and scope

GitHub Actions run 46462840362 for Build 760 failed before signing/installing. Native Windows Python 3.13.16: 2353 passed, 75 skipped, one failure, one warning, eight subtests passed. The failing node is tests/behavior/test_build747_msi_update_progress.py::test_native_progress_window_opens_animates_and_closes_without_installing. Its broad substring begins at progressState and ends at the trap, including signerDiagnostics initialized from the unbound ExpectedSignerThumbprint parameter; StrictMode correctly rejects it. The production worker has a declared optional parameter with an empty default. No evidence of production signature failure or MSI destination failure from this run.

## Remediation

1. Separate the progress smoke's extracted state and helpers from all unrelated parameter-dependent worker logic; do not execute registry, signer or installation operations during UI smoke.
2. Keep strict mode, the actual distributed worker's WinForms UI, status transition, open/close handshake and full native PowerShell parse test unchanged in substance.
3. Add a cross-platform regression for the extraction boundary; required UI tokens present, non-UI dependencies absent. Inspect other worker extraction probes for analogous coupling.
4. Retain Build 760's signed per-MSI pin, exact publisher/profile continuity, final locked re-verification, explicit C:\.tlo fresh default, upgrade destination guard and native install/uninstall gate. No production worker change.
5. Advance both immutable source package versions and all current metadata, docs and manifests; preserve prior evidence in history. Run targeted and full regressions, source readiness, lint, imports and compilation. Never publish native acceptance based on source-only tests.
6. Re-run native Windows/Linux/macOS CI, signed MSI acceptance, and separate user-system recovery if required. Do not weaken strict mode, UI assertions, Authenticode, signing, destination or rollback checks to pass.

Build 760 historical plan: docs/history/REMEDIATION_PLAN_v760.md. Existing F: rollback issue is not modified by this test correction.

## Execution status

Final full application: 3534 passed, 45 skipped and one previously known environment-restricted failure. CP1252 subset: 300 passed, 4 skipped; focused MSI/doc subset: 62 passed, 7 skipped. Companion: 232 passed, 20 skipped. Version/reference, source-readiness, source compilation, lint, import-use, archive/database contamination and requirements layout checks complete. See REGRESSION_RESULTS_v761.txt and the paired process regression report. Native rerun still required.
