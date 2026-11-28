# Build 748 / Process v171 — solution database separation

Database-free solution source bundle. No SQLite database, database sidecar, legacy database text file or database-related CSV is delivered with the source. Process v171 rejects contaminated raw source before staging or public source publication, copies the four approved external masters from dev/ArtistDB-Master into the temporary native build snapshot, and verifies their SHA-256. Runnable MSI/complete and database-inclusive update packages retain their existing reference-data policy. Runtime behavior and prior MSI progress change are unchanged.

Verify the raw archive has no database files or exports; retain the doc CSVs. On the build workstation validate the exact external directory and all four files. Run native tests, signing and MSI acceptance using the staged snapshot.
