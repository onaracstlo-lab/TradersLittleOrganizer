# TLO v2.0 Build 762 / Process v185

Build 762 adds explicit full-folder-path Manual Tweaks batches, including same-filesystem cross-parent moves, normal destination inventory, precise old-record cleanup, and metadata-only undo. Existing single-folder and legacy leaf-name workflows remain. Native acceptance pending.

Retained Build 758 event safeguards: Add Identified Events is OFF by default. Non-compliant inventory collects evidence after the normal artist/date/venue/location resolution; no new event is inserted into a show identity unless the option is enabled. Use Dry Run first and review EVENT_ADD notes. New additions are permitted only for previously unlisted shows with complete place metadata and a safe target path. Existing independently bounded folder events or an exactly matching prior show identity are retained; conflicting evidence cannot add a new event. Tours, generic live, unnumbered songs, dedications, recording positions and venue names are not event candidates. Tour-named collection descriptors and festival compilations remain supported. Review any incorrect Build 757 names manually; this build does not bulk undo existing names or tags.

Run 46462840362 (prior Build 760) stopped at the native progress-window smoke because its extracted fragment depended on an unset signer parameter. Build 761 narrowed the fixture to UI-only state and helper functions; production worker and all security gates are unchanged. Native acceptance pending.

MSI signer authorization survives normal Artifact Signing issuer rotation; preserve exact TLOHome drive and path; add fail-closed destination and rollback diagnostics. Prior UTF-8 test I/O and event safeguards retained. Native acceptance pending; older cached installers may need separate recovery.
