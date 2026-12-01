# Build 762 / Process v185 — Manual Tweaks bulk processing

## Scope and execution

1. Trace the existing Manual Updates dialog, inventory identification and catalog replacement, storage identity, folder rename, tagging and signed metadata-only undo. Preserve single-folder and legacy Path ----> Folder Name workflows.
2. Parse UTF-8 text files containing one explicit Original full folder path ::: New full folder path pair per non-comment line. Permit matching double quotes, empty lines and whole-line #/REM comments. Use separate full-path and legacy files. Validate paths, portable leaf names, batch duplicates, chains, swaps and nested/overlapping endpoints before processing.
3. Under the existing inventory operation lock, validate actual original and destination parent, require same filesystem, reject links/reparse points, TLOHome and destination conflicts, and use an atomic no-replace rename. Do not copy/delete or create destination parents. Case-only changes use guarded temporary-name rename.
4. Resolve inventory identity from exact registered/legacy volume and canonical path; never match old entries merely by leaf in full-path mode. Run existing identification against the actual destination, honor the requested leaf, preserve event/compilation rules, optionally update tags. Replace matching old rows, preserve shared exports, remove obsolete exports and exact unresolved entries; generate a fresh setlist.
5. Journal pre-change catalog, file identity and optional original tag values before moving. Commit each successful entry individually; reverse it using Manual Tweaks undo. On error attempt folder, tags and catalog rollback without copying audio; continue independent rows only when rollback is complete. Stop remaining work and report journal and affected locations if rollback is incomplete. Main Dry Run blocks writes.
6. Update the GUI hint, FAQ, user manual, requirements and catalog, release notes, immutable version pair and reports. Retain prior Build 761 evidence in docs/history; leave MSI and event/compilation implementations unchanged. Verify source/database hygiene, manifests, local lint, imports, compile/readiness, and tests. Native platform CI and signed installation remain mandatory.

## Acceptance

New regressions exercise real normal inventory, same-parent and cross-parent moves, exact volume/path and shared exports, unidentified/unlisted folders, legacy parser and conflict preflight, no-overwrite race, case-only rename and reversal, failure injection and catalog rollback, incomplete rollback stop, storage identity, protected folders, cross-device refusal and Dry Run. See REGRESSION_RESULTS_v762.txt for measured evidence. Native Windows and macOS acceptance remains pending; local source tests do not attest native release. Test on disposable backed-up folders first.

## Usage example

    D:\Music\Old Show ::: D:\Music\New Show
    D:\Incoming\Other Show ::: D:\Sorted\Other Corrected Show

Save as UTF-8, select the file in Original, set Update Tags as desired and click Apply Changes. The destination parent must exist on the same filesystem. The original folder is moved, not copied; the new identity replaces its matching old inventory entries.
