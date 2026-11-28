# Build 747 / GitHub Build Process v170

Replace the blank Windows MSI auto-update console with a responsive, independent progress window. Report installer and signature verification, shutdown waits, installation and restart, with an animated indeterminate progress bar and elapsed time. Show explicit errors and reboot-required notice. Keep all signed update gates and file-lock safeguards unchanged. Build Process v170 and database masters unchanged.

Final local application regression: 3285 passed, 41 skipped, 1 deselected (local process-pool socket restriction), 2 warnings, 8 subtests passed. Focused MSI coverage: 44 passed, 2 native Windows skips. Process v170: 198 passed, 20 skipped. Ruff, source hygiene and independent release readiness passed. Native Windows progress-window, installer and signing acceptance remain pending. See REGRESSION_RESULTS_v747.txt.
