# Build 765 deep review disposition — Build 768 source candidate

The attached deep review was used as the remediation baseline. Builds 766–767 corrected the earlier non-DB contract regressions and the user's dotted-folder/transfer case. Build 768 retains those fixes. No external master DB or Process v185 change; native acceptance is not attested.

| Finding | Disposition and evidence |
|---|---|
| H1 | Per-test requires_reference_db marker skips missing external masters outside CI; CI requires the named masters. Existing malformed masters are not skipped. Pin pytest-timeout 2.4.0 (120 seconds). Patch the auxiliary Search modal error path. Report full-suite totals in REGRESSION_RESULTS_v768.txt. |
| M1 / L2 | Candidate family members run the applicable corruption gate before any physical master move; cache outcomes for the normal group loop. Any confirmed corruption, unverifiable audio, unresolved metadata or unsafe artist prevents the family move. Shared helper regression: test_corruption_blocks_entire_master_before_move. |
| M2 | New schema-2 history binds resolved parent and directory identity, with checks in both Reverse and recovery. Linux ancestor-link regression passes; Windows mapped/SUBST, junctions, and network storage identities require native verification. Existing schema-1 history retains its conservative guard. |
| M3 | Restored history is retired durably after unit reversal; ordinary Reverse remains available. Mixed active broad selections refuse with narrower-path/explicit-log instructions rather than silently hiding ordinary operations. Tests cover child restoration, spent histories, mixed roots. Interrupted legacy histories can still require exact-path recovery. |
| M4 | Accepted fail-closed design, with actionable unsupported atomic-rename error and regression on EINVAL. Do not implement rename-over-reserved-empty-directory: an external process can replace that reservation in the race window, violating the existing no-overwrite guarantee. WSL/NFS/SMB native alternative remains pending. |
| M5 | Preserve the user's exact basename/byte-size copy definition. Size-only changes on a historical copy no longer justify alternate; mark uncertain and keep the physical marker. Preserve size-based duplicate removal and transfer verification. Do not switch to declared MD5 (not verified PCM) as proof of duplication. |
| M6 | GUI quit and SIGINT request cancellation and wait for the active worker; shared multiprocessing events propagate cancel/pause to workers, avoiding a socket-backed manager dependency. FLAC tag-growth saves are staged, fsynced and atomically replaced; when metadata fits, keep existing padding, avoiding audio payload resizing. Non-FLAC in-place saves and abrupt external termination are not made fully crash-safe. Native GUI and drive-eject acceptance pending. |
| M7 | Run-scoped exact provider query results, empty results and failures are shared by preview/Tag and passed to workers; local fingerprint/drift safeguards remain. Replay test verifies single provider call and independent copies of results. |
| L1 | Strip resolved venue/location tokens before forming timing/part hints, preferring explicit trailing evidence. The Evening Muse early/late and Side A Club cases covered. |
| L3 | Protect journaled master entries from corruption-folder Trash, deleteDupes, Manual Tweaks, compliant rename, Copy/Delete and ordinary Reverse. Reverse master first. Files within members can still be repaired/tagged; external modifications may cause safe Reverse refusal. |
| L4 | Exclusive same-directory temporary paths for both indexes; fsync and atomic replace each, publishing bootlist.csv last. Three files are not a single atomic transaction; exact-key readers tolerate mismatches; re-inventory after interruption. |
| L5 | Contradictory TLO-K-0027 corrected in place. TLO-02-0088, TLO-03-0024 and TLO-K-0027 mapped plus new review-specific requirements. Catalog-wide remaining unmapped requirements are honestly retained; no fabricated coverage. |
| L6 | Current notices, FAQ, README, document versions and prior review disposition corrected; historical prose in archived documents stays historical. |
| L7 | Separate pure classifier tests from Search join; dynamic Tk detection discriminates explicit non-GUI loaders while retaining unknown-loader gating. Category markers already restored. |
| I1 | Online query replay eliminates repeated preflight queries; full filesystem walks and local fingerprint validation intentionally retained for safety. NAS-scale performance not benchmarked. |
| I2 | Uncertain records displayed independently, not under a verified relationship header. |
| I3 | Preserve collision markers intentionally as safety information; no automatic removal without positive evidence. |
| I4 | Legacy collision helper retained for historical regression compatibility; production uses relationship_conflicts. |

All new focused behavior tests are in test_build768_deep_review.py. The source package is not a signed runnable distribution.
