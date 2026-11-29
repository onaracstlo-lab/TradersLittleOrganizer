# Build 750 remediation plan and execution
Companion: TLO GitHub Build Process v173. Scope: Build 749 review dated November 28, 2026.

## Plan
1. Safety-first reverse remediation: prove pre-registration identity where available, otherwise require separate explicit confirmation; refuse contradictory identity. Record content evidence for new successful Tag Copies, preserve existing legacy evidence.
2. Inventory resilience and actionable migration: isolate root-specific failures, preserve cross-root preflight for remaining roots, repair missing generated IDs, allow confirmed skipping of invalid old entries without changing originals.
3. Recognition and UX: preserve venue delimiters, exact artist master priority, conservative embedded alias recognition, progress display resilience, event-code-based routing, copyable donation text and specific storage errors.
4. Documents and release integrity: update all active application and process references, record staged SHA-256 provenance, document prior catalog and parser changes, retain existing signing and source-contamination gates.
5. Test and package once: execute focused and broad regressions, pinned Ruff, hygiene and readiness, retain all source/test/doc assets. Verify manifest coverage and no reference database bytes in either ZIP.

## Scope decision
Actual reference databases, row corrections, alias cleanup, anchor fixes and database schema/metadata changes are excluded at the user's direction. No master content is changed. Existing validation and external staging remain in force. The native build records the hashes it actually stages, without adding master files to the solution. Historical logs lacking content manifests cannot be retroactively authenticated.

See REVIEW_749_DISPOSITION_v750.md for the result of every finding and REGRESSION_RESULTS_v750.txt for measured verification. All native signing/installer/hosted acceptance remains mandatory. One complete source candidate replaces the prior candidate; no interim ZIP is necessary.
