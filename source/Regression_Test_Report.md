# Build 780 / Process v190 — source validation

See REGRESSION_RESULTS_v780.txt. Run 48696147860 failed Linux tests and macOS smoke tests. Local reproduction found malformed requirement TLO-REM-779-01 (module-only test mapping, noncanonical atomization flag) and stale Build 778 third-party notices. Corrected the catalog to map an actual pytest function, use lowercase canonical fields, and synchronized release notices. Application runtime, rename/aggregation behavior and reference masters are unchanged. Native acceptance remains pending.
