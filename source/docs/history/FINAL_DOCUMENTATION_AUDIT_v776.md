Build 776 / Process v186 — External managed event vocabulary

The event vocabulary is the fourth managed reference file: events.txt, alongside artists.sqlite, cities.sqlite and venues.sqlite. The release operator alone maintains the authoritative UTF-8 text file in C:\dev\ArtistDB-Master (or /mnt/c/dev/ArtistDB-Master, or the -ArtistDbRoot override). Raw solution source contains none of these four master files; the operator supplies them separately. Installed TLO reads TLOHome/TLO_DBs/events.txt at the start of each operation, shares an immutable snapshot with workers, and never creates, edits or substitutes the file. Missing or invalid data warns and disables new event recognition, while structural performer/honoree safeguards and previously cataloged exact show identities remain intact. Keep all seven section headers; one literal word or phrase per line, blank lines and # or ; comment lines allowed; matching is case-insensitive. Complete packages, MSI installation/upgrades and database-inclusive ZIP updates replace the managed file with the released master. Database-free ZIP updates omit and preserve it. Anyone modifying a local managed reference must save their own copy before updating and restore it afterward if desired. No separate event editing interface or automatic backup is provided.

Previous build review (historical):
TLO v2.0 Build 775 / Process v185 — Recording relationship preservation and transfer reconciliation

* Copy/Delete SHALL preserve individually corroborated recordings with uncertain relationships under distinct neutral catalog identities, without retagging or renaming their original folders, subject to overlap, transfer and integrity safeguards.
* Relationship classification SHALL retain exact FLAC name/size requirements for copies; a historical copy plus changed file sizes alone is not an alternate. Transfer outcomes SHALL reconcile each discovered group and record explicit safe-retention/transfer status.

Source candidate. Local regression evidence is recorded in docs/history/REGRESSION_RESULTS_v775.txt; native Windows/Linux/macOS build, database staging, signing and installation acceptance remain required.
