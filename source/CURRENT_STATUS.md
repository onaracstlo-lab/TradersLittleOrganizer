# TLO v2.0 Build 770 / Process v185

* Correct the actual single-folder / legacy Manual Tweaks catalog writer, which appended a Windows backslash to rootless bootlist paths. Use host-independent stored-path operations, preserve stored parent/volume and explicit legacy backup roots, and correct previously mixed separators when a row is rewritten. Undo retains original bytes.
* Reproduce the Build 769 hosted Windows failure using the Windows path implementation on POSIX; retain the exact failed assertion and strengthen the older integration test to compare raw canonical output. Add Windows/POSIX namespace cases, all three working-area mixed-row repairs, and exact undo tests. No release gate change.
* No database or companion Process v185 change.

Local full suites: 3,580 passed / 190 skipped database-free; 3,725 passed / 45 skipped with staged masters; zero failures in both. Focused regression: 186 passed. Native acceptance pending; see REGRESSION_RESULTS_v770.txt.

## Previous source candidate: Build 769 / Process v185

* Permit Manual Tweaks full-path pairs and legacy in-place corrections strictly within the same real dups, staged or readyForXfer working area under TLOHome, including nested show paths. Keep root, protected metadata, cross-area, redirection, overlap, overwrite and relationship-master protections. Normal inventory/tag handling and undo remain.
* Correct the Build 767 Windows regression's native-path assertion and existing-row fixture to use the exact canonical bootlist volume/path format. Correct Build 768 physical-parent assertion to use its production comparison key. No change to drive-letter-free bootlist storage. Preserve historical hosted failure Run 46570681359; native rerun required.
* No source master database or companion Process v185 change.

Local full suites: 3,545 passed / 190 skipped database-free; 3,690 passed / 45 skipped with staged masters; zero failures in both. Focused regression: 93 passed. Hosted Windows Run 46573527521 subsequently failed (2727 passed, 79 skipped, 1 failed) in the new exact legacy in-place path assertion; signing was not reached. See docs/history/REGRESSION_RESULTS_v769.txt.

## Previous source candidate: Build 768 / Process v185

Remediate Build 765 deep review: gate dated masters on all members before move, validate physical parent identity, retire spent master operations, protect journaled members, prevent size-only copy-to-alternate churn, wait for safe GUI cancellation, protect FLAC tag growth, replay multi-root online evidence, separate database-dependent tests, and publish catalog sidecars using exclusive temporary files. Local full-suite runs: 3,510 passed / 190 skipped without masters; 3,655 passed / 45 skipped with masters; zero failures in either run. Final targeted follow-up 54 passed. Hosted Windows run 46570681359 subsequently failed at the nonportable Build 767 test assertion (2699 passed, 77 skipped, 1 failed); signing was not reached.

## Previous source candidate: Build 767 / Process v185

Normalize explicit dotted trading folders containing a resolved full artist/date and verified venue.city,STATE followed by a recognizable source/FLAC tail. Drop the extraneous tail only when outside parentheses. Existing trailing parentheticals remain protected. Normalize SF,CA to San Francisco, CA. Never discard an unrecognized tail or conflicting place identity. Copy/Delete Original shall inventory only folders successfully transferred; safety skips or conflicts leave source folders and existing destination inventory untouched and are logged as not inventoried. Local focused suite: 97 passed; full application suite had no new failures. Four document-version assertions corrected and rechecked; one inherited multiprocessing environment failure remains. Native acceptance pending.

## Previous source candidate: Build 766 / Process v185

Source candidate: guarded reverse artist lookup for unresolved dated performances, Thorough mode only. Existing relationship, event, tag and installer behavior retained. Local suite: 3626 passed, 45 skipped, one inherited environment-limited multiprocessing failure; 28 new tests passed and direct live etreeDB results verified. Live setlist.fm and native acceptance pending.

## Previous source candidate: Build 765 / Process v185

Source candidate. Flat mixed relationships, multi-root mutation preflight, Tag and Add Shows handling, and new dated master reversal. Local focused tests passed; native CI, real media tag/GUI/install validation and signing pending.

## Previous source candidate: Build 764 / Process v185

Source candidate. Reported trade-header metadata, preferences, automatic startup discovery and trademark changes. Native CI and signing pending.

## Previous source candidate: Build 763 / Process v185

Source candidate: new recording relationships, guarded same-parent master aggregation, and grouped Search. Local direct tests passed; full native CI, signing and manual GUI verification pending.

## Historical baseline: Build 762 / Process v185

Build 762 adds explicit full-folder-path Manual Tweaks batches, including same-filesystem cross-parent moves, normal destination inventory, precise old-record cleanup, and metadata-only undo. Existing single-folder and legacy leaf-name workflows remain. Native acceptance pending.

Retained Build 758 event safeguards: Add Identified Events is OFF by default. Non-compliant inventory collects evidence after the normal artist/date/venue/location resolution; no new event is inserted into a show identity unless the option is enabled. Use Dry Run first and review EVENT_ADD notes. New additions are permitted only for previously unlisted shows with complete place metadata and a safe target path. Existing independently bounded folder events or an exactly matching prior show identity are retained; conflicting evidence cannot add a new event. Tours, generic live, unnumbered songs, dedications, recording positions and venue names are not event candidates. Tour-named collection descriptors and festival compilations remain supported. Review any incorrect Build 757 names manually; this build does not bulk undo existing names or tags.

Run 46462840362 (prior Build 760) stopped at the native progress-window smoke because its extracted fragment depended on an unset signer parameter. Build 761 narrowed the fixture to UI-only state and helper functions; production worker and all security gates are unchanged. Native acceptance pending.

MSI signer authorization survives normal Artifact Signing issuer rotation; preserve exact TLOHome drive and path; add fail-closed destination and rollback diagnostics. Prior UTF-8 test I/O and event safeguards retained. Native acceptance pending; older cached installers may need separate recovery.
