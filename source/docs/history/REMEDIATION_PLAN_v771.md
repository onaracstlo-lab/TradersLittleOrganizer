# Build 771 follow-up

* Restrict Artist–Album dash parsing to the logical show folder. Storage/collection ancestors such as abc-x-y-z are not artist/album evidence.
* Treat explicitly named same-show samples, end-of-set audio and supplemental versions as part of their audio-bearing parent, while retaining independently identified nested shows.
* Preserve separate, fully identified same-name recordings with corroborated existing tags when their recording relationship is uncertain: transfer without renaming, retagging, conversion or destructive corruption handling; use distinct collision labels in the catalog. Unverified identities remain untouched and are explicitly reported.
* Resolve independent nested shows deepest-first; do not transfer a parent that would swallow a retained independent child.
* Write copyDeleteSkipped.txt with recorded exception reasons, source, destination and status; include unidentified retained sources in unidentifiedShows.txt without adding them to destination inventory. Report moved-but-unretagged and tag-review cases.
* For reversal of a whole Copy/Delete run, enter the original source path, not the destination. Preview and inspect before confirming.
* Process v185 and external reference masters unchanged; this is a source candidate, not a signed release.

Native acceptance: stage the three approved master databases and execute the unchanged Process v185 release gates. Use Dry Run with the restored original input source and a verified backup before repeating Copy/Delete. No local test attests Windows native storage or release signing.
