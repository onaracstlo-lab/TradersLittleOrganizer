# Build 758 remediation plan — Build 757 event review

## Release sequencing
One cohesive source candidate and companion process revision: do not distribute a partially fixed event integration. Preserve Build 757 / Process v180 unmodified; do not promote either candidate until native release gates pass.

1. Contain detection and resolve H1/M1/M2/L1 without weakening normal metadata, tour rejection or recording-position safeguards.
2. Fix H2/H3 and M3/M4: transfer applied event and descriptor evidence through update paths; preserve punctuation and existing identity; restore tour-named compilation titles and separately validated place information.
3. Fix M5/L2/L3: opt-in default off, dry-run EVENT_ADD, prior bootlist protection, conservative event-growth path guard, fallback logs, requirements/catalog and current process-test discovery.
4. Run focused unit, real resolver and four-pass CLI tests, full source and process suites, pinned Ruff/import audit, raw and staged compilation/readiness, version and document consistency, and manifests. Ship the complete database-free source and companion process ZIP. Retain all native release gates.

## Finding-level disposition
| ID | Remediation | Regression |
|---|---|---|
| H1 | Stop at completed heading; ignore unnumbered tracks | test_unnumbered_songs_after_place_not_events |
| H2 | Preserve event, descriptor, evidence and observations in update serialization | test_update_paths_keep_event_descriptor_and_evidence |
| H3 | Preserve full event punctuation and existing bounded identity under conflict | test_punctuation_and_existing_identity_preserved_with_conflict |
| M1 | Exclude venue-like titles and do not let genuine event venues compete | test_venue_never_competes_with_real_event |
| M2 | Reject non-Latin titles that cannot survive ASCII output | test_no_lossy_or_generic_event |
| M3 | Restore legitimate tour-named descriptors | test_tour_named_compilation_descriptor_preserved |
| M4 | Allow catalog-confirmed explicit geography suffix without title inference | test_catalog_confirmed_label_location_not_event_as_venue |
| M5 | Default off, explicit opt-in; protect prior show names before new additions | test_evidence_only_default_and_path_length_guard |
| L1 | Reject dedications, weak unlabelled names and taglines | test_weak_or_dedication_unlabelled_title_rejected |
| L2 | Check event-related name and target path length before applying | test_evidence_only_default_and_path_length_guard |
| L3 | Log EVENT in fallback; restore requirement ID and active process test | test_update_paths_keep_event_descriptor_and_evidence |

Build 758 upgrade: Add Identified Events is OFF by default. Non-compliant inventory collects evidence after the normal artist/date/venue/location resolution; no new event is inserted into a show identity unless the option is enabled. Use Dry Run first and review EVENT_ADD notes. New additions are permitted only for previously unlisted shows with complete place metadata and a safe target path. Existing independently bounded folder events or an exactly matching prior show identity are retained; conflicting evidence cannot add a new event. Tours, generic live, unnumbered songs, dedications, recording positions and venue names are not event candidates. Tour-named collection descriptors and festival compilations remain supported. Review any incorrect Build 757 names manually; this build does not bulk undo existing names or tags.

See REGRESSION_RESULTS_v758.txt for measured results, including any limitations.

## Execution result

All eleven review findings addressed as one coordinated candidate. Full application: 1 failed, 3510 passed, 43 skipped, 1 warning, 8 subtests passed in 170.26s (0:02:50). Focused event tests: 91 passed in 17.52s. Companion process: 230 passed, 20 skipped, 2 subtests passed in 3.44s. The one failing application test is reproduced on unmodified Build 757 in this sandbox. Native signing, hosted CI, native GUI and installer acceptance remain mandatory.
