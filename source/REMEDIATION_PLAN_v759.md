# Build 759 / Process v182 — Windows source test encoding

1. Reproduce Build 758 run 46431471291 failure: requirement traceability reads UTF-8 event-test source using Windows CP1252, undefined byte 0x9D at offset 2727.
2. Make repository-owned test source/fixture reads and writes explicit UTF-8 (including the failing catalog check); leave all runtime user-file encodings alone.
3. Add deterministic simulated-CP1252 regression and test-tree encoding audits in both bundles.
4. Update release documentation, build identity, test references and manifests; repeat full application, process and raw/staged readiness checks. Native Windows, macOS and Linux acceptance remains mandatory.

No application logic, event policy, database, signing or installer changes. Historical Build 758 evidence remains in docs/history.

## Execution result

Full application: 1 failed, 3512 passed, 43 skipped, 1 warning, 8 subtests passed in 162.07s (0:02:42); CP1252 simulation: 275 passed in 26.99s; companion: 231 passed, 20 skipped, 2 subtests passed in 3.58s. The only application failure is the reproduced sandbox-specific Unix socket failure. Native acceptance remains mandatory.
