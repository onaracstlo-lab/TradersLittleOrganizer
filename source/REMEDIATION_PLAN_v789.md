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

Prior release evidence: docs/history/REMEDIATION_PLAN_v776.md. Build 777 regression evidence was recorded in its own release report (not bundled here). Native acceptance remains pending.
