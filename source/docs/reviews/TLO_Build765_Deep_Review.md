# TLO Inventory v2.0 Build 765 — Deep Review

**Bundle:** `music_inventory_flat_bundle_v765.zip` (822 files, ~115k lines of Python, Process v185 companion)
**Review date:** 2026-11-30
**Scope:** completeness, test and release-gate integrity, correctness of the new Build 763–765 relationship/master/reversal features, data-safety paths, update security, documentation consistency.

---

## 1. Executive summary

The Build 765 relationship work is careful in most respects. Classification is complete-link, idempotent and order-independent on the fixtures I tried. Master moves are journaled and registered, and refuse to overwrite. The update chain, lock files and ZIP validation remain solid. `SHA256SUMS_v765.txt` verifies (821/821). Ruff is clean with the project config.

**The bundle is not release-ready as shipped:**

1. **The bundle fails its own test suite.** A full run (not the 37 focused tests in `REGRESSION_RESULTS_v765.txt`) gives **19 genuine failures that don't depend on the databases**, plus 1 more in the GUI suite. They are stale tests, missing test markers, documentation contracts and an exceeded broad-exception budget. About **108 more failures and 16 errors** come from the absent external SQLite masters: those tests hard-fail instead of skipping. One GUI test **hangs the whole suite indefinitely** on a real modal dialog.
2. **Four defects in the new master/reversal feature (two reproduced here, two found by code inspection)** undermine the promise that "new physical dated master operations… support Reverse as a unit":
   - Masters are aggregated **before** the corruption and deep-audio gates.
   - Reverse permanently refuses masters under any **symlinked ancestor or mapped/SUBST drive**, even though aggregation was allowed there.
   - A spent master history **hides ordinary Reverse operations** for the same paths.
   - The no-overwrite rename has **no fallback** on filesystems without `RENAME_NOREPLACE` (including WSL `/mnt/<drive>`).
3. **Copy identity by byte size is fragile against TLO's own tag writes.** A former exact `(copy1)` becomes `(alt1)` and is renamed once tag edits change FLAC sizes. The code itself acknowledges this effect in `walk_trees_lib.py`.

No finding causes silent mass data loss under normal operation. The highest data-integrity risk is the existing **hard exit during Tag or inventory scanning (M6)**. It can interrupt in-place mutagen rewrites.

### Findings at a glance

| ID | Severity | Area | Title | Status |
|---|---|---|---|---|
| H1 | **High** | Release gate | Full suite fails 19 non-DB tests (+1 GUI), ~108 DB tests hard-fail, one GUI test hangs; verification docs overstate | Reproduced |
| M1 | Medium | v765 masters | Physical master aggregation runs before corruption / unverifiable-audio gates | Code inspection |
| M2 | Medium | v765 Reverse | Reverse refuses masters under symlinked ancestors / mapped drives; aggregation allows them | Reproduced (Linux) |
| M3 | Medium | v765 Reverse | Master histories (even already-restored ones) shadow ordinary Reverse operations | Reproduced |
| M4 | Medium | Portability | `_rename_noreplace` has no fallback (NFS, WSL drvfs/9p, eCryptfs, FUSE NTFS; macOS SMB/exFAT) | Code + kernel semantics; verify natively |
| M5 | Medium | Classification | Retagged exact copies reclassify `(copy1)`→`(alt1)` and are renamed | Reproduced |
| M6 | Medium | Data integrity | Quit during Tag/scanning hard-exits immediately; in-place tag rewrites can be cut mid-write | Code inspection |
| M7 | Medium | Multi-root | Preflight replays online lookups; any network nondeterminism fails a root and doubles API quota use | Code inspection |
| L1 | Low | Classification | Timing/part hints read from venue text ("The Evening Muse (early)/(late)" not split) | Reproduced |
| L2 | Low | Consistency | Different master-move eligibility in Full Inventory vs standalone Tag | Code inspection |
| L3 | Low | Cross-feature | deleteDupes / corruption Trash / Manual Tweaks can orphan a master child → Reverse permanently conflicts | Code inspection |
| L4 | Low | Robustness | Fixed `.tmp` names and non-atomic 3-file catalog publication | Code inspection |
| L5 | Low | Requirements | Contradictory requirement TLO-K-0027 vs REQ-REL-765-004; traceability 2% mapped | Verified |
| L6 | Low | Docs/metadata | Stale `THIRD_PARTY_NOTICES` (Build 762), FAQ version literal, README missing contract lines, disposition C1 wording | Verified |
| L7 | Low | Tests | Tk-gated detection skips Build 763/764 relationship tests on headless runners; new modules unmarked | Verified |
| I1–I4 | Info | Various | Performance, Search grouping of "uncertain" rows, sticky `(collisionN)`, `_show_identity_collisions` dead in production | Inspection |

---

## 2. Method and environment

| Item | Detail |
|---|---|
| Integrity | Extracted to an isolated directory; `sha256sum -c SHA256SUMS_v765.txt` → all 821 entries OK, no unlisted files |
| Python | 3.13.18 (main run, no Tk) and 3.12.3 + Tk 8.6 under Xvfb (GUI modules) |
| Deps | mutagen 1.48.1, pytest 9.1.1, python-docx 1.2.0 (as pinned); ffmpeg; `flac` added for the real-FLAC tests |
| Static | `ruff check .` (project config F, E9): pass. Extended `B/PLE/PLW/BLE` rules triaged. `bandit -ll`: no true positives (all SQL sites parameterized, no app-path `shell=True`). Bundle's own AST import audit and `check_release_hygiene.py --build-number 765`: pass |
| Experiments | Scripted reproductions against the real modules, in a scratch copy, for M2, M3, M5 and L1 (Appendix A) |
| Not covered | Native Windows/macOS, MSI install/upgrade, signing, live update endpoints, real reference DBs (absent by design) |

---

## 3. Test-suite results (H1)

### 3.1 Full suite, Python 3.13, no Tk

`python -I -m pytest -q -p no:cacheprovider` → **3198 collected: 2984 passed, 128 failed, 16 errors, 122 skipped.** I re-ran the failures in a clean copy with `PYTHONDONTWRITEBYTECODE=1`. One failure (`test_build532`, bytecode artifacts) was my own artifact, which leaves **127 failed + 16 errors.**

**A. Failures that do not depend on the databases (19).** These would fail in native CI too.

| Test | Cause | Kind |
|---|---|---|
| `test_build364_contracts` ×2 | Requirements and manual no longer contain the copy-vs-alt sentence. The rule changed to a FLAC-only manifest in Builds 763/765 | Stale contract |
| `test_build688…::test_preview_sibling_collection_is_read_only_and_named` | Legacy undated-sibling consolidation now previews only with Rename Compliantly. The test config has it off | Stale test (behavior consistent with `tlo_search_path_runner.py:38`) |
| `test_build717_report_contract` | Expects historical hosted run `45067649844` in `BUILD_VERIFICATION_v765.txt` | Stale contract or dropped evidence |
| `test_build397_review_contracts` | `test_build763_relationships.py`, `…764…`, `…765…` have **no `pytestmark` category** | Missing markers |
| `test_build666`, `test_build759` | 7 new catalog rows (`REQ-HEADER-764-*`, `REQ-BRAND-764-001`, `REQ-REL-765-*`) use file-only `Test_ID` without `::function` | Catalog defect |
| `test_build548`, `test_build602` | `TLO-FAQ.txt:363` contains "Build 765" (FAQ must be version-neutral) | Doc regression |
| `test_build676` | `THIRD_PARTY_NOTICES.txt` header still says **Build 762** | Doc regression |
| `test_build519`, `433`, `624`, `650`, `653`, `663`, `665`, `678` | `SOURCE_BUNDLE_README_v765.txt` was rewritten and dropped required lines (`TLO Source Bundle v765…`, `Native GitHub Build Process: v185`, app list, "No GitHub Build Process artifact…") | Doc regression |
| `test_build529` | Broad `except Exception` count in destructive modules is **32 > budget 31** (`tlo_github_updates.py` has 12) | Code-quality budget exceeded |

**B. External-master-dependent (108 failures + 16 errors).** These come from `test_build640/642/646/647/649/677/724–729/737–739/742/749`. All are missing `TLO_DBs/{artists,cities,venues}.sqlite`. That is expected for a "database-free" bundle, but these tests **fail or error instead of skipping**. A reviewer can't tell a real regression from a missing master. `tools/verify_release_gates.py` also exits `BLOCKED` without the masters, which is correct for a release gate.

### 3.2 GUI modules, Python 3.12 + Tk under Xvfb

I ran the 52 Tk-dependent modules one by one with a 240 s timeout: **953 passed, 1 failed, 9 DB failures, 1 hang.**

- `test_build501…::test_build501_destination_reservation_retries…` expects `Show (alt1)`. Since Build 763 the code correctly allocates `Show (collision1)`. Stale test.
- `test_build732…::test_aux_radio_buttons_are_mutually_exclusive_and_search_preloads` **blocks forever** in a real `messagebox.showerror` (`searchAuxDBs.py:220`) when the DBs are missing. The faulthandler dump confirms it. A single full-suite run hangs at ~63% (I hit this).
- Real-FLAC tests (`test_build585`, `557`, `688` audio cases) pass once `flac` is installed.

### 3.3 Why this is High

`REGRESSION_RESULTS_v765.txt` reports 37 focused tests and says the "Requirements/catalog/manual/FAQ/README contract tests passed". `FINAL_DOCUMENTATION_AUDIT_v765.md` says the catalog was checked. The full suite contradicts both. `check_release_hygiene.py` passes, so the hygiene tool is weaker than the pytest contracts it sits next to.

**Recommendations**
1. Fix the stale tests to the new semantics: 364, 501, 688 (set `rename_compliantly=True`), 717. Restore the README lines or update the contracts on purpose. De-version the FAQ, bump the notices header, use function-level `Test_ID`s, and add `pytestmark` to 763/764/765.
2. Bring the broad-except count back to ≤31, or raise the budget with a written justification. The new handlers are in `tlo_github_updates.py`.
3. Add a `requires_reference_db` marker that **skips** when the masters are absent. CI stages them, so CI still runs these tests.
4. Add `pytest-timeout` (for example 120 s) to the pinned lock. Patch `messagebox` in GUI tests that can reach an error path.
5. Make `REGRESSION_RESULTS` record the full-suite totals (passed/failed/skipped per category), not only focused cases.

---

## 4. Detailed findings

### M1 — Physical master aggregation runs before the per-group safety gates

**Where:** `tlo_phase23_v2.py:9226-9232` aggregates, then the per-group loop runs `handle_group_corruption` (`:9273`), the Unicode skip (`:9289`) and the unverifiable-audio skip (`:9290`). Standalone Tag has the same order: `tlo_tag_lib.py:5957-5962` aggregates before the per-group corruption check (`:5581`).

**What happens:** `apply_relationship_aggregations` moves and renames every member of a verified part family into a new master, then rewrites the group paths. Only after that does each group go through the corruption gate. With Tag During Inventory (or Deep Audio Check) on and a corrupt part:
- When the folder-corruption policy triggers (`trash_folder_all_corrupt` or `trash_folder_threshold`), `apply_corruption_assessment` → `move_to_trash(record.main_dir_path)` (`tlo_corruption.py:1141`) trashes the child **out of the master**.
- The master now has a missing entry. `master_state` returns `conflict: "Master contains missing or additional entries"` (`tlo_relationship_reverse.py:104-105`), so **the master can never be reversed through TLO**.
- For "Deep Audio Check: unverifiable…; tagging and renaming skipped", the folder was already moved and renamed.

This contradicts the module's own principle ("Resolve all identities before any rename…") and the release note that masters reverse as a unit.

**Recommendation:** Make aggregation the last mutation step for a family. Either run the corruption/deep-audio assessment for every member first and aggregate only families whose members all pass, or run the per-group loop first and aggregate afterwards. Cover it with a test using one corrupt part plus Rename Compliantly plus Tag During Inventory.

### M2 — Reverse refuses masters under symlinked ancestors or mapped drives, but aggregation allows them

**Where:**
- Aggregation guard, `tlo_relationship_aggregation.py:40`: `if os.path.islink(parent) …` (parent only).
- Reverse guard, `tlo_relationship_reverse.py:84`: `if physical_key(parent) != os.path.normcase(os.path.abspath(parent)): return "conflict", "Master parent is linked or has changed"`.

`physical_key` is `realpath`. Any symlinked or junctioned **ancestor** makes the two differ, for example `~/Music → /mnt/nas/Music`, `/library → /mnt/disk1`, or macOS `/tmp`. On Windows, `realpath` on a mapped network drive or a SUBST drive returns the UNC or underlying path, so these likely differ there too (needs native confirmation).

**Reproduced (Appendix A.1):**
```
[plain path]          aggregation plans: 1 … reverse: reversed=1 conflicts=0
[symlinked ancestor]  aggregation plans: 1 … master created … reverse: reversed=0 conflicts=1
     CONFLICT: relationship master …/library/music/Artist 2002-05-06 Great Hall City ST | Master parent is linked or has changed
```
The master is created and its history is committed, but Reverse is **permanently** refused.

**Recommendation:** Record `parent_real = realpath(parent)` (and `st_dev`/`st_ino` of the parent) in the committed history, and compare those at Reverse time instead of comparing `realpath` with `abspath`. Alternatively, make aggregation refuse the same condition so the two stay consistent (fail-closed both ways).

### M3 — Master histories shadow ordinary Reverse operations

**Where:** `tlo_reverse_folders.py:196-217`. Any history whose final path or originals is `_related` to the requested path (equal, ancestor or descendant) makes `prepare_reverse_plan` **return early** with only master operations. Histories in state `restored` still match and are never retired.

**Consequences:**
- After a master is reversed, Reverse on any restored child or its parent always yields `ALREADY_REVERSED: relationship master …`. The earlier `RENAME_COMPLIANTLY` of that child is unreachable from the GUI. The GUI passes no `--log` (`tlo-main.py:1795`); only the CLI `--log` reaches it.
- Reverse on a broad root reverses **every** master under it and silently ignores ordinary logged operations under the same root.

**Reproduced (Appendix A.2):**
```
before master: selected ops = [('rename', 'Artist 2002-05-06 Great Hall City ST (Set 1)')]
master reversed: 1
after master  : selected ops = [('relationship-master', 'Artist 2002-05-06 Great Hall City ST')]
after master  : dry-run messages: ['ALREADY_REVERSED: relationship master …']
```

**Recommendation:**
- Treat master histories as candidate operations scored alongside ordinary logs, not as an early return.
- Exclude `restored` histories unless the user selects them explicitly.
- Show the per-operation selection (or a log picker) in the GUI.
- Move or mark a history as consumed after a successful restore.

### M4 — `_rename_noreplace` has no fallback on filesystems without no-replace rename

**Where:** `tlo_folder_rename.py:53-77`. Linux calls `renameat2(..., RENAME_NOREPLACE)` and macOS calls `renamex_np(..., RENAME_EXCL)`. Any error is raised. This is used by:
- relationship master creation (`_execute_plan`)
- master Reverse and its recovery (`restore_master`, `_rollback_container`)
- Manual Tweaks full-path bulk moves (`apply_path_manual_update` → `rename_folder_exact_case(no_replace=True)`)

**Impact:** `RENAME_NOREPLACE` support is filesystem-specific. When the kernel moved to the flags-aware rename interface, local filesystems gained it "for free", but the distributed ones were converted to allow **only zero flags** and return `EINVAL` otherwise. That group includes 9p, NFS, Ceph, AFS, OCFS2, Lustre and eCryptfs ([kernel patch series](https://lore.kernel.org/lkml/57BC79EC.1020308@gmail.com/T/)). 9p backs the WSL2 `/mnt/<drive>` drvfs path, which TLO explicitly supports, and eCryptfs is used for encrypted home directories. FUSE filesystems without `rename2` support, such as ntfs-3g, fail too. Linux CIFS/SMB mounts do support the flag. On macOS, `RENAME_EXCL` is generally unsupported on SMB, exFAT and MS-DOS volumes, which needs native confirmation. On these common collection stores every master creation, master Reverse and full-path Manual Tweaks move fails. It fails closed, but the feature is unusable there and the error is a bare `OSError`. The Windows branch is fine (`MoveFileEx` without replace).

**Recommendation:** On `EINVAL`, `ENOTSUP` or `ENOSYS`, fall back for **directories** to a reservation-based protocol:
1. `os.mkdir(destination)`. This is exclusive and fails if the path exists.
2. `os.rename(source, destination)`. POSIX lets a directory rename replace only an **empty** directory you just created. If anything appears inside it meanwhile, the rename fails with `ENOTEMPTY`/`EEXIST`, so nothing is overwritten.
3. On failure, `rmdir` the reservation.

Report the filesystem type in the error, and add tests that monkeypatch the libc call to return `EINVAL`.

### M5 — Size-based copy identity flips exact copies to alternates after TLO tag writes

**Where:** `tlo_relationships.py:81-113`, the manifest of `(basename, size, multiplicity)`. `_alternate` (`:291-319`) then treats "same names, different sizes" as an alternate. `safe_rename_target(..., relationship_reclassification=True)` accepts `(copy1)` → `(alt1)`. The project already knows tagging changes sizes; `walk_trees_lib.py:544-545` says: *"Do not reclassify after tagging/conversion changed FLAC sizes."*

**Scenario:** The user tags the primary in place. Mutagen grows the metadata block past its padding, so the size changes. The untagged `… (copy1)` folder now has a different manifest. The next Full Inventory with Rename Compliantly classifies it `alternate` and renames it `… (alt1)`. A byte-identical-audio duplicate is now labelled a distinct recording. It is no longer routed as a copy (Add Shows dups, Search grouping), and the rename creates churn.

**Reproduced (Appendix A.3):**
```
'Artist 2002-05-06 Great Hall City, ST'          -> kind='primary'   suffix=''
'Artist 2002-05-06 Great Hall City, ST (copy1)'  -> kind='alternate' suffix='(alt1)'
blocked: set()
safe_rename_target('… (copy1)', '… (alt1)', relationship_reclassification=True) -> accepted
```

**Recommendation:** Extend the manifest per file with **STREAMINFO MD5 + total samples**. Duplicate repair already uses declared FLAC audio MD5. Treat "same basename + same audio MD5 + same sample count" as a copy regardless of byte size (a tag-only difference). Keep byte size as a fast path, and keep MD5-absent files fail-closed (uncertain, not alternate). At minimum, never relabel an existing `(copyN)` as `(altN)` when the names match and only the sizes differ.

### M6 — Quit during Tag or inventory scanning hard-exits without waiting

**Where:** `tlo-main.py:2991-3056` (`_on_quit`) → `_force_exit_after_child_cleanup` (`:2974-2977`): `terminate_all_children()` then `os._exit(130)`.

- During Tag: the dialog says "Tag is stopping…". `request_cancel()` is called, then the process exits **immediately**.
- During the scanning phase (`not inventory_scanning_complete`): the dialog says "It will take a moment to clean up before exiting", then the process hard-exits immediately.

The scanning phase is where renames, Tag Copy/Delete, relationship moves and in-place tag writes happen. Relationship moves are journaled and recoverable. **In-place mutagen saves are not**: when Vorbis comments outgrow the padding, mutagen shifts the audio payload in place (`resize_bytes`). The corruption gate's reversible tag-write probe does the same on every file. A kill mid-shift can leave a damaged FLAC. Pool workers receive SIGTERM from `terminate_all_children`.

This is pre-existing. The `terminate_all_children` + `os._exit` pattern fixed the orphaned-process and drive-eject problem in an earlier build, but it doesn't wait for a safe point.

**Recommendation:** On Quit during a mutating phase, set cancel and wait for the worker to reach a group boundary (with a progress dialog and a second "Force quit" button). Separately, make tag writes crash-safe when growth exceeds the padding: check `PaddingInfo` and, if insufficient, write to a sibling temp copy, `fsync`, then `os.replace`.

### M7 — Multi-root preflight replays online lookups and requires identical results

**Where:** `tlo_main_lib.py:60-103` runs `preview_operation` (full metadata extraction for every root, including etree/setlist.fm lookups when enabled). `relationship_fingerprint` (`tlo_relationships.py:571-578`) includes `venue`, `location`, `show_name`, `qualifier` and more. `apply_relationship_plan` (`:611-629`) raises `"Relationship preflight evidence changed; rerun inventory"` on any difference, after the worker re-extracts with fresh online calls.

**Impact:** A timeout, rate-limit or provider change between the two passes fails the whole root. Every online lookup is also performed **twice**, which consumes setlist.fm daily quota twice. There is no cross-pass result cache.

**Recommendation:** Persist the preflight's online lookup results (keyed by provider/artist/date) and reuse them in the workers. Alternatively, fingerprint only local evidence (FLAC manifest, local setlist titles, folder-derived fields) and carry the preflight's online-derived values forward.

### L1 — Timing and part hints are read from venue text

**Where:** `tlo_relationships.py:156-173`. `view` includes everything after the date, venue and location included. `_TIME_HINT.search` returns the **first** match.

**Reproduced (Appendix A.4):**
```
CONTROL      : [('part','(p01)'), ('part','(p02)')]        early / late
EVENING MUSE : [('primary',''), ('uncertain','')]          ('evening',0) ('evening',0)
SIDE A CLUB  : ('', 1)        LATE SHOW : ('late', 0)
```
Early and late shows at "The Evening Muse" (a common trading venue) aren't recognized as parts. Venues such as "Late Show with David Letterman" or "Side A Club" inject spurious hints. I found no destructive path, because the other guards block wrong parts, but the classification is wrong.

**Recommendation:** Derive hints only from parenthetical groups, `qualifier` and `parentheticals`, or strip the resolved `venue` and `location` substrings from `view` before matching. Prefer the last match.

### L2 — Inconsistent master-move eligibility between Full Inventory and Tag

Full Inventory excludes only collisions and unidentified shows (`tlo_phase23_v2.py:9232`). Standalone Tag excludes **any** record with extraction issues (`tlo_tag_lib.py:5960`). The same sibling family can be aggregated by one entry point and refused by the other. Pick one rule. The stricter Tag rule is safer.

### L3 — Other tools can orphan master children, making Reverse permanently impossible

`tlo-deleteDupes` moves `(copyN)` folders out to `<partition>/duplicates`. Corruption Trash (M1) and Manual Tweaks moves can do the same. Any of these leaves the master with a missing entry, and `master_state` then reports a conflict forever. Either let `master_state` accept "members removed by a logged TLO operation" (cross-check `deletedDirs.txt` and the Manual Tweaks journals), or document that cleanup tools end master reversibility and warn when they touch a master child.

### L4 — Temp-file and publication robustness

`tlo_postprocess.py:1324` and `:1356` use fixed `setlist-index.json.tmp` / `recording-relationships.json.tmp` names. `open(…, "w")` follows a pre-placed symlink, unlike the `mkstemp`/`O_EXCL` pattern used elsewhere. `bootlist.csv` and the two sidecars are replaced in three independent steps, so a crash between them leaves stale sidecars (Search tolerates this). Use `mkstemp` in the same directory. Consider writing the sidecars first and bootlist last, or a generation stamp shared by all three.

### L5 — Requirements contradictions and traceability

- **TLO-K-0027** (requirements docx and catalog) still says *"Completed master-folder consolidation is not currently supported by ordinary TLO Reverse"*. That directly contradicts **REQ-REL-765-004**. The document is growing by appending again rather than editing the normative text.
- Catalog coverage is 25 of 1218 rows mapped; 1193 are `not mapped`. The Build 763 relationship requirements (TLO-02-0088, TLO-03-0024, TLO-K-0027) have no test mapping even though `test_build763_relationships.py` exists.

### L6 — Stale metadata and documents

- `THIRD_PARTY_NOTICES.txt` header says Build 762.
- `TLO-FAQ.txt:363` names Build 765.
- `SOURCE_BUNDLE_README_v765.txt` lost the contract lines listed in §3.1.
- `REVIEW_749_DISPOSITION_v765.md` C1 says "All current instructions reference Process v185 and Build 762".
- The manual still carries some changelog sentences verbatim, such as the Build 743 "Bound generic ancestor artist evidence…" paragraph and the Build 758 event-safeguard text.

### L7 — New relationship tests are skipped on headless runners and unmarked

`conftest._needs_tk_at_collection` treats `test_build763_relationships.py` and `test_build764…` as Tk modules because they load `tlo-search.py` via a spec. On a Tk-less runner the 13 Build 763 relationship tests and the 10 Build 764 tests are **silently skipped**. In my 3.13 run they didn't execute at all. With no category markers, any `-m behavior` selection would also drop them, along with the Build 765 module. Split the Search join test into its own Tk-gated module so the pure classification tests always run, and add markers.

### Informational

- **I1 — performance.** Each rename-enabled run does extra full-tree walks: interrupted-consolidation assert and recover, `initial_dir_walk`, plus a full preview in multi-root mode. `relationship_fingerprint` realpaths every music file and rescans every manifest twice. This is fine for small libraries but noticeable on NAS-scale collections.
- **I2 — Search grouping.** `group_search_rows` groups every row sharing `(family, base)`, including `uncertain` ones. That visually implies a relationship the classifier explicitly did not establish.
- **I3 — `(collisionN)` is sticky.** It isn't a classification marker and isn't structural in `rename_safety`, so it is preserved forever and stacks with later `(altN)`.
- **I4 — dead code.** `_show_identity_collisions` (`tlo_phase23_v2.py:9128`) is no longer called in production; `relationship_conflicts` supersedes it. Only a test references it.

---

## 5. Areas reviewed and found sound

- **Update security.**
  - RSA-PKCS#1 v1.5 verification compares the full expected encoding, with a 3072-bit minimum and a pinned key; it fails closed when no key is set.
  - Signed metadata is bound to the release tag and build; asset name, kind, platform, size and SHA-256 come from the signed record.
  - HTTPS host allowlist applies to redirects too, with download and metadata size caps.
  - ZIP validation rejects traversal, absolute paths, ADS, device names, trailing-dot names, symlinks, duplicates (case-folded) and ratio bombs.
- **Locks.** `O_NOFOLLOW`, single-link, regular-file and owner checks; the advisory lock stays held; there is a probe-race retry.
- **Relationship classification.** Complete-link clustering, nested-recording exclusion, idempotent re-classification and order independence (Appendix A.5). Overlapping roots are refused. Preflight drift fails closed.
- **Master transaction.** No-overwrite, journal plus TLOHome registry, committed history written before the journal is removed, and rollback on any failure. Reverse refuses extra entries, replaced members (inode identity) and occupied originals. Recovery completes an interrupted reversal.
- **Destructive utilities.** deleteDupes relocates rather than deletes and re-verifies the tree right before moving. Copy-reverse requires a SHA-256 completion manifest. Add Shows cross-device moves verify SHA-256 before removing the source.
- **PowerShell/MSI.** The trademark is emitted with `[char]0x2122`, so BOM-less scripts are safe on PowerShell 5.1. The WiX `PACKAGE_NAME` ™ is representable in cp1252.
- **Static analysis.** Ruff clean; bandit findings are false positives; 492 files compile.

---

## 6. Prioritized recommendations

**Before native CI or signing**
1. Make the full suite green on a database-free checkout (H1, items 1–4) and report full totals.
2. Fix M1: aggregate only after every member passes the corruption and deep-audio gates.
3. Fix M2: store the parent realpath and identity in history and compare those; make aggregation and Reverse agree.
4. Fix M3: score master histories with ordinary operations and retire restored histories.
5. Remove the stale TLO-K-0027 sentence and fix the catalog `Test_ID`s (L5).

**Next build**
6. M4 fallback (mkdir reservation + rename-over-own-empty-dir), with tests for `EINVAL`.
7. M5 audio-MD5 copy identity, and never relabel `(copyN)`→`(altN)` on a size-only difference.
8. M6 graceful quit plus crash-safe tag growth.
9. M7 reuse of preflight online results.
10. L1 hint extraction from qualifiers only. L2 unified eligibility. L3 cross-tool master awareness.

**Native verification still required** (documented as pending by the project): Windows mapped/SUBST drive behavior for M2, WSL `/mnt/<drive>`, NFS and SMB behavior for M4, MSI upgrade and signing, and live update endpoints.

---

## Appendix A — Reproductions

All scripts import the bundle's modules from a scratch copy and run with `python -I`.

### A.1 Symlinked ancestor (M2)
```python
(t/"library").symlink_to(t/"disk1", target_is_directory=True)   # /library -> /mnt/disk1
music = t/"library"/"music"
a = record(music, BASE+" (Set 1)", T1); b = record(music, BASE+" (Set 2)", T2)
classify_recordings([a, b], title_reader=titles)
plan, _ = plan_relationship_aggregations([a, b], [{}, {}], search_root=str(music))[0]
_execute_plan(plan, str(home/"complete.log"), tlo_home=str(home))        # succeeds
reverse_folder_operations(prepare_reverse_plan(plan.final_path, tlo_home=str(home)))
# -> conflicts=1  "Master parent is linked or has changed"
```

### A.2 History shadowing (M3)
```python
(home/"logs"/"tags_P1.txt").write_text(f"RENAME_COMPLIANTLY: {old} -> {a.main_dir_path}\n")
prepare_reverse_plan(a.main_dir_path, tlo_home=home)      # -> [('rename', …)]
# create + reverse a master containing a, then:
prepare_reverse_plan(a.main_dir_path, tlo_home=home)      # -> [('relationship-master', …)] ALREADY_REVERSED
```

### A.3 Retagged copy (M5)
```python
AUDIO    = [("01 Alpha.flac", b"A"*100), ("02 Beta.flac", b"B"*100), ("03 Gamma.flac", b"C"*100)]
RETAGGED = [("01 Alpha.flac", b"A"*100 + b"TAG"*10)] + AUDIO[1:]
a = record(root, leaf, RETAGGED); b = record(root, leaf+" (copy1)", AUDIO)
classify_recordings([a, b], title_reader=titles)   # b -> alternate "(alt1)"; not blocked
```

### A.4 Venue-derived timing (L1)
```python
a = record(root, "Artist 2005-03-01 The Evening Muse, Charlotte, NC (early)", EARLY, venue="The Evening Muse", notes="(early)")
b = record(root, "Artist 2005-03-01 The Evening Muse, Charlotte, NC (late)",  LATE,  venue="The Evening Muse", notes="(late)")
classify_recordings([a, b], title_reader=titles)   # primary + uncertain (control venue gives p01/p02)
```

### A.5 Idempotency and order (positive check)
Classifying the Build 765 mixed fixture twice, and in reverse order, gives identical results: `(p01)`, `(p01) (alt1)`, `(p02)`, `(p02) (copy1)`.

## Appendix B — Commands

```bash
sha256sum -c SHA256SUMS_v765.txt
python3 -I -m pytest -q -p no:cacheprovider                                   # 3.13, full suite
PYTHONDONTWRITEBYTECODE=1 python3 -I -m pytest -q --tb=line <failed nodes>    # clean re-run
xvfb-run -a python3.12 -I -m pytest -q <each Tk module>                       # 240 s timeout each
ruff check .  &&  bandit -q -r . -x ./tests,./docs -ll
python3 -I tools/check_release_hygiene.py --source-root . --build-number 765   # PASS
python3 -I tools/verify_release_gates.py                                       # BLOCKED (no DB masters)
```
