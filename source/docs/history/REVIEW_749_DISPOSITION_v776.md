Build 776 / Process v186 — External managed event vocabulary

The event vocabulary is the fourth managed reference file: events.txt, alongside artists.sqlite, cities.sqlite and venues.sqlite. The release operator alone maintains the authoritative UTF-8 text file in C:\dev\ArtistDB-Master (or /mnt/c/dev/ArtistDB-Master, or the -ArtistDbRoot override). Raw solution source contains none of these four master files; the operator supplies them separately. Installed TLO reads TLOHome/TLO_DBs/events.txt at the start of each operation, shares an immutable snapshot with workers, and never creates, edits or substitutes the file. Missing or invalid data warns and disables new event recognition, while structural performer/honoree safeguards and existing inventory identities remain intact. Keep all seven section headers; one literal word or phrase per line, blank lines and # or ; comment lines allowed; matching is case-insensitive. Complete packages, MSI installation/upgrades and database-inclusive ZIP updates replace the managed file with the released master. Database-free ZIP updates omit and preserve it. Anyone modifying a local managed reference must save their own copy before updating and restore it afterward if desired. No separate event editing interface or automatic backup is provided.

Previous build review (historical):
# Build 749 review disposition
Application Build 775 / companion Process v185; historical review disposition retained. The source package is not a native signed release.

| Finding | Remediation and evidence |
|---|---|
| H1 | Pre-registration history: examine the selected log's pre-registration storage observations, including archived observations, and require a strong matching disk and partition. If missing rather than contradictory, require separate explicit user confirmation per operation; CLI noninteractive/default refusal. Verified connected root and marker checks still apply. Contradictions remain non-overridable. |
| H2 | New successful Tag Copy records SHA-256 per regular file, length, relative name and directory structure; OS sidecars and permissions/timestamps alone do not block manifest comparison. Refuse changed bytes, new/missing non-sidecar entries or links, missing completion evidence, or incompatible source. Older timestamp-only evidence cannot be upgraded and retains conservative checks. Error describes missing completion separately. |
| M1 | Isolate storage registration errors per input; record path/name, skip reason and View Issues; preflight only remaining roots, still preventing cross-root duplicate mutations. |
| M2 | Deterministically generate missing legacy UUID fields. Report specific invalid entry/field; Manage Storage Identities offers explicit Skip Old Entry and records the decision without rewriting the original file. |
| M3 | Preserve commas and existing spaces/punctuation rather than joining words; allow safe addition of missing spaces and legitimate alias normalization. Reject general malformed display patterns in runtime. The existing staging checks remain; expanding hard rejection to the known legacy master defects and physically correcting rows is outside the scope of this build. |
| M4 | Exact master name wins over a competing alias, independent of prior cache state. True alias ambiguity remains unresolved. Artist row/alias hygiene deferred. |
| M5 | Refuse short/common opaque embedded aliases; accept whole-component exact matching and retain explicit verified date-abbreviation syntax. |
| M6 | MSI progress UI is best-effort: log startup failures and continue verified install. Display remaining executable names during shutdown wait. Signature, digest and file lock gates unchanged. |
| L1 | Count skipped evidence lines only in the chosen log, with its path. |
| L2 | Treat all-zero and all-F hex filler and additional generic OEM hardware identifiers as absent; do not discard legitimate repeated numeric geometry. |
| L3 | Clarify storage errors with inventory folder paths, names where available, and Connect / Replace or Register Backup Copy actions. |
| L4 | Blank-label message only applies to identity-disabled legacy runs. |
| L5 | Replace a specific hard-coded malformed venue value with a general enumerated-room and punctuation rule. |
| L6 | Classify Tag log by leading event code, not a folder name; retain known nonzero numeric summaries. |
| L7 | Donate opens selectable copyable details; document redundancy versus backup registration. |
| L8 | Move Reverse and Add Shows guidance to their respective manual sections. |
| C1 | Current instructions reference Process v185 and Build 775; earlier review dispositions are historical. Historical evidence remains labeled as such. |
| C2 | Use and record exactly pinned Ruff 0.16.10. |
| C3 | Native process records verified SHA-256 values of the three staged masters in BUILD_VERIFICATION and reconciles its source checksum. Master-internal metadata changes deferred. |
| C4 | Document reviewer-reported prior difference: 877 fewer artist masters, 314 retained as aliases, 563 no longer matched. Not a Build 762 data change; intent and reported comparison not independently confirmed. Prior inventories may require review before replacement. |
| C5 | Document earlier switch to SQLite venue matching (reviewer spot check: 8 of 10 headers versus 3 before). Real collection logs not supplied, so broader replay not performed. Regression fixtures exercise current parser. |
| DV1 | Venue anchor corrections deferred per user request; no physical reference data changes. |
| DC1 | City alias gaps deferred per user request; no physical reference data changes. |

## Test mapping
The new source regression module tests/behavior/test_build750_review_findings.py covers H1–H2, M1–M5, M6's static worker contract, L1–L2, L5–L6. Provenance uses tests/behavior/test_build750_reference_provenance.py and process tests/test_process_v173_reference_provenance.py. The existing suite covers real-media mutation safeguards, actual DB-backed parsing, logging, GUI text/menus, migration, packaging and documentation. Native PowerShell/Forms and hardware acceptance are not attested in this environment.

Final verification: 3,398 application tests passed (41 skipped and one environment-blocked test excluded); 217 process tests passed (21 skipped). Directly exercised the four exact artist names and five false-positive examples on the disposable reference catalogs, with expected results. Actual master contents remain untouched.
