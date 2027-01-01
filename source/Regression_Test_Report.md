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

# Build 781 / Process v190 — source validation

Build 781 regression evidence was recorded in its own release report (not bundled here). A successful filesystem rename is committed before success logging or notification. All current inventory, music, and setlist paths are rebased to the actual destination. An error reply after a rename may be accepted only when the exact destination contains the original ordinary directory identity and the original exact entry is absent. Real access denial, ambiguous outcomes, and destination collisions are not suppressed. A Reverse-history or notification failure is a separate warning, not a failed rename; no unverified actionable Reverse record is emitted. Successful rename messages are not classified as errors based on text in folder names. Native acceptance remains pending.

When the selected show folder itself is renamed, final inventory verification follows its recorded new path rather than attempting to reopen the old path. The same registered storage identity must still be verified. If the renamed folder is itself a registered root, TLO refreshes its physical location and retains the canonical catalog prefix and inventory identity. Reverse remains subject to storage-identity verification; a registered-root move may require separate review.

Local CPython 3.13 full application run before the final directly-selected-root guard correction: 3892 passed, 14 skipped, 8 subtests passed (253.23 s). No failures. Final focused application run after that correction: 42 passed, including all 18 new parameterized rename-outcome cases and the storage identity suite. Prior focused rename/aggregation/storage log selection: 64 passed. Companion unchanged Process v190: 235 passed, 21 skipped, 2 subtests passed. The complete application suite was not repeated after the final guard correction; the affected storage and rename suites passed. Native Windows/macOS, signing, MSI, Ruff and hosted scans remain unverified. pytest-timeout was unavailable locally.
