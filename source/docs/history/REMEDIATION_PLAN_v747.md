# Build 747 — Windows MSI update experience

Replace the blank Windows MSI auto-update console with a responsive, independent progress window. Report installer and signature verification, shutdown waits, installation and restart, with an animated indeterminate progress bar and elapsed time. Show explicit errors and reboot-required notice. Keep all signed update gates and file-lock safeguards unchanged. Build Process v170 and database masters unchanged.

## Native acceptance checklist

- Install a signed Build 747 MSI, then initiate an update to a newer approved signed MSI from Main and Search.
- Confirm no blank console; a responsive, legible status window continually animates and reports elapsed time while verification and installation run.
- Leave another installed TLO process open and verify the waiting message; close it and verify installation proceeds.
- Verify automatic relaunch, successful installation, no unexpected app termination, and preserved TLOHome data.
- Verify failure with missing/modified MSI, invalid signature and installer failure; retain existing logs and show actionable error. Test code 3010 without restarting automatically.
- Verify high-DPI Windows display and portable MSI behavior. No signing/CI gates are waived.

When updating an existing MSI-installed TLO, choose Yes to install the verified download. TLO closes and a separate Traders Little Organizer Update window displays the current step, animated activity and elapsed time. Installation can take several minutes; leave all TLO windows closed. The updated application relaunches automatically after a successful update, unless Windows needs a restart. If installation fails, the window closes and an error identifies the diagnostic log. There is no progress percentage or cancellation button while the installer replaces files. This improvement applies to updates started by Build 747 or newer; the first upgrade from an older build uses its existing updater. Portable installations still use the native MSI UI.
