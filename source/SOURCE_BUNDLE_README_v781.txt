TLO Source Bundle v781 — SOURCE CANDIDATE / NOT A RUNNABLE DISTRIBUTION
Traders Little Organizer v2.0 Build 781
Native GitHub Build Process: v190

Build 781 — Committed rename outcomes
A successful filesystem rename is committed before success logging or notification. All current inventory, music, and setlist paths are rebased to the actual destination. An error reply after a rename may be accepted only when the exact destination contains the original ordinary directory identity and the original exact entry is absent. Real access denial, ambiguous outcomes, and destination collisions are not suppressed. A Reverse-history or notification failure is a separate warning, not a failed rename; no unverified actionable Reverse record is emitted. Successful rename messages are not classified as errors based on text in folder names.

Directly selected renamed folder: When the selected show folder itself is renamed, final inventory verification follows its recorded new path rather than attempting to reopen the old path. The same registered storage identity must still be verified. If the renamed folder is itself a registered root, TLO refreshes its physical location and retains the canonical catalog prefix and inventory identity. Reverse remains subject to storage-identity verification; a registered-root move may require separate review.

Historical Build 780 — CI documentation remediation
Run 48696147860 failed Linux tests and macOS smoke tests. Local reproduction found malformed requirement TLO-REM-779-01 (module-only test mapping, noncanonical atomization flag) and stale Build 778 third-party notices. Corrected the catalog to map an actual pytest function, use lowercase canonical fields, and synchronized release notices. Application runtime, rename/aggregation behavior and reference masters are unchanged. Native acceptance remains pending.

Retained artist-numbered part aggregation
Consecutive artist-labelled audio parts such as HOOKER1 and HOOKER2 beneath a dated show are grouped before metadata resolution. The common label must match an artist-prefix token or the compact artist prefix, numbers must be 1..N, and all discovered audio beneath the parent must belong to those direct children. The parent receives the authoritative Show Name, including terminal parentheses and brackets; child names and contents are preserved. Re-inventory replaces the prior child rows and reconciles known members across the parent rename. Unrelated branches, gaps, lone parts and separately classified recordings are not newly merged.

Prior Build 778 — Authoritative compliant rename
Authoritative compliant rename: the resolved Artist Date Event Venue Location Show, with balanced trailing parentheses and brackets, is the only naming decision. Missing fields are allowed. Filesystem safety, relationship classification and original-path logging remain mandatory; no source-word, numeric or punctuation veto after resolution.

Build 776 hosted run 47731001843 exposed two independent release blockers. The Windows test_managed_file_reload_and_no_fallback used an LF-only byte replacement against a CRLF checkout; it silently failed to edit the fixture. The regression now explicitly constructs, modifies and reloads both LF and CRLF masters, verifies the modified bytes, and asserts old/new recognition and no fallback. Production event parsing was already line-ending-independent and is unchanged. The strict Linux/macOS audit reported 30 filelock 4.2.1 vulnerabilities; the audit-only lock now pins the universal filelock 4.3.3 wheel at its verified PyPI SHA-256. The wheel was downloaded with hash enforcement and declares Python >=3.11. All vulnerability, signing and native acceptance gates remain mandatory. The independently maintained events.txt and SQLite masters are unchanged.

Prior Build 776 — External managed event vocabulary

The event vocabulary is the fourth managed reference file: events.txt, alongside artists.sqlite, cities.sqlite and venues.sqlite. The release operator alone maintains the authoritative UTF-8 text file in C:\dev\ArtistDB-Master (or /mnt/c/dev/ArtistDB-Master, or the -ArtistDbRoot override). Raw solution source contains none of these four master files; the operator supplies them separately. Installed TLO reads TLOHome/TLO_DBs/events.txt at the start of each operation, shares an immutable snapshot with workers, and never creates, edits or substitutes the file. Missing or invalid data warns and disables new event recognition, while structural performer/honoree safeguards and previously cataloged exact show identities remain intact. Keep all seven section headers; one literal word or phrase per line, blank lines and # or ; comment lines allowed; matching is case-insensitive. Complete packages, MSI installation/upgrades and database-inclusive ZIP updates replace the managed file with the released master. Database-free ZIP updates omit and preserve it. Anyone modifying a local managed reference must save their own copy before updating and restore it afterward if desired. No separate event editing interface or automatic backup is provided.

Prior Build 775 — Recording relationship preservation and transfer reconciliation
* Copy/Delete SHALL preserve individually corroborated recordings with uncertain relationships under distinct neutral catalog identities, without retagging or renaming their original folders, subject to overlap, transfer and integrity safeguards.
* Relationship classification SHALL retain exact FLAC name/size requirements for copies; a historical copy plus changed file sizes alone is not an alternate. Transfer outcomes SHALL reconcile each discovered group and record explicit safe-retention/transfer status.

Historical features and staging instructions:
Build 774 — Tribute performers and event context
* Non-compliant setlist processing SHALL distinguish explicitly identified performers from tribute honorees. Named tribute acts and positively supported multi-artist lineups are eligible; generic collection labels are not performers.
* Event detection SHALL recognize plural benefits/tributes and named celebration forms without treating tours or recording lineage as events; Add Identified Events remains the display control.

Historical features and staging instructions:
Build 773 — Structured setlist headers and safe metadata correction
* Non-compliant inventory SHALL recognize singular/plural Artist labels and coherent inline Artist/Date/Venue/Location tuples in supported field orders, using existing calendar and place matchers and uniquely matched Artist DB prefixes.
* Selected setlist performance dates SHALL refine compatible unknown or partial dates; standalone years are valid and upload/transfer/source credit dates are excluded. Conflicting complete dates are not overridden.
* Unmatched track, disc and generic collection placeholders SHALL not become artists. Rename SHALL allow corroborated placeholder replacement, duplicate ISO date removal and confirmed weak path field substitutions while retaining meaningful numeric identifiers and ordinary recording qualifiers.

Historical features and staging instructions:
Build 772 — Artist identity evidence
* In non-compliant Copy/Delete, reject a show whose artist relies solely on unmatched raw folder/FLAC tag text or an ambiguous artist query. Retain the source untouched and report as unidentified; preview applies the same gate. Genuine DB-absent performers supported by independent setlist/structure evidence remain eligible.
* Allow a unique exact Artist DB alias followed by a complete spaced date to expand to its master in a compliant rename. Preserve all other identifier, date, recording and suffix guards; do not guess missing aliases.
* When existing artist evidence is missing or unmatched, recognize a unique exact multiword artist prefix in a bounded selected setlist header, including clearly separated trailing title text and uppercase artist labels. Never use arbitrary prose, tracklist mentions or conflicting artists. DB-confirmed header and credible filename evidence can replace raw dash-folder fallback.
* Allow a verified setlist artist to replace a format-only Artist - Album placeholder if the complete remaining album title and suffixes are identical.
* The November 29 supplied Artist DB contains CRB, RS and RTF but not JRAD (Joe Russo's Almost Dead master exists). Add JRAD via the external master maintenance workflow. No built-in alias exception or reference DB delivered.
* Process v185 remains unchanged; source candidate, native signing and installation acceptance pending.


Prior Copy/Delete identity and transfer safeguards
* Restrict Artist–Album dash parsing to the logical show folder. Storage/collection ancestors such as abc-x-y-z are not artist/album evidence.
* Treat explicitly named same-show samples, end-of-set audio and supplemental versions as part of their audio-bearing parent, while retaining independently identified nested shows.
* Preserve separate, fully identified same-name recordings with corroborated existing tags when their recording relationship is uncertain: transfer without renaming, retagging, conversion or destructive corruption handling; use distinct collision labels in the catalog. Unverified identities remain untouched and are explicitly reported.
* Resolve independent nested shows deepest-first; do not transfer a parent that would swallow a retained independent child.
* Write copyDeleteSkipped.txt with recorded exception reasons, source, destination and status; include unidentified retained sources in unidentifiedShows.txt without adding them to destination inventory. Report moved-but-unretagged and tag-review cases.
* For reversal of a whole Copy/Delete run, enter the original source path, not the destination. Preview and inspect before confirming.
* Process v185 and external reference masters unchanged; this is a source candidate, not a signed release.


Manual Tweaks SHALL rewrite only the selected catalog row's leaf using the stored volume-path namespace, independent of the host OS. Use forward slashes in rootless volume paths, including registered prefixes and UNC volume identifiers; correct mixed separators in the rewritten row and retain explicitly stored legacy physical roots and volume labels. Unrelated rows remain unchanged, and undo restores the original catalog bytes.

Manual Tweaks SHALL permit show-folder renames and same-filesystem corrections strictly within one real TLOHome/dups, TLOHome/staged, or TLOHome/readyForXfer working area. Protect the work-area roots, other TLOHome contents and ancestors; reject transfers between areas or into/out of TLOHome, redirected paths and existing destinations other than case-only renames of the same entry. Retain catalog, undo, and relationship-master safeguards.

Build 768 remediated the Build 765 deep review: guarded master creation and reversal, safe stopping and FLAC tag growth, multi-root lookup replay, and database-free test integrity. See docs/reviews/BUILD765_DEEP_REVIEW_REMEDIATION.md for the finding-by-finding disposition. The previous local suites completed without failures, but native Windows Run 46570681359 failed at the Build 767 bootlist path assertion; current tests use canonical volume/path formats.

Normalize explicit dotted trading folders containing a resolved full artist/date and verified venue.city,STATE followed by a recognizable source/FLAC tail. Drop the extraneous tail only when outside parentheses. Existing trailing parentheticals remain protected. Normalize SF,CA to San Francisco, CA. Never discard an unrecognized tail or conflicting place identity. Copy/Delete Original shall inventory only folders successfully transferred; safety skips or conflicts leave source folders and existing destination inventory untouched and are logged as not inventoried.

In non-compliant mode only, when Thorough Setlist Matching and at least one online lookup are enabled, TLO attempts a reverse artist lookup after normal artist resolution fails or an unresolved Artist DB alias collision remains. A valid complete date and credible catalog-recognized or explicitly labeled venue are required. Search the original venue and known city, then at most two same-display venue aliases only after no usable match; never search by date alone or substitute a historical venue name. Returned date, venue and known geography must agree. A unique eligible artist requires independent local artist corroboration or agreement of both enabled services, and complete local city and region or country. Incomplete responses, competing eligible artists or unrelated metadata conflicts prevent automatic adoption. Never replace an existing artist. Existing lookup rules, mode defaults and source precedence are unchanged. Completed query results are cached for the run; rate limits still apply.

No GitHub Build Process artifact is included in this source bundle. The process is independently versioned and distributed as its own separate package (TLO_GitHub_Build_Process_v<PROCESS>.zip); the source bundle shall contain no GitHub Build Process files or transient build-process helpers. Use Process v190 and pass -bnumber 781 to Run-TLO-GitHub-Build.ps1 (external build process).
tlo-main.py: Main GUI. tlo-search.py: collection search. The locked native toolchain remains PyInstaller 6.22.3 and source-built FFmpeg. No prebuilt FFmpeg static release asset is downloaded.
See SOURCE.txt, THIRD_PARTY_NOTICES.txt, LICENSE, TLO_Inventory_Requirements_Working_v781.docx, TLO_Inventory_User_Manual_v781.rtf, RELEASE_NOTES_v781.txt, docs/history/WINDOWS_TEST_REMEDIATION_v677.csv.
Use independently versioned Build Process v185, unchanged. Includes updated source, tests, current requirements/catalog/manual and release notes.
This source bundle excludes reference database files, related CSV exports and sidecars. Stage the approved external reference masters with Process v190. See docs/history/SOURCE_BUNDLE_README_v762.txt for exact external-master staging and release procedure.
Review RELEASE_NOTES_v781.txt and REGRESSION_RESULTS_v781.txt before native CI. This is not a signed installer or update.
Use Dry Run before Rename Compliantly or Reverse. New dated masters support guarded transaction-level Reverse; select the master, review the confirmation, then refresh inventory after reversal. Existing ordinary Reverse audits remain in TLOHome/logs/reverseFolders.log. Legacy non-date consolidation is not automatically reversible. Manual Tweaks undo is separate. The Windows deleteReplacedFolders.bat deferred old-folder cleanup template uses permanent rmdir /s /q only after safe-target and volume-label verification; it has no undo. See the historical source README and current User Manual for the complete cleanup procedure.

Copy/Delete reconciliation: open TLOHome/copyDeleteReconciliation.txt for final status by source. The separate copyDeleteSkipped.txt excludes routine successful transfers. A cleanup_review entry identifies the verified destination and warns of potentially incomplete source cleanup.

For a first database-free ZIP upgrade from a version without events.txt, copy the separately supplied master into TLOHome/TLO_DBs/events.txt before running Inventory or Tag. The DB-free ZIP itself does not add it.
