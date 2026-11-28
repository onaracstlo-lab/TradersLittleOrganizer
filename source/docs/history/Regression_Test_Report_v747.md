# Build 747 regression report

Final local application regression: 3285 passed, 41 skipped, 1 deselected, 2 warnings, 8 subtests passed in 117.89s (0:01:57).
- Full command: env -u XDG_DATA_HOME PYTHONDONTWRITEBYTECODE=1 python -m pytest -q -p no:cacheprovider -k 'not test_process_pool_crash_retains_completed_groups'
- The one deselected test was also retried separately. It failed because this environment prohibits Unix-domain socket creation for multiprocessing.Manager (PermissionError); the test and implementation are unchanged, and it remains required in native CI.
- Focused MSI handoff and progress tests: 44 passed, 2 Windows-only skips, 1 warning.
- Initial full run: 3281 passed, 4 failed (FAQ build-neutrality, source manifest presence and requirements catalog locator consistency), 41 skipped, 1 deselected. Corrected documentation and checksum preparation; all four passed in the final full run.
- Ruff local check, source hygiene, independent Process v170 release readiness: PASS; all 25 Build 681 review dispositions preserved.
- Unchanged companion process: 198 passed, 20 skipped, 1 warning in 2.28 seconds.
- All three shipped SQLite database masters byte-identical to Build 746.
- Local Python 3.12.14, pytest 9.2.0, Ruff 0.17.6; not the pinned native build environment.
- Raw evidence: docs/validation/full747.txt, full747-initial.txt, focused747.txt, pool747.txt, bp170-747.txt, preflight747.txt.
- Windows PowerShell parse and WinForms progress-window smoke tests are included but were skipped locally. Actual signed Windows MSI upgrade, progress/restart visibility, Windows restart-required path, high-DPI display and all native CI gates remain unverified. The first upgrade from an older build still runs its older updater.
