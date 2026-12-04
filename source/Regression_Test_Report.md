# Build 775 / Process v185: Recording relationship preservation and transfer reconciliation

## Current local acceptance
3655 passed, 0 failed, 191 skipped; 504 Python files compile. Ruff and release hygiene passed. See REGRESSION_RESULTS_v775.txt for local runtime and native acceptance limitations.


* Copy/Delete SHALL preserve individually corroborated recordings with uncertain relationships under distinct neutral catalog identities, without retagging or renaming their original folders, subject to overlap, transfer and integrity safeguards.
* Relationship classification SHALL retain exact FLAC name/size requirements for copies; a historical copy plus changed file sizes alone is not an alternate. Transfer outcomes SHALL reconcile each discovered group and record explicit safe-retention/transfer status.

See current regression results and remediation plan. Native acceptance pending.

## Historical status
# Build 774 / Process v185: Tribute performers and event context

* Non-compliant setlist processing SHALL distinguish explicitly identified performers from tribute honorees. Named tribute acts and positively supported multi-artist lineups are eligible; generic collection labels are not performers.
* Event detection SHALL recognize plural benefits/tributes and named celebration forms without treating tours or recording lineage as events; Add Identified Events remains the display control.

See current regression results and remediation plan. Native acceptance pending.

## Historical status
# Build 773 / Process v185: Structured setlist headers and safe metadata correction

* Non-compliant inventory SHALL recognize singular/plural Artist labels and coherent inline Artist/Date/Venue/Location tuples in supported field orders, using existing calendar and place matchers and uniquely matched Artist DB prefixes.
* Selected setlist performance dates SHALL refine compatible unknown or partial dates; standalone years are valid and upload/transfer/source credit dates are excluded. Conflicting complete dates are not overridden.
* Unmatched track, disc and generic collection placeholders SHALL not become artists. Rename SHALL allow corroborated placeholder replacement, duplicate ISO date removal and confirmed weak path field substitutions while retaining meaningful numeric identifiers and ordinary recording qualifiers.

See current regression results and remediation plan. Native acceptance pending.

## Historical status
# Build 772 source-local regression

Staged reference-master suite: 3,769 passed, 45 skipped, zero failures before final narrow placeholder rename refinement. Final focused incident suite after refinement: 46 passed, including 22 new Build 772 and 24 Build 771 cases. Final database-free full suite: 3,625 passed, 191 skipped, zero failures. All source lint and release hygiene checks passed.

See REGRESSION_RESULTS_v772.txt and docs/validation/build772-*.txt. Native release acceptance remains mandatory.
