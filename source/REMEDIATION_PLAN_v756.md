# Build 756 — local Python compilation file-lock remediation

- Build 755 failed during local compileall with WinError 32 renaming a temporary .pyc in .pycache-validation.
- Replace all existing source-compilation gates with one standalone, process-owned, recursive in-memory compiler. Check file read and syntax/code-generation errors, fail closed, and preserve source hygiene and all remaining release gates.
- Exercise paths with spaces, blocked cache location, invalid nested source, invalid encoding and missing/empty roots; validate current source and prepared snapshot.
- Keep Build 755 artwork and all application/MSI/update behavior unchanged. Issue new versioned packages and retain the historical regression evidence as historical.
