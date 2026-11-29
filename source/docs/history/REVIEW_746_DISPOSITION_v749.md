# TLO v1.7 Build 749 / native build process v172 — independent Build 746 review disposition

The solution source is a complete flat application source package, not a signed native executable or installer. The companion process package stages exactly three required external SQLite files from the existing `C:\dev\ArtistDB-Master` (WSL `/mnt/c/dev/ArtistDB-Master`) directory: artists.sqlite, cities.sqlite, venues.sqlite. The old venue text list has no current runtime, installer, or distribution dependency. Historical reports and negative regression fixtures describe the retired format intentionally. Database CSV/SQLite data is not included in either delivered source ZIP.

| Finding | Disposition and regression coverage |
|---|---|
| 1 | Tag Copy records an immutable start and successful completion timestamp, adjacent to the operation, in storage operation evidence even without managed endpoints. Reverse never uses mutable log mtime; legacy/incomplete/ambiguous evidence or newer destination files cause conflict. Tests rewrite and archive the log between completion and replacement, and ensure a genuine completed copy remains reversible. |
| 2 | Normalize and omit all known placeholder hardware IDs, including legacy stored hardware and Windows filesystem serials. Compare only actual evidence. Parameterized self-conflict and missing-vs-real tests cover all compared fields. |
| 3 | Multi-folder Add Shows uses a temporary LogManager, closed before cleanup; original token, paths, Tag history and Add Shows metadata are preserved. |
| 4 | Resolve markerless roots by longest verified partition-relative ancestor, avoid nested registrations; create root marker upon later writable registration/refresh. |
| 5 | Parse operation/evidence line by line, skip unsupported foreign UNC or malformed paths, report count, keep unrelated local operations usable. |
| 6 | Use case-normalized paths only to determine containment, derive original-case relative components from source path; regression forces Windows comparison. |
| 7 | Validate registration structure and operation JSON before marker creation or journal migration, wrap corrupt legacy stores with actionable StorageIdentityError, preserve originals; GUI boundaries show exceptions. |
| 8 | Throttle unchanged identity snapshots to once per calendar day, normalize history paths, deduplicate previous positions and compact current/archived per-generation evidence while retaining all operations. |
| 9 | An explicitly supplied inventory name takes precedence over the OS volume label. |
| 10 | Already-reversed check precedes storage identity probing (no destructive action). |
| 11 | Validate all tokens before archive directory, log archive or deletion effects. |
| 12 | Register New errors describe registered or nested inventory roots; copy-mode wording remains specific. |
| D1 | Runtime refuses malformed display substitution; stage rejects malformed catalog names. The external repair tool collapses safe spacing/punctuation and drops broken room fragments rather than guessing. On the baseline 17 distinct malformed displays were corrected or removed (9 corrected, 8 removed). |
| D2 | External repair tool merged 375 equivalent/alias city rows in the supplied test baseline; normalized 19 region records; removed one dead guard; adds full US state aliases with ambiguity preserved. Stage rejects safe-to-identify equivalent-region duplicates and dead guards; reports 288 remaining same-region one-edit pairs, not automatic merges. |
| R1 | TLO-00-0001 now explicitly distinguishes name/size/structure duplicate movement from corrupt-keeper MD5 repair and original-byte retention. Current specification and catalog are synchronized. |

## External data repair

**No database replacement was made to the user's actual master directory** (it is not accessible in this workspace). Local tests used disposable copies of the reference databases supplied with the earlier Build 747 source. Do not copy the test databases into production. Before running Process v172, extract the solution source to a working folder, close TLO and any database-writing/build processes, and use PowerShell:

```powershell
py -3 tools/remediate_reference_masters.py --master-root 'C:\dev\ArtistDB-Master' --report review.json
```

Inspect the generated review report. To apply the validated repairs:

```powershell
py -3 tools/remediate_reference_masters.py --master-root 'C:\dev\ArtistDB-Master' --apply --report review-applied.json
```

The first command is report-only. The second copies the original city and venue masters to a timestamped backup under the master directory before replacing them, validates SQLite integrity and foreign keys, and checks the original input SHA-256 before replacement. artists.sqlite is untouched. Rerun the build normally; it verifies and stages only the three masters. Do not include the backup or report in the source ZIP.

### City spelling review decisions

- Seol → Seoul; Åarhus and Århus → Aarhus (aliases retained); Breme → Bremen (historical spelling documented).
- **Retained independent places:** Groeningen, Netherlands; Manheim, Geißen, Auchen, and Dressen, Germany. Similar spelling is not proof of a typo.
- **Unresolved** Belin and Muchen: the names have historical or alternate-locality evidence; without concert/event source provenance they cannot safely be merged with Berlin or München. Keep them for manual event-level review. Bangor, Newcastle, Newport, and Queensferry have multiple nation-specific UK records; the broad UK rows are retained as ambiguous rather than arbitrarily attributed.
- Same-region one-edit candidates are reported because real populated places can differ by one edit. They are not automatically rewritten.

Reference checks for spelling/locality decisions:
- Aarhus / Århus: University of Copenhagen, https://names.ku.dk/selectednames/aarhus2/
- Breme: Getty Thesaurus of Geographic Names, https://www.getty.edu/vow/TGNFullDisplay?english=Y&find=&nation=&place=&subjectid=7005286
- Groeningen: Dutch government official map, https://repository.officiele-overheidspublicaties.nl/externebijlagen/exb-2018-14148/1/bijlage/exb-2018-14148.pdf
- Manheim: resettlement locality, https://www.rwe.com/nachbarschaft/rwe-vor-ort/umsiedlung/rahmendaten-manheim/
- Geißen: https://de.wikipedia.org/wiki/Gei%C3%9Fen_%28Saara%29
- Auchen: https://mapcarta.com/de/18255110
- Dressen: https://de.wikipedia.org/wiki/Dressen_%28Weiler-Simmerberg%29
- Belin: Fehrbellin municipality, https://www.fehrbellin.de/gemeinde/stadt-fehrbellin.html
- Muchen: LEO-BW Baden-Württemberg regional historical record, https://www.leo-bw.de/en/detail/-/Detail/details/DOKUMENT/blb_regionalia/17361/Muchen%20-%20ein%20abgegangenes%20Dorf%20auf%20der%20Westbaar
- Seoul canonical spelling: UN geographic name standardization, https://unstats.un.org/unsd/ungegn/nna/documents/3_UNGEGN%20db.pdf

## Release acceptance

Native Windows, WSL/Linux/macOS packaging, signed MSI installation/upgrade/uninstallation and actual hardware/Web/GUI acceptance remain hosted CI gates. Local source verification does not attest a signed release. See the current regression results for tests performed.
