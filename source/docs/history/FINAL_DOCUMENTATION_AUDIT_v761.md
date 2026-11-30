# Build 761 / Process v184 documentation and stale-reference audit

- Current version literals, ZIP/document filenames, source tag pointer, README and command examples, status, changelog, release notes, remediation evidence and verification reports updated; prior Build 760 reports retained in history.
- Requirements DOCX and RTF manual metadata updated, including version/revision and core comments. Catalog requirements remain normative, with supplemental UI probe traceability noted. Both requirements DOCX files rendered: equal page counts/layout to Build 760 / Process v183 (116 and 31 pages); changed version text and unchanged body layout verified.
- Build 760 MSI signer authorization, full TLOHome drive/path guards, rollback diagnostics, prior UTF-8 portability, event opt-in and compilation safeguards preserved. Worker and installer files byte-identical to Build 760.
- All 25 reserved review dispositions remain intact; separate MSI761_PROGRESS_SMOKE supplemental record maps an existing regression file and actual node. Historical test names and intentional prior-build references kept accurate.
- Source preflight and database exclusion, pinned Ruff, AST unused-import audit, local tlo_* import-target audit and in-memory source compilation pass. Archive membership and SHA-256 manifests verified at packaging.
- Native Windows smoke, full native CI, Authenticode, MSI installation and release promotion remain unverified locally; no user filesystem/rollback changes. See current regression evidence.
