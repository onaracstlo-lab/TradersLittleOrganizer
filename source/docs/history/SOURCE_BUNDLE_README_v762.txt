TLO Source Bundle v762 — SOURCE CANDIDATE / NOT A RUNNABLE DISTRIBUTION
Traders Little Organizer v2.0 Build 762
Native GitHub Build Process: v185

Current functionality
---------------------
Build 761 corrected the native Windows progress-window smoke fixture, which had extracted unrelated signer and installer state. The fixture now executes only the UI initialization and three helper functions. Retains strict mode, actual progress display and close handshake, full worker parsing and all installer/signature gates. That historical fixture-only correction did not change production behavior.
Windows pre-signing test portability: explicit UTF-8 for repository-owned test text I/O; regression simulates CP1252, preserving strict decoding and all release gates. No application behavior, event policy or database changes.
Retained event behavior: Add Identified Events is OFF by default. Non-compliant inventory collects evidence after the normal artist/date/venue/location resolution; no new event is inserted into a show identity unless the option is enabled. Use Dry Run first and review EVENT_ADD notes. New additions are permitted only for previously unlisted shows with complete place metadata and a safe target path. Existing independently bounded folder events or an exactly matching prior show identity are retained; conflicting evidence cannot add a new event. Tours, generic live, unnumbered songs, dedications, recording positions and venue names are not event candidates. Tour-named collection descriptors and festival compilations remain supported. Review any incorrect Build 757 names manually; this build does not bulk undo existing names or tags. The existing bytecode-free compilation and all signing, MSI and build gates are retained.
The automatic MSI updater shall require the independently signed release asset hash, valid Authenticode on the installed TLO executable and candidate MSI, and matching nonempty publisher. When signed MSI metadata supplies a leaf signer thumbprint, it shall match the verified MSI certificate exactly; a renewed leaf additionally requires the same unambiguous Microsoft Artifact Signing Public Trust profile-specific EKU, without historical issuing CA equality. Legacy signed metadata without the leaf field retains exact-certificate or same-profile and same-validated-issuer continuity. Malformed, mismatched or unverifiable identity shall refuse installation, with a stage-specific diagnostic log; reverify the MSI hash and Authenticode under the final file lock. MSI setup shall default to C:\.tlo for a fresh install with no saved choice, independent of available free space on other drives. Preserve the fully qualified saved MSI DataHome on automatic upgrades; require agreement with a nonblank persisted user TLOHome, block missing/unavailable/conflicting paths and pass an explicit destination and independently repeated expected path to MSI. The candidate MSI shall reject resolved destination drift before file changes. Verify installed data home and the three managed databases after upgrade. Never disable rollback, modify drive security, or move/delete user inventory in response to installer failure. Existing older executables retain their existing worker until upgraded; one verified manual MSI bootstrap may be necessary.
Public version 2.0; Search menu labels Inventory, Artist DB, City DB and Venue DB. Auxiliary Artist, City and Venue checkboxes and routing remain unchanged.
Remediate Build 749 review: recover pre-registration Reverse safely, record content-based Tag Copy completion, isolate failing inventory roots, repair legacy registration migration, preserve venue punctuation, prioritize exact artist names, constrain ambiguous artist aliases, and make MSI progress display best-effort. Clarify errors, donation details, and documentation. External masters unchanged. The database-free solution ZIP stages no databases; the companion process stages exactly three approved masters externally and verifies bytes.

Replace the blank Windows MSI auto-update console with a responsive, independent progress window. Report installer and signature verification, shutdown waits, installation and restart, with an animated indeterminate progress bar and elapsed time. Show explicit errors and reboot-required notice. Keep all signed update gates and file-lock safeguards unchanged. Database master contents unchanged in that preceding application change.

When updating an existing MSI-installed TLO, choose Yes to install the verified download. TLO closes and normally a separate Traders Little Organizer Update window displays the current step, animated activity and elapsed time. If the progress window cannot open, the verified update continues and a warning is logged. Installation can take several minutes; leave all TLO windows closed. The updated application relaunches automatically after a successful update, unless Windows needs a restart. If installation fails, the window closes and an error identifies the diagnostic log. There is no progress percentage or cancellation button while the installer replaces files. The installed application controls the update handoff: the first upgrade from a version without the update progress window uses that version's updater. Portable installations still use the native MSI UI.

Close legacy storage-identity SQLite connections explicitly on success and failure, including test setup. Use the existing read-only catalog opener. Preserve log-owned identity, migration backups and reversal safeguards. Database master contents unchanged in that preceding application change.

Make existing inventory and folder-operation logs the storage identity source. Refresh minimal verified disk and partition identifiers on log write opens; migrate legacy JSON/SQLite evidence safely; preserve old logs, separate roots, and reversal safeguards. Database master contents unchanged in that preceding application change.

Retained application changes from earlier builds:
Bound generic ancestor artist evidence to the selected root and prevent explicit dated artist text or existing tags from being replaced by container names; fold accent queries against the Artist DB; report non-Latin unrepresentable artists as unidentified; use the actual rename guard in Dry Run; lock mutating CLI Tag, GUI Tag and duplicate cleanup. Exclude TLO work/held-original directories from Tag Copy and Copy Requests; refuse Copy/Delete when held data is nested; retain duplicate-repair originals with source-relative provenance and log repairs; warn to re-inventory after moves; align home options, safe confirmation defaults, auxiliary search and CLI preview.

Fix native Windows re-inventory metadata backup finalization: finish the ZIP, flush and fsync the writable stream, close it, then atomically publish it. A durability failure still prevents inventory replacement and preserves prior metadata. Build 741 used Process v169; the database masters remain unchanged.

Correct source-owned remediation evidence: match the packaged build number, keep the exact 25 Build 681 review dispositions, and preserve STORAGE736 and RENAME737 in supplemental_findings. Source hygiene now rejects stale identity, invalid/missing dispositions and contaminated finding namespaces. The independent release-readiness gate introduced before Build 741 remains mandatory in Process v185.


Use same-volume retained originals and declared FLAC audio MD5 equality in duplicate repair; improve Artist/City/Venue search, shared read-only home resolution and explicit setlist.fm upgraded-access preference; fail CI startup without Tk; reconcile current documents and archive superseded notes.

The preceding safety iteration resolves the review safety and catalog findings: native Windows PowerShell location, lock-file validation and private recovery locks, sidecar filtering and consistent audio/video roles, read-only UNC-safe catalog access and SQLite-only venue recognition. See the remediation plan for scope and outstanding findings.

Rename Compliantly expands verified alphanumeric Artist DB trading aliases and omits narrow ordinary dotted source/media tails (e.g. rw2c2002-03-24.aud.flac16), preserving the resolved performance name and other identity safeguards.

Manage Storage Identities is available in Main. Registration separates physical disk/partition, inventory folder and logical backup relationship. Numbered log headers contain minimal disk and partition IDs and last-seen observations. The existing folderOperations.log preserves durable registration and reversal history; no active storage JSON or SQLite database is required. Legacy stores are read once for migration and left intact as backups. The root marker remains a fallback and distinguishes folders on the same partition. Re-inventory requires explicit approval at 25% or more previous performances lost/changed; fresh logs and prior metadata snapshots safeguard the previous inventory. Use the GUI, not system commands. See the manual and FAQ.

This source candidate contains TLO inventory, tagging, Add New Shows, Manual Tweaks, copy requests, search, log research, folder reversal and duplicate cleanup. The Main hamburger includes Search (Inventory, Artist DB, City DB, Venue DB) and Reverse. Search preloads the clipboard; Reverse uses a single fully qualified Path(s), requires affirmative default-No confirmation, honors Dry Run, and uses the existing locked folder reversal engine. Ordinary Reverse does not restore audio tags or inventory records. See the User Manual for workflow details.

Undated Artist - Album writes the album title only even with Artist In Album Tag checked. Rename Compliantly normalizes the artist/album separator with one space on each side of the dash and preserves other identity information. The date-conflict validator compares distinct dates and only accepts uniquely corroborated performance evidence. Metadata evidence retains full drive, UNC and WSL mount paths. Venue matching preserves historical names and rejects unsafe or ambiguous changes.

The local createWindowsDist.ps1 helper builds eight onefile executables; v185 regenerates the hosted hybrid/shared-onedir distribution script.

No GitHub Build Process artifact is included in this source bundle.
The build process is independently versioned and distributed as its own separate package.

Entry points
------------
tlo-main.py: Main GUI.
tlo-search.py: collection search.
searchAuxDBs.py: read-only Artist, City, or Venue catalog search.
tlo-gi.py: inventory CLI.
tlo-tag.py: audio tagger CLI.
tlo-research.py: metadata log research.
tlo-reverse.py: folder reversal, Manual Tweaks undo, and interrupted staging recovery CLI.
tlo-deleteDupes.py: duplicate-folder review/cleanup.

Current release files
---------------------
TLO_Inventory_User_Manual_v762.rtf
TLO_Inventory_Requirements_Working_v762.docx
TLO_Requirements_Catalog_v762.csv
TLO-FAQ.txt
CHANGES_v762.txt
SOURCE_BUNDLE_README_v762.txt
BUILD_VERIFICATION_v762.txt
REGRESSION_RESULTS_v762.txt
RELEASE_NOTES_v762.txt
REMEDIATION_PLAN_v762.md
FINAL_DOCUMENTATION_AUDIT_v762.md
TLO_RELEASE_REMEDIATION.json
CURRENT_STATUS.md
SHA256SUMS_v762.txt
SOURCE.txt
THIRD_PARTY_NOTICES.txt
LICENSE
docs/history/TEST_PLATFORM_OWNERSHIP_v677.md
docs/history/WINDOWS_TEST_REMEDIATION_v677.csv (archival Windows CI incident matrix)
docs/history/WINDOWS_TEST_REMEDIATION_v680.csv (archival Windows CI checklist)

Build and publication
---------------------
Use TLO_GitHub_Build_Process_v185.zip separately. From PowerShell:
  .\Run-TLO-GitHub-Build.ps1 -vnumber 2.0 -bnumber 762 -RepositoryPreflightOnly
  .\Run-TLO-GitHub-Build.ps1 -vnumber 2.0 -bnumber 762

Every successful build is a public pre-release by default; production promotion is manual. Preserve each build ZIP; never overwrite or reuse an earlier build. Full native Windows, Linux and macOS tests, pinned Ruff, build, scan, signing and MSI gates must pass before publication/promotion as applicable. Source Git SSH-signed commit and annotated pre-release tag must be GitHub-verified before source publication. The source tree must not contain bytecode or generated caches. The offline AST audit is not proof of Ruff success.

Data and installation
---------------------
A complete hosted distribution includes the three authoritative reference masters TLOHome/TLO_DBs/artists.sqlite, cities.sqlite and venues.sqlite. The delivered source ZIP contains no database data. Process v185 resolves C:\dev\ArtistDB-Master (WSL /mnt/c/dev/ArtistDB-Master) and stages only those three current masters in a temporary build snapshot, checking SHA-256. It refuses missing/empty masters or database contamination in the source. For standalone source tests or local native builds, copy the same three files from the external master directory into TLO_DBs of a disposable extracted working tree first; do not add them to the solution ZIP. The requirements catalog and historical test/requirements CSVs are documentation, not database exports. Only cities.sqlite is the physical city reference. Runtime never substitutes a database from the executable directory. An alternate TLOHome needs its own references.

Windows MSI directly manages these three database files; user preferences, inventory, logs, setlists and unmanaged TLOHome content are preserved across upgrades/uninstall. Back up customized database files before an upgrade; the installer can replace or remove its own database files. Linux/WSL/macOS use portable ZIPs. Portable overlay updates may leave obsolete artist-only search executables from earlier versions; remove only the obsolete utility after the new searchAuxDBs is installed. Do not remove TLOHome.

Windows acceptance diagnostics
------------------------------
The opt-in tools/Test-TLO-Windows-Acceptance.ps1 checks the explicit TLOHome path and permissions without installing applications or mutating media. The hosted Windows MSI gate rejects conflicting explicit/expected data paths and performs a signed install/uninstall against disposable fixtures. The read-only tools/TLO_MSI_Diagnostics_v762.ps1 reports actual configured paths and filesystem/rollback permissions. Both scripts use explicit data-home variables, separate from PowerShell’s built-in read-only HOME.

Safe operations
---------------
Ordinary Reverse and Manual Tweaks undo are separate. Preview using Main Dry Run or CLI --dry-run. The confirmed Reverse preview writes an audit record to TLOHome/logs/reverseFolders.log but never changes folders or tags. Manual Tweaks undo uses original tag values and catalog/setlist journals, not media-copy backups. The Windows deleteReplacedFolders.bat deferred old-folder cleanup template runs permanent rmdir /s /q after safe-target/volume-label verification; it has no undo. Immediate GUI Delete New/Keep Old requests the Recycle Bin.

Examples:
  python tlo-gi.py --TLOHome <home> --search-path <folder> --dry-run
  python tlo-reverse.py <folder> --TLOHome <home> --dry-run
  python tlo-reverse.py --TLOHome <home> --manual-updates --batch 2 --dry-run
  python tlo-reverse.py --TLOHome <home> --manual-updates --batch 2
  python -m ruff check .

Documentation and evidence
--------------------------
User Manual, FAQ and Requirements describe current operation. Historical changes and results are in CHANGES_v762.txt, SOURCE_BUNDLE_HISTORY.txt and docs/history; the older incident matrices above are retained as evidence, not current acceptance claims. CURRENT_STATUS.md is the current summary. SOURCE.txt points to the corresponding source release tag. SHA256SUMS_v762.txt covers every source member except itself. Local source results never substitute for successful hosted CI, signing or installation acceptance.

External master policy: no database repair, content change or replacement is part of this build. The inherited report-only repair utility is optional and not a prerequisite for this remediation. The build still verifies the three required external master files and validates schema/integrity and existing staging quality gates.
 
See REMEDIATION_PLAN_v762.md, FINAL_DOCUMENTATION_AUDIT_v762.md and REVIEW_749_DISPOSITION_v762.md for finding-by-finding disposition, including deferred data findings; REGRESSION_RESULTS_v762.txt and Regression_Test_Report.md for local results and native caveats.

Guarded event identification: non-compliant dated performances only. The detector uses bounded folder residue, the resolved place fields and selected setlist headers. It never writes artist/date/venue/location and does not run independent DB or online lookups. A named title with strong event signals is eligible; generic/weak clues and tours are not automatically applied. Event evidence and confidence are logged as EVIDENCE_EVENT; only accepted events receive EVENT and contribute to the existing show/tag/setlist name. An unresolved artist remains unidentified; a festival or benefit title is evidence, not an invented artist. Incomplete metadata and multiple distinct candidate names suppress event additions. Compliant paths and existing unknown-date/album compilation handling are retained. The narrowly recognized source/duration marker immediately before an independently resolved trailing location is preserved rather than lost during renaming.

Manual Tweaks full-path batch: select a UTF-8 .txt in Original containing one Original full folder path ::: New full folder path pair per line. Existing same-filesystem destination parents are required; no overwrite, cross-device copy/delete, chains, swaps or overlapping trees. TLO moves the folder, runs normal identification there, updates exact catalog identity, preserves shared setlists, and journals each success for reversal. Legacy leaf-name batches and single-folder mode remain available. See FAQ for examples and failure handling.
