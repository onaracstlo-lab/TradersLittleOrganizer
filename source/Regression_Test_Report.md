# Build 778 / Process v188 — source verification

TLO v2.0 Build 778 — local source regression, NOT RELEASE-ATTESTED
CPython 3.13.5 Linux environment with the four supplied reference masters staged for testing. The master files are unchanged and excluded from raw source.
90 focused tests passed after replacing the former source-name veto expectations, restoring Proper Grammar behavior and covering the physical rename and CSV output. Subsequent targeted checks: 17 authoritative-rename tests passed (including collision tests), plus 1 mocked eTreeDB provider completion/master identity regression passed.
The initial broad run, before fixes to the old expectations, grammar, markers and bytecode environment, yielded 3843 passed, 14 failed, 14 skipped, 8 subtests passed. This is historical development evidence, not acceptance of the final build.
Process v188: 234 passed, 21 skipped, 2 subtests passed.
No native Windows/macOS hosted build, signing, MSI installation, live eTreeDB lookup, strict security audit or Ruff verification was performed here. Native gates are unchanged and required.

Revised broad application run: 3856 passed, 14 skipped, 3 failed, 8 subtests passed. All three failures were hard-coded Process v187 references in documentation tests. Corrected all three and reran the documentation selection: 7 passed. Latest dedicated Build 778 regression module: 19 passed, including mocked eTreeDB, collision, and portable artist idempotence. A single final full-suite run after those corrections was not performed.
