TLO v2.0 Build 789 — Clarify the limits of audio header checks

The requirements, manual and FAQ explain that reading a header establishes only that the header can be parsed. Full Inventory skips corruption checks when both tagging and Deep Audio Check are off. Dry Run skips tag probes and decoding.

See REGRESSION_RESULTS_v789.txt for verification details.

Previous release

TLO v2.0 Build 788 — Fix Windows FLAC tag growth and identify the failing verification step

When FLAC metadata needs more space, TLO flushes the staged file through a writable handle before replacing the original. A bad file descriptor makes the check inconclusive and cannot justify deletion. Inventory reports the failing step, the first affected path, the error and the number of additional issues. A temporary tag restoration failure blocks tagging and renaming even when Deep Audio Check is off. The warning no longer recommends re-encoding. Build Process v190 and managed databases are unchanged.

Previous release

TLO v2.0 Build 787 — Preserve location when venue is unknown and reject conflicting online place tuples

Normalize Holland and The Netherlands to Netherlands in country-qualified path and selected-setlist location parsing, including without the city catalog. Recognize standalone Unknown as a missing venue marker. Preserve independently corroborated city/country and artist/date headers even without a venue. Before an online provider fills any venue/location fields, reject a place tuple with conflicting established city, region or country; retain existing source precedence and independent setlist.fm track candidates. A location-compatible online match may fill a missing venue. The Rockpile 1977-02-14 setlist with Unknown and Amsterdam, Holland resolves to Rockpile 1977-02-14 Amsterdam, Netherlands, not BBC Studios London. No change to Compliant folder identity, the Build 783–785 audio validation and corruption/tagging rules, reference masters or Build Process v190. Native CI and signing remain required.

Previous release

TLO v2.0 Build 786 — Align legacy Compliant-mode regression expectations

Build 785 hosted run 52341906710 failed 13 distinct regression cases (Linux 13, Windows stopped at the first, macOS smoke 3). Five older database-backed test files expected legacy Compliant parsing or catalog-driven name normalization. Build 782 explicitly requires the spaced Artist Date Venue Location or Artist - Album form and preserves the folder identity. The corrected tests verify rejection of city-before-date and nonspaced or Unicode dash separators, exact artist/name/album preservation including venue spelling, articles, apostrophes and nested recording qualifiers, and unchanged Non-compliant behavior. No production logic changes beyond release metadata. The Build 783–785 audio validation, corruption thresholds and skip-before-tagging behavior remain unchanged. Local validation stages copies of all three SQLite masters supplied November 29; they are not included in the source bundle. Build Process v190 remains unchanged; native CI and signing are required.

See the Build 786 historical regression summary.

Previous release

TLO v2.0 Build 785 — Skip inventory-only audio before tagging

All tagging modes exclude inventory-only audio formats before calling the tag writer, including WAV, AIFF, raw AAC, WMA, TTA and Shorten without Convert shn. They also skip temporary tag-write probes for those formats even when Deep Audio Check and tagging are both selected. Report each excluded file as TAG_EXCLUDED, without counting it as a failed tag write. Preserve excluded tracks in mixed-format setlist matching and track numbering so eligible tracks keep their original titles and positions. A show containing only inventory-only audio needs no tag writes or title matching and may pass Add New Shows tagging verification when other checks pass. Dry Run reports those exclusions without invoking the tag-format checker for them. Explicit Convert shn continues to permit tagging of the verified FLAC output. Deep Audio Check can still decode inventory-only audio, and the corruption threshold rules continue to count those formats as good for folder thresholds.

Build Process v190. Native CI and signing remain pending.

See tests/behavior/test_build785_tag_exclusions.py.

Previous release

TLO v2.0 Build 784 — Corruption thresholds count every music file

Folder-removal thresholds count every directly inventoried music file in the relevant folder or logical show, including all recognized audio formats and files excluded from tagging. The numerator counts only proven-corrupt files in tag-writable formats. Formats without a tag writer count as good for folder thresholds, including the 100% corrupt policy. Explicit Deep Audio Check can still identify a corrupt inventory-only file for the independent individual-file policy. When validating tag writes only, inventory-only audio is counted without a tag probe. Initial validation and later failed tag writes use the same calculation from a complete current music-file snapshot before removal.

Build Process v190. Native CI and signing remain pending.

See tests/behavior/test_build784_corruption_thresholds.py.

Previous release

TLO v2.0 Build 783 — Tag format checks

TLO checks the detected audio container before writing tags. Dry Run reports incompatible files. TLO inventories WAV, AIFF (.aif and .aiff) and raw .aac files and skips direct tagging for these extensions. AAC and Apple Lossless audio in .m4a files remain eligible. A recognized container mismatch alone does not trigger corruption removal.

For WavPack and Monkey's Audio, TLO skips a write if the existing APEv2 Track would conflict with the requested TrackNumber or Delete Extra Tags would remove Track. TLO still uses TrackNumber for new writes. Player support varies. These checks do not verify the accuracy of the setlist or the audio stream.

Build Process v190. Native CI and signing remain pending.

See tests/behavior/test_build783_tag_checks.py.

Previous release

TLO v2.0 Build 782 — Simplified Compliant mode

Compliant mode accepts only Artist YYYY-MM-DD Venue Location and Artist - Album. Put a space on each side of the date or hyphen. The first separator determines the form. The artist is the text before it. A dated album keeps the entire show name, including any notes. A dash album keeps everything after the separator, even a date. Artist in Album, Proper Grammar and artist aliases do not change those values.

Use the normal trailing x placeholders, such as 1985-06-xx or xxxx-xx-xx. A dated show can have incomplete place information. Enabled online lookups can supply setlists for complete dates. Thorough Setlist Matching compares additional track candidates when selected. Neither changes the album. Unmatched names are unidentified. Non-compliant parsing and Rename Compliantly retain their separate rules.

Build Process v190 is unchanged. Native CI and signing remain pending.

See tests/behavior/test_build782_compliant.py.

Historical notes follow.

# Build 781 / Process v190

A successful filesystem rename is committed before success logging or notification. All current inventory, music, and setlist paths are rebased to the actual destination. An error reply after a rename may be accepted only when the exact destination contains the original ordinary directory identity and the original exact entry is absent. Real access denial, ambiguous outcomes, and destination collisions are not suppressed. A Reverse-history or notification failure is a separate warning, not a failed rename; no unverified actionable Reverse record is emitted. Successful rename messages are not classified as errors based on text in folder names.

Regression: tests/behavior/test_build781_rename_outcome.py. Native acceptance remains pending. Build Process v190 is unchanged.

Directly selected renamed folder: When the selected show folder itself is renamed, final inventory verification follows its recorded new path rather than attempting to reopen the old path. The same registered storage identity must still be verified. If the renamed folder is itself a registered root, TLO refreshes its physical location and retains the canonical catalog prefix and inventory identity. Reverse remains subject to storage-identity verification; a registered-root move may require separate review.

Historical Build 780 context (not current acceptance):
# Build 780 / Process v190

Run 48696147860 failed Linux tests and macOS smoke tests. Local reproduction found malformed requirement TLO-REM-779-01 (module-only test mapping, noncanonical atomization flag) and stale Build 778 third-party notices. Corrected the catalog to map an actual pytest function, use lowercase canonical fields, and synchronized release notices. Application runtime, rename/aggregation behavior and reference masters are unchanged. Native acceptance remains pending.

Historical Build 779 context:
# Build 779 / Process v189: Artist-numbered part aggregation

Consecutive artist-labelled audio parts such as HOOKER1 and HOOKER2 beneath a dated show are grouped before metadata resolution. The common label must match an artist-prefix token or the compact artist prefix, numbers must be 1..N, and all discovered audio beneath the parent must belong to those direct children. The parent receives the authoritative Show Name, including terminal parentheses and brackets; child names and contents are preserved. Re-inventory replaces the prior child rows and reconciles known members across the parent rename. Unrelated branches, gaps, lone parts and separately classified recordings are not newly merged.

# Build 778 / Process v188: Authoritative compliant rename

Authoritative compliant rename: the resolved Artist Date Event Venue Location Show, with balanced trailing parentheses and brackets, is the only naming decision. Missing fields are allowed. Filesystem safety, relationship classification and original-path logging remain mandatory; no source-word, numeric or punctuation veto after resolution.

Native acceptance pending. See REGRESSION_RESULTS_v778.txt. Local focused regression and source preflight passed. Local focused regression and source preflight passed.

## Historical builds

# Build 777 / Process v187: Portable event regression and audit dependency refresh

Build 776 hosted run 47731001843 exposed two independent release blockers. The Windows test_managed_file_reload_and_no_fallback used an LF-only byte replacement against a CRLF checkout; it silently failed to edit the fixture. The regression now explicitly constructs, modifies and reloads both LF and CRLF masters, verifies the modified bytes, and asserts old/new recognition and no fallback. Production event parsing was already line-ending-independent and is unchanged. The strict Linux/macOS audit reported 30 filelock 4.2.1 vulnerabilities; the audit-only lock now pins the universal filelock 4.3.3 wheel at its verified PyPI SHA-256. The wheel was downloaded with hash enforcement and declares Python >=3.11. All vulnerability, signing and native acceptance gates remain mandatory. The independently maintained events.txt and SQLite masters are unchanged.

Local CPython 3.13.5 pinned application suite: 3665 passed, 191 skipped, zero failures. Process: 231 passed, 24 skipped, zero failures. All three strict audits passed.

Build 777 regression results are historical; native acceptance was pending.

## Historical builds

# Build 776 / Process v186: External managed event vocabulary

The event vocabulary is the fourth managed reference file: events.txt, alongside artists.sqlite, cities.sqlite and venues.sqlite. The release operator alone maintains the authoritative UTF-8 text file in C:\dev\ArtistDB-Master (or /mnt/c/dev/ArtistDB-Master, or the -ArtistDbRoot override). Raw solution source contains none of these four master files; the operator supplies them separately. Installed TLO reads TLOHome/TLO_DBs/events.txt at the start of each operation, shares an immutable snapshot with workers, and never creates, edits or substitutes the file. Missing or invalid data warns and disables new event recognition, while structural performer/honoree safeguards and previously cataloged exact show identities remain intact. Keep all seven section headers; one literal word or phrase per line, blank lines and # or ; comment lines allowed; matching is case-insensitive. Complete packages, MSI installation/upgrades and database-inclusive ZIP updates replace the managed file with the released master. Database-free ZIP updates omit and preserve it. Anyone modifying a local managed reference must save their own copy before updating and restore it afterward if desired. No separate event editing interface or automatic backup is provided.

Local validation: 3664 passed, 191 skipped, zero failures; process 231 passed, 24 skipped, zero failures. All Python files compile and Ruff and release hygiene passed. See REGRESSION_RESULTS_v776.txt; native acceptance pending.

## Historical builds

# Build 775 / Process v185: Recording relationship preservation and transfer reconciliation

## Current local acceptance
3655 passed, 0 failed, 191 skipped; 504 Python files compile. Ruff and release hygiene passed. See REGRESSION_RESULTS_v775.txt for local runtime and native acceptance limitations.


* Copy/Delete SHALL preserve individually corroborated recordings with uncertain relationships under distinct neutral catalog identities, without retagging or renaming their original folders, subject to overlap, transfer and integrity safeguards.
* Relationship classification SHALL retain exact FLAC name/size requirements for copies; a historical copy plus changed file sizes alone is not an alternate. Transfer outcomes SHALL reconcile each discovered group and record explicit safe-retention/transfer status.

See current regression results and remediation plan. Native acceptance pending.

## Historical status
# Build 774 / Process v185: Tribute performers and event context

* Non-compliant setlist processing SHALL distinguish explicitly identified performers from tribute honorees. Named tribute acts and positively supported multi-artist lineups are eligible; generic collection labels are not performers.
* Event detection SHALL recognize plural benefits/tributes and named celebration forms without treating tours or recording lineage as events; Add Identified Events remains the display control.

See current regression results and remediation plan. Native acceptance pending.

## Historical status
# Build 773 / Process v185: Structured setlist headers and safe metadata correction

* Non-compliant inventory SHALL recognize singular/plural Artist labels and coherent inline Artist/Date/Venue/Location tuples in supported field orders, using existing calendar and place matchers and uniquely matched Artist DB prefixes.
* Selected setlist performance dates SHALL refine compatible unknown or partial dates; standalone years are valid and upload/transfer/source credit dates are excluded. Conflicting complete dates are not overridden.
* Unmatched track, disc and generic collection placeholders SHALL not become artists. Rename SHALL allow corroborated placeholder replacement, duplicate ISO date removal and confirmed weak path field substitutions while retaining meaningful numeric identifiers and ordinary recording qualifiers.

See current regression results and remediation plan. Native acceptance pending.

## Historical status
# TLO v2.0 Build 772 / Process v185

* In non-compliant Copy/Delete, reject a show whose artist relies solely on unmatched raw folder/FLAC tag text or an ambiguous artist query. Retain the source untouched and report as unidentified; preview applies the same gate. Genuine DB-absent performers supported by independent setlist/structure evidence remain eligible.
* Allow a unique exact Artist DB alias followed by a complete spaced date to expand to its master in a compliant rename. Preserve all other identifier, date, recording and suffix guards; do not guess missing aliases.
* When existing artist evidence is missing or unmatched, recognize a unique exact multiword artist prefix in a bounded selected setlist header, including clearly separated trailing title text and uppercase artist labels. Never use arbitrary prose, tracklist mentions or conflicting artists. DB-confirmed header and credible filename evidence can replace raw dash-folder fallback.
* Allow a verified setlist artist to replace a format-only Artist - Album placeholder if the complete remaining album title and suffixes are identical.
* The November 29 supplied Artist DB contains CRB, RS and RTF but not JRAD (Joe Russo's Almost Dead master exists). Add JRAD via the external master maintenance workflow. No built-in alias exception or reference DB delivered.
* Process v185 remains unchanged; source candidate, native signing and installation acceptance pending.

Local regression: staged suite 3,769 passed / 45 skipped, final focused 46 passed, final database-free full suite 3,625 passed / 191 skipped, zero failures. Native acceptance pending. See REGRESSION_RESULTS_v772.txt.

## Previous source candidate: Build 771 / Process v185

* Restrict Artist–Album dash parsing to the logical show folder. Storage/collection ancestors such as abc-x-y-z are not artist/album evidence.
* Treat explicitly named same-show samples, end-of-set audio and supplemental versions as part of their audio-bearing parent, while retaining independently identified nested shows.
* Preserve separate, fully identified same-name recordings with corroborated existing tags when their recording relationship is uncertain: transfer without renaming, retagging, conversion or destructive corruption handling; use distinct collision labels in the catalog. Unverified identities remain untouched and are explicitly reported.
* Resolve independent nested shows deepest-first; do not transfer a parent that would swallow a retained independent child.
* Write copyDeleteSkipped.txt with recorded exception reasons, source, destination and status; include unidentified retained sources in unidentifiedShows.txt without adding them to destination inventory. Report moved-but-unretagged and tag-review cases.
* For reversal of a whole Copy/Delete run, enter the original source path, not the destination. Preview and inspect before confirming.
* Process v185 and external reference masters unchanged; this is a source candidate, not a signed release.

Local regression: clean full run 3,602 passed / 190 skipped before final guard refinement; latest full run 3,603 passed / 190 skipped with one literal source-contract failure, fixed and rechecked (34 passed, including 24 incident cases). Full pinned lint and release hygiene passed. Native acceptance pending. See REGRESSION_RESULTS_v771.txt.

## Previous source candidate: Build 770 / Process v185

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
