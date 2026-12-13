# Build 781 remediation: committed rename outcomes

A successful filesystem rename is committed before success logging or notification. All current inventory, music, and setlist paths are rebased to the actual destination. An error reply after a rename may be accepted only when the exact destination contains the original ordinary directory identity and the original exact entry is absent. Real access denial, ambiguous outcomes, and destination collisions are not suppressed. A Reverse-history or notification failure is a separate warning, not a failed rename; no unverified actionable Reverse record is emitted. Successful rename messages are not classified as errors based on text in folder names.

Regression: tests/behavior/test_build781_rename_outcome.py. Native acceptance remains pending. Build Process v190 is unchanged.

Directly selected renamed folder: When the selected show folder itself is renamed, final inventory verification follows its recorded new path rather than attempting to reopen the old path. The same registered storage identity must still be verified. If the renamed folder is itself a registered root, TLO refreshes its physical location and retains the canonical catalog prefix and inventory identity. Reverse remains subject to storage-identity verification; a registered-root move may require separate review.

Historical Build 780 context (not current acceptance):
# Build 780 remediation: GitHub run 48696147860

Run 48696147860 failed Linux tests and macOS smoke tests. Local reproduction found malformed requirement TLO-REM-779-01 (module-only test mapping, noncanonical atomization flag) and stale Build 778 third-party notices. Corrected the catalog to map an actual pytest function, use lowercase canonical fields, and synchronized release notices. Application runtime, rename/aggregation behavior and reference masters are unchanged. Native acceptance remains pending.

The existing local and three-platform release-readiness preflight now rejects malformed catalog entries and stale third-party notice build labels. The manual hidden OOXML revision property was also synchronized and its hygiene regression rerun.

Historical Build 779 context:
# Build 779 remediation: artist-numbered part aggregation

Consecutive artist-labelled audio parts such as HOOKER1 and HOOKER2 beneath a dated show are grouped before metadata resolution. The common label must match an artist-prefix token or the compact artist prefix, numbers must be 1..N, and all discovered audio beneath the parent must belong to those direct children. The parent receives the authoritative Show Name, including terminal parentheses and brackets; child names and contents are preserved. Re-inventory replaces the prior child rows and reconciles known members across the parent rename. Unrelated branches, gaps, lone parts and separately classified recordings are not newly merged.

Native release gates remain mandatory. See REGRESSION_RESULTS_v779.txt for actual current results.

Historical Build 778 evidence (not current acceptance):
Build 778 — Authoritative compliant rename: the resolved Artist Date Event Venue Location Show, with balanced trailing parentheses and brackets, is the only naming decision. Missing fields are allowed. Filesystem safety, relationship classification and original-path logging remain mandatory; no source-word, numeric or punctuation veto after resolution.

Regression: tests/behavior/test_build778_authoritative_rename.py. Native release acceptance pending.

Historical Build 777 context (not current evidence):
Build 777 / Process v187 — Portable event regression and audit dependency refresh

Build 776 hosted run 47731001843 exposed two independent release blockers. The Windows test_managed_file_reload_and_no_fallback used an LF-only byte replacement against a CRLF checkout; it silently failed to edit the fixture. The regression now explicitly constructs, modifies and reloads both LF and CRLF masters, verifies the modified bytes, and asserts old/new recognition and no fallback. Production event parsing was already line-ending-independent and is unchanged. The strict Linux/macOS audit reported 30 filelock 4.2.1 vulnerabilities; the audit-only lock now pins the universal filelock 4.3.3 wheel at its verified PyPI SHA-256. The wheel was downloaded with hash enforcement and declares Python >=3.11. All vulnerability, signing and native acceptance gates remain mandatory. The independently maintained events.txt and SQLite masters are unchanged.

Prior release evidence: docs/history/REMEDIATION_PLAN_v776.md. Current regression evidence: REGRESSION_RESULTS_v777.txt. Native acceptance remains pending.
