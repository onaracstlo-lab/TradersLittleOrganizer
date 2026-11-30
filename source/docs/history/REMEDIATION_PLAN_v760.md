# Build 760 / Process v183 — MSI update signer continuity

1. Trace the Build 756 failure to the post-Authenticode signer continuity gate (same subject, exact thumbprint or matching Artifact Signing profile plus historical issuer anchor). The original certificates are unavailable; exact failed subcheck is not confirmed.
2. Extend schema 1 signed MSI asset metadata with the independently verified local receipt's 40-hex leaf signer thumbprint. Existing clients ignore the additive field. No signing key rotation or release promotion change.
3. Carry the authenticated per-asset thumbprint through both check/download routes, existing-file reuse and the MSI-owned worker handoff. Discard unsigned GitHub pin data, reject malformed signed pins, preserve legacy strict continuity when the field is absent.
4. Require valid Authenticode on installed EXE and target MSI, same nonempty subject, signed exact MSI hash and exact authorized leaf when supplied. For changed leaf, require matching durable Public Trust profile. With authenticated leaf authorization do not require a historical identical issuing CA. Different/missing/ambiguous profiles remain blocked for changed leaf. Keep exact certificate path for other providers and legacy stricter historical-CA rule. No weaker fallback for a bad pin.
5. Log stage, installed/candidate signer identity, EKUs, certificate validity, expected pin, continuity decision and legacy anchor results in unique failure log. Revalidate final hash and Authenticode under the existing MSI file lock.
6. Test negative and positive cases, update requirements/catalog/manual/FAQ, keep source database-free, verify manifests, version references, imports, lint and regressions. Native Windows signing/installation and a transition from an installed Build 760 to a newer v183+ signed release remain mandatory. Older installed updaters are not retroactively replaced; manual verified MSI bootstrap may still be needed.

## Additional reported MSI destination and uninstall failure

- Preserve the complete persisted MSI data-home path (and require agreement with a nonblank user-level TLOHome). Pass it explicitly for automatic updates, recheck before launch, and refuse missing/inaccessible/conflicting paths. The signed MSI also receives a separate expected-home property and refuses a resolved-destination mismatch before install changes. Verify registry/managed file locations after installation; no migration or deletion on disagreement.
- Default ROOTDRIVE to C: and retain the explicit C:\.tlo fresh default. Secure saved path properties and apply defaults in both UI and execute sequences. Previous intentional selections and explicit manual folder choices remain supported.
- Keep MSI rollback and permissions checks enabled. The reported 1926 / system error 5 accessing F:\Config.Msi is an existing native access/rollback failure; code cannot retroactively repair a cached old product or drive security. Capture read-only storage/registry information and verbose log before attempting repair. Never remove rollback files, change ACLs or suppress rollback automatically.

## Local execution status

- Full application: 3532 passed, 45 skipped, 1 pre-existing environment-restricted failure; final focused MSI run: 29 passed, 4 skipped. CP1252 simulated subset: 299 passed, 4 skipped. Companion: 232 passed, 20 skipped. See current regression reports.
- Native release acceptance pending. Do not promote without the existing native gates.
- For the affected installation: close TLO and protect both data homes, collect the included read-only diagnostic, retain the original MSI and any verbose installer log. Do not blindly migrate data or remove Config.Msi. If both persisted settings already point to F:, the new worker preserves that setting rather than assuming that C: is correct. Explicitly select C:\.tlo in the manually verified MSI only after resolving the existing installer state.
