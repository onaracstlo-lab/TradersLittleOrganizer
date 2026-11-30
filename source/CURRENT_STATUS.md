# TLO v2.0 Build 759 / Process v182

Retained Build 758 event safeguards: Add Identified Events is OFF by default. Non-compliant inventory collects evidence after the normal artist/date/venue/location resolution; no new event is inserted into a show identity unless the option is enabled. Use Dry Run first and review EVENT_ADD notes. New additions are permitted only for previously unlisted shows with complete place metadata and a safe target path. Existing independently bounded folder events or an exactly matching prior show identity are retained; conflicting evidence cannot add a new event. Tours, generic live, unnumbered songs, dedications, recording positions and venue names are not event candidates. Tour-named collection descriptors and festival compilations remain supported. Review any incorrect Build 757 names manually; this build does not bulk undo existing names or tags.

Native acceptance pending.

Build 759: Windows pre-signing test portability: explicit UTF-8 for repository-owned test text I/O; regression simulates CP1252, preserving strict decoding and all release gates. No application behavior, event policy or database changes.
