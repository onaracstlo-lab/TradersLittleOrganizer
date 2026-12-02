# Build 770 follow-up

Run native Windows regression tests without weakening the release/signing gates. Verify rootless catalog output exactly for both Manual Tweaks workflows in all three allowed work areas, and legacy physical-root compatibility. Confirm undo restores original bytes. Hosted Build 769 run 46573527521 is an actual program failure; the new regression reproduces it under simulated Windows join semantics on POSIX. Native CI, mapped/SUBST, WSL/NFS/SMB and installer/signing acceptance remain pending.
