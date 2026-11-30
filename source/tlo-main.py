"""TLO Main GUI for configuring and running Inventory, Add Shows, and Tag workflows."""

from tlo_version import VERSION as _TLO_CANONICAL_VERSION
__version__ = _TLO_CANONICAL_VERSION

from tlo_diagnostics import debug_suppressed_exception
import multiprocessing

if __name__ == "__main__":
    multiprocessing.freeze_support()

import argparse
import io
import os
import queue
import signal
import shutil
import sys
import subprocess
from console_output_lib import console_emit
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
from tkinter import filedialog, messagebox, scrolledtext, ttk

from inventory_parser_lib import Config


class _InventoryStartCancelled(Exception):
    pass
from tlo_options import (
    GUI_CHECKBOX_OPTIONS,
    OPTIONS_BY_FIELD,
    add_options_to_parser,
    apply_lookup_dependency,
    parse_bool,
    parse_corrupt_file_policy,
    parse_corrupt_folder_policy,
    parse_percent_0_100,
    validate_compliant_rename_exclusivity,
    validate_corruption_policy,
)
from tlo_path_inputs import normalize_platform_input_path, resolve_current_storage_volume, resolve_tlo_home as resolve_inventory_tlo_home, strip_optional_quotes
from tlo_startup_help import report_missing_tlo_home
from inventory_list_lib import parse_search_path_input
from tlo_setlistfm_lookup import (
    MAX_REQUESTS_PER_RUN,
    MIN_REQUEST_INTERVAL_SECONDS,
    UPGRADE_MAX_REQUESTS_PER_DAY,
    UPGRADE_REQUESTS_PER_SECOND,
    api_key_available,
    upgrade_api_key_available,
    upgrade_api_key_status,
)
from logging_lib import delete_logs_for_tokens
from tlo_bootlist_volume_policy import normalize_volume_action
from tlo_main_lib import run_inventory
from tlo_tag_lib import run_tagger_jobs
from tlo_version import BUNDLE_BUILD, PUBLIC_VERSION, versioned_title
from tlo_research_lib import research_logs
from tlo_window_icons import install_window_icon
import tlo_preferences
from tlo_gui_shortcuts import install_global_ctrl_a
from tlo_gui_shortcuts import configure_centered_ttk_button_text, bounded_initial_window_size, schedule_tk_after
from tlo_text_utils import read_text_file_sample
from tlo_github_updates import (
    check_for_updates,
    download_update,
    install_downloaded_msi,
    is_auto_update_enabled,
    set_auto_update_enabled,
    should_auto_check,
)

GUI_THREAD_CALLBACK_TIMEOUT_SECONDS = 30.0  # scheduling only; human dialogs have no timeout

CORRUPT_FILE_GUI_VALUES = {
    "keep": "Keep and report",
    "delete": "Delete corrupt files",
}
CORRUPT_FOLDER_GUI_VALUES = {
    "never": "Never",
    "all": "100% corrupt only",
    "threshold": "At threshold",
}
CORRUPT_FILE_GUI_TO_POLICY = {label: value for value, label in CORRUPT_FILE_GUI_VALUES.items()}
CORRUPT_FOLDER_GUI_TO_POLICY = {label: value for value, label in CORRUPT_FOLDER_GUI_VALUES.items()}


def _setlistfm_upgrade_gate_message(status: str) -> str:
    """Return a non-secret explanation when a setlist.fm control is unavailable."""
    if status == "missing-normal":
        return "setlist.fm is disabled because SETLISTFM_API_KEY is unavailable."
    if status == "mismatch":
        return "setlist.fm Upgrade is disabled because the legacy upgrade key does not match SETLISTFM_API_KEY. Remove or correct the legacy variable."
    if status == "invalid-characters":
        return "setlist.fm Upgrade is disabled because one of the configured keys contains invalid control or invisible characters."
    return ""


def _thorough_setlist_info_message(*, thorough: bool, etree_enabled: bool, setlistfm_enabled: bool, setlistfm_upgrade: bool) -> str:
    """Warn only for Thorough setlist.fm use under the normal, slower access limits."""
    del etree_enabled  # etreeDB alone does not require a Thorough-specific status line.
    if not thorough or not setlistfm_enabled or setlistfm_upgrade:
        return ""
    return (
        "Thorough Setlist Matching with setlist.fm enabled and setlist.fm Upgrade off will be slow "
        "because the normal 600-ms / 1,400-call limits apply unless setlist.fm Upgrade is enabled."
    )


def _start_activity_indicator(progress_bar) -> bool:
    """Start one indeterminate progress bar at the shared animation interval."""
    if progress_bar is None:
        return False
    progress_bar.start(ACTIVITY_INDICATOR_INTERVAL_MS)
    return True

from tlo_inventory_update import (
    UPDATER_DISPLAY_VERSION,
    UPDATER_TITLE,
    delete_new_keep_old,
    duplicate_work_items,
    ensure_updater_directories,
    prepare_updater_config,
    process_duplicate_folder,
    process_new_shows,
    review_paths_for_duplicate,
    updater_delete_script_path,
    archive_updater_delete_script_for_new_session,
)
from tlo_dragdrop import (
    append_search_path_values,
    create_tk_root,
    enable_folder_path_drop,
    enable_search_path_folder_drop,
    enable_single_folder_or_txt_drop,
    enable_leaf_folder_drop,
)
from tlo_manual_updates import (
    apply_folder_manual_update,
    apply_manual_updates_file,
    apply_unidentified_manual_update,
    manual_update_source_kind,
    parse_manual_updates_file,
)
from tlo_copy_requests import (
    CopyRequestError,
    STATUS_CLOSED,
    close_request,
    copy_available,
    destination_stale_lock_details,
    clear_destination_stale_lock,
    create_or_open_request_paths,
    delete_request,
    format_bytes,
    list_request_entries,
    list_requests,
    load_request,
    preview_request,
    request_dir,
    source_request_change_state,
    update_request_from_source,
)
from tlo_redundancy import (
    RedundancyError,
    canonical_redundancy_text,
    load_redundancy_groups,
    redundancy_path,
    save_redundancy_text,
)
from tlo_run_settings import append_run_settings
from tlo_runtime_control import (
    clear_cancel_request,
    is_cancel_requested,
    request_cancel,
    request_cancel_and_terminate_active_executor,
    terminate_all_children,
    flush_standard_streams,
    request_pause,
    clear_pause,
    is_pause_requested,
    inventory_operation_lock,
)
from tlo_ux import (
    ACTIVITY_INDICATOR_INTERVAL_MS,
    RunMonitor,
    RunIssue,
    PreviewResult,
    collect_current_log_issues,
    format_elapsed,
    format_preview,
    issue_group_counts,
    main_window_checkbox_values,
    merge_issues,
    open_path,
    operation_review_lines,
    preview_add_shows,
    preview_operation,
    validate_search_path,
    validate_tag_path,
)


WINDOW_TITLE = versioned_title("TLO Main GUI")


def _dialog_title(label: str = "TLO Main") -> str:
    """Return the versioned title used by every tlo-main message box."""
    return versioned_title(str(label or "TLO Main"))


def _format_elapsed_time(seconds):
    try:
        total_seconds = max(0, int(round(float(seconds))))
    except Exception:
        total_seconds = 0
    hours, remainder = divmod(total_seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours:d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:d}:{secs:02d}"


_MAIN_HELP_FIELDS = (
    "search_path_override",
    "compliant",
    "as_is_artist_name",
    "proper_grammar",
    "deep_audio_check",
    "tag_during_inventory",
    "artist_in_album",
    "tag_copy_during_inventory",
    "tag_copy_destination",
    "tag_copy_and_delete_enabled",
    "tag_copy_and_delete_path",
    "rename_compliantly",
    "add_identified_events",
    "convert_shn",
    "delete_extra_tags",
    "etree_lookup",
    "setlistfm_lookup",
    "setlistfm_upgrade",
    "thorough_setlist_matching",
    "corrupt_files",
    "corrupt_folders",
    "corrupt_folder_threshold",
    "performance_mode",
    "max_workers",
    "current_storage_volume",
)

_HELP_LABEL_OVERRIDES = {
    "search_path_override": "Path(s)",
    "tag_copy_destination": "Tag Copy Destination",
    "tag_copy_and_delete_path": "Tag Copy/Delete Destination",
    "corrupt_files": "Corrupt files",
    "corrupt_folders": "Corrupt folders",
    "corrupt_folder_threshold": "Corrupt folder threshold",
    "current_storage_volume": "Current Storage",
}


def _option_help_line(field: str) -> str:
    option = OPTIONS_BY_FIELD[field]
    label = _HELP_LABEL_OVERRIDES.get(field) or option.gui_label or field.replace("_", " ").title()
    option_form = option.flag + (f" {option.metavar}" if option.metavar else "")
    return f"  {label:<28} {option_form}"


def _build_help_text() -> str:
    field_lines = "\n".join(_option_help_line(field) for field in _MAIN_HELP_FIELDS)
    return (
        "tlo-main\n\n"
        "GUI fields and their command-line forms:\n"
        "  TLOHome                      --TLOHome DIR\n"
        f"{field_lines}\n"
        "  Slam                         --/slam STRING   (only valid with --search-path)\n"
        "  Silent                       --silent   (command-line only; no GUI control)\n"
        "  Debug                        --debug [BOOL]   (command-line only; no GUI control)\n\n"
        "Argument details:\n"
        "  --TLOHome DIR        Fully qualified existing writable directory path. Defaults from the TLOHome environment variable when present.\n"
        "  --search-path STRING  Path(s). Required when Inventory starts. Accepts semicolon-separated path entries; each may use [Volume], --/slam, --/copy, and --/copy-delete. A .txt entry is read using the inventory-control-file format.\n"
        "                        In the native Windows GUI, drag one or more folders or .txt control files from File Explorer onto Path(s); each drop appends semicolon-separated entries.\n"
        "  --/slam STRING        Artist override paired with --search-path. Invalid by itself.\n"
        "  --silent             Suppress all console output.\n"
        "  --compliant          Use the simplified compliant Phase 2/3 parsing rules. Mutually exclusive with --rename-compliantly.\n"
        "  --as-is-artist-name  Preserve the artist name found in metadata instead of replacing a matched alias with the Artist DB master name.\n"
        "  --proper-grammar     Prefer the DB-backed Proper Grammar alias when available. As-Is Artist Name overrides this preference.\n"
        "  --deep-audio-check   Verify every audio stream (FLAC PCM MD5 plus sample count); probe and restore a temporary tag first. Very slow; default off.\n"
        "  --tag-during-inventory  Tag in place during inventory-time tagging; mutually exclusive with Tag Copy and Tag Copy/Delete Original.\n"
        "  --tag-copy-during-inventory  Copy each music folder before tagging and tag the copy instead of the original.\n"
        "  --tag-copy-destination DIR   Destination parent directory for Tag Copy. The GUI asks after Inventory or Tag is started.\n"
        "  Tag Copy/Delete Original --tag-copy-delete-original\n"
        "  --tag-copy-delete-original   Enable Tag Copy/Delete Original. In the GUI, starting Inventory or Tag opens the destination and deletion-warning window.\n"
        "  --tag-copy-and-delete DIR Supply the Tag Copy/Delete Original destination on the command line; this also enables the mode.\n"
        "  --rename-compliantly         Rename using the resolved Show Name. Mutually exclusive with --compliant.\n"
        "  --convert-shn                Convert .shn/.shnf files to .flac during Tag or inventory-time tagging, deleting originals only after successful conversion.\n"
        "  --no-artist-in-album         Omit the artist-name prefix from Album tags.\n"
        "  --delete-extra-tags          Remove all tag fields except Artist, Album, Track Number, and Track Title when tagging.\n"
        "  --etree-lookup                Enable etreeDB venue/location lookup after artist and date are identified.\n"
        "  --setlistfm-lookup            Enable setlist.fm fallback/evidence lookup. Requires --etree-lookup on the command line.\n"
        "  --setlistfm-upgrade           Enable approved upgraded setlist.fm limits using the normal API key.\n"
        "  --thorough-setlist-matching  Compare additional local and enabled online setlist candidates for better track-title accuracy.\n"
        "  --corrupt-files ACTION       keep or delete individual corrupt files when their folder is retained.\n"
        "  --corrupt-folders POLICY     never, all, or threshold.\n"
        "  --corrupt-folder-threshold PERCENT  0-100; valid only with --corrupt-folders threshold.\n"
        "  --performance-mode MODE      gentle, balanced, fast, or extreme.\n"
        "  --max-workers N              Maximum search-path workers; 0 uses the performance-mode default.\n"
        "  --debug [BOOL]               Command-line only. With no value, enables debug output; also accepts true/false, yes/no, y/n, 1/0.\n"
        "  --current-storage-volume STRING  Prepopulate the Add New Shows Current Backup/Storage Drive and Volume field. Overrides TLOCurrentStorage.\n\n"
        "GUI buttons:\n"
        "  Tag               Tag the current master Path(s) directly using the current main-window settings; no separate Tag window is opened.\n"
        "  Add New Shows     Open the updater workflow for readyForXfer/staged/dups processing.\n"
        "  Research          Search TLOHome comp/meta logs.\n"
        "  ☰ > Copy Requests Create, continue, report, close, or delete persistent list-driven copy requests.\n"
        "  Quit              Close the GUI.\n"
        "  Inventory (full)  Validate the form and show Review Operation before inventory.\n"
        "  Pause / Resume    Pause or resume traversal between directory operations.\n"
        "\nStartup defaults are stored in TLOHome/tlo-preferences.ini (created on first startup).\n"
        "Use hamburger > Edit Preferences; Save & Close records changes for the next launch.\n"
        "Current controls and running operations remain unchanged.\n"
        "Explicit command-line flags override the preference defaults for that launch.\n"
        "\nRun settings are appended to TLOHome/logs/runSettings.log before an operation starts.\n"
    )


HELP_TEXT = _build_help_text()


def _default_max_workers_for_mode(mode):
    """Return the automatic Max Workers ceiling for one Performance Mode."""
    cpu_count = max(1, int(os.cpu_count() or 1))
    mode = str(mode or "balanced").strip().lower()
    if mode == "gentle":
        return 1
    if mode == "balanced":
        return min(2, cpu_count)
    if mode == "fast":
        return cpu_count
    if mode == "extreme":
        # Extreme's postprocess pool is I/O-heavy and intentionally allows up
        # to four workers per CPU, with the established 64-thread hard cap.
        return min(cpu_count * 4, 64)
    return min(2, cpu_count)


class _QueueWriter(io.TextIOBase):
    def __init__(self, q):
        self.q = q

    def write(self, s):
        if s:
            self.q.put(s)
        return len(s)

    def flush(self):
        return None


class PreviewWindow:
    """Run and display a non-destructive folder-level preview."""

    def __init__(self, parent, config, *, operation, tag_path="", preview_func=None):
        self.parent = parent
        self.config = config
        self.operation = operation
        self.tag_path = tag_path
        self.preview_func = preview_func
        self.cancelled = False
        self.window = tk.Toplevel(parent)
        self.window.title(versioned_title(f"{operation} Preview"))
        self.window.transient(parent)
        self.window.protocol("WM_DELETE_WINDOW", self._close)
        self.status_var = tk.StringVar(value="Resolving show names and planned work. No files will be changed.")
        frame = ttk.Frame(self.window, padding=10)
        frame.grid(sticky="nsew")
        self.window.columnconfigure(0, weight=1)
        self.window.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(1, weight=1)
        ttk.Label(frame, textvariable=self.status_var, justify="left").grid(row=0, column=0, sticky="w", pady=(0, 6))
        self.text = scrolledtext.ScrolledText(frame, width=100, height=30, font=tkfont.nametofont("TkFixedFont"), wrap="word")
        self.text.grid(row=1, column=0, sticky="nsew")
        buttons = ttk.Frame(frame)
        buttons.grid(row=2, column=0, sticky="e", pady=(8, 0))
        self.close_button = ttk.Button(buttons, text="Cancel Preview", command=self._close)
        self.close_button.grid(row=0, column=0, padx=4)
        self._worker = threading.Thread(target=self._run, daemon=True)
        self._worker.start()

    def _run(self):
        try:
            if self.preview_func is not None:
                result = self.preview_func(lambda: self.cancelled)
            else:
                result = preview_operation(
                    self.config,
                    operation=self.operation,
                    tag_path=self.tag_path,
                    cancel_check=lambda: self.cancelled,
                )
        except Exception as exc:
            result = PreviewResult(
                operation=self.operation,
                issues=[RunIssue("Preview error", str(exc).strip() or exc.__class__.__name__, severity="error", source="preview")],
            )
        schedule_tk_after(self.window, 0, lambda: self._finish(result))

    def _finish(self, result):
        if self.cancelled:
            return
        self.text.delete("1.0", tk.END)
        self.text.insert("1.0", format_preview(result))
        self.text.configure(state="disabled")
        if result.issues and any(issue.severity == "error" for issue in result.issues):
            self.status_var.set("Preview completed with input problems. No files were changed.")
        else:
            self.status_var.set("Preview complete. No files were changed.")
        self.close_button.configure(text="Close")

    def _close(self):
        self.cancelled = True
        try:
            self.window.destroy()
        except tk.TclError:
            pass


class IssuesWindow:
    """Present run issues by category with path and log-opening actions."""

    def __init__(self, parent, issues, *, tlo_home, title="Run Issues"):
        self.parent = parent
        self.issues = list(issues or [])
        self.tlo_home = tlo_home
        self.window = tk.Toplevel(parent)
        self.window.title(versioned_title(title))
        self.window.transient(parent)
        # Keep the viewport narrower than the total fixed-width issue columns so
        # the horizontal scrollbar has a real scrollable range.
        self.window.geometry("1050x520")
        self.window.minsize(760, 340)
        frame = ttk.Frame(self.window, padding=10)
        frame.grid(sticky="nsew")
        self.window.columnconfigure(0, weight=1)
        self.window.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(1, weight=1)
        counts = issue_group_counts(self.issues)
        summary = ", ".join(f"{name}: {count}" for name, count in counts.items()) or "No issues were recorded."
        ttk.Label(frame, text=summary, wraplength=950, justify="left").grid(row=0, column=0, sticky="ew", pady=(0, 8))
        columns = ("severity", "category", "message", "path")
        self.tree = ttk.Treeview(frame, columns=columns, show="headings", height=18)
        self.tree.heading("severity", text="Level")
        self.tree.heading("category", text="Category")
        self.tree.heading("message", text="Explanation")
        self.tree.heading("path", text="Path")
        self.tree.column("severity", width=80, stretch=False)
        self.tree.column("category", width=190, stretch=False)
        self.tree.column("message", width=720, minwidth=520, stretch=False)
        self.tree.column("path", width=600, minwidth=360, stretch=False)
        yscroll = ttk.Scrollbar(frame, orient="vertical", command=self.tree.yview)
        xscroll = ttk.Scrollbar(frame, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=yscroll.set, xscrollcommand=xscroll.set)
        self.tree.grid(row=1, column=0, sticky="nsew")
        yscroll.grid(row=1, column=1, sticky="ns")
        xscroll.grid(row=2, column=0, sticky="ew")
        for index, issue in enumerate(self.issues):
            self.tree.insert("", "end", iid=str(index), values=(issue.severity.title(), issue.category, issue.message, issue.path))
        self.tree.bind("<Double-1>", lambda _event: self._open_selected())
        buttons = ttk.Frame(frame)
        buttons.grid(row=3, column=0, columnspan=2, sticky="e", pady=(8, 0))
        ttk.Button(buttons, text="Open Folder", command=self._open_selected).grid(row=0, column=0, padx=4)
        ttk.Button(buttons, text="Open Logs", command=self._open_logs).grid(row=0, column=1, padx=4)
        ttk.Button(buttons, text="Close", command=self.window.destroy).grid(row=0, column=2, padx=4)

    def _selected_issue(self):
        selected = self.tree.selection()
        if not selected:
            return None
        try:
            return self.issues[int(selected[0])]
        except Exception:
            return None

    def _open_selected(self):
        issue = self._selected_issue()
        if issue is None or not issue.path or not open_path(issue.path):
            messagebox.showinfo(_dialog_title("TLO Issues"), "Select an issue that contains an accessible path.", parent=self.window)

    def _open_logs(self):
        logs_path = os.path.join(self.tlo_home, "logs")
        if not open_path(logs_path):
            messagebox.showerror(_dialog_title("TLO Issues"), f"Unable to open logs directory: {logs_path}", parent=self.window)


def _show_operation_review(parent, *, title, lines, preview_callback=None):
    """Return True only when the user starts the reviewed operation."""
    result = {"start": False}
    dialog = tk.Toplevel(parent)
    dialog.title(versioned_title(title))
    dialog.transient(parent)
    dialog.grab_set()
    dialog.resizable(True, True)
    frame = ttk.Frame(dialog, padding=12)
    frame.grid(sticky="nsew")
    dialog.columnconfigure(0, weight=1)
    dialog.rowconfigure(0, weight=1)
    frame.columnconfigure(0, weight=1)
    frame.rowconfigure(1, weight=1)
    ttk.Label(
        frame, text="Review the operation before it starts.",
        font=tkfont.nametofont("TkHeadingFont"),
    ).grid(row=0, column=0, sticky="w", pady=(0, 8))

    # Keep the complete ordered review visible without allowing a long settings
    # list to push the Start/Go Back buttons below the bottom of the screen.
    # Unlike a Text widget, the canvas retains the existing Label formatting.
    review_width = min(820, max(320, dialog.winfo_screenwidth() - 100))
    review_canvas = tk.Canvas(frame, width=review_width, borderwidth=0, highlightthickness=0)
    review_scrollbar = ttk.Scrollbar(frame, orient="vertical", command=review_canvas.yview)
    review_canvas.grid(row=1, column=0, sticky="nsew")
    review_scrollbar.grid(row=1, column=1, sticky="ns")
    review_content = ttk.Frame(review_canvas)
    content_id = review_canvas.create_window((0, 0), window=review_content, anchor="nw")
    review_content.columnconfigure(0, weight=1)
    review_text = "\n".join(lines)
    review_label = ttk.Label(
        review_content, text=review_text, justify="left", wraplength=review_width - 20,
    )
    review_label.grid(row=0, column=0, sticky="ew")
    warning_label = None
    if any(line.endswith("Yes") for line in lines if line.startswith("Original files may be changed:")):
        warning_label = ttk.Label(
            review_content,
            text="This operation can change original folders or audio files. Dry Run is non-destructive.",
            justify="left", wraplength=review_width - 20,
        )
        warning_label.grid(row=1, column=0, sticky="w", pady=(10, 0))

    def update_scrollbar(first, last):
        if float(first) <= 0.0 and float(last) >= 1.0:
            review_scrollbar.grid_remove()
        else:
            review_scrollbar.grid()
        review_scrollbar.set(first, last)

    review_canvas.configure(yscrollcommand=update_scrollbar)

    def update_region(_event=None):
        review_canvas.configure(scrollregion=review_canvas.bbox("all"))

    def resize_content(event):
        review_canvas.itemconfigure(content_id, width=event.width)
        wraplength = max(100, event.width - 20)
        review_label.configure(wraplength=wraplength)
        if warning_label is not None:
            warning_label.configure(wraplength=wraplength)
        update_region()

    review_content.bind("<Configure>", update_region)
    review_canvas.bind("<Configure>", resize_content)

    def wheel_scroll(event):
        # MouseWheel: Windows/macOS; Button-4/5: Linux/X11.
        if getattr(event, "num", None) in (4, 5):
            steps = -1 if event.num == 4 else 1
        else:
            delta = getattr(event, "delta", 0)
            wheel_units = max(1, round(abs(delta) / 120)) if delta else 0
            steps = -wheel_units if delta > 0 else wheel_units
        if steps:
            review_canvas.yview_scroll(steps, "units")
        return "break"

    for widget in (review_canvas, review_content, review_label, warning_label):
        if widget is not None:
            widget.bind("<MouseWheel>", wheel_scroll)
            widget.bind("<Button-4>", wheel_scroll)
            widget.bind("<Button-5>", wheel_scroll)

    # Size to the content for short reviews; cap tall reviews to fit the screen.
    # The footer stays outside the scrolled viewport and is always accessible.
    review_content.update_idletasks()
    max_review_height = min(580, max(100, dialog.winfo_screenheight() - 240))
    review_canvas.configure(height=max(1, min(review_content.winfo_reqheight(), max_review_height)))
    buttons = ttk.Frame(frame)
    buttons.grid(row=2, column=0, columnspan=2, sticky="e", pady=(14, 0))

    def close(start=False):
        result["start"] = bool(start)
        try:
            dialog.grab_release()
        except tk.TclError:
            pass
        dialog.destroy()

    if preview_callback is not None:
        ttk.Button(buttons, text="Preview Changes", command=lambda: preview_callback(dialog)).grid(row=0, column=0, padx=4)
    ttk.Button(buttons, text="Go Back", command=lambda: close(False)).grid(row=0, column=1, padx=4)
    ttk.Button(buttons, text="Start", command=lambda: close(True)).grid(row=0, column=2, padx=4)
    dialog.protocol("WM_DELETE_WINDOW", lambda: close(False))
    dialog.wait_visibility()
    dialog.focus_force()
    dialog.wait_window()
    return result["start"]


def _show_operation_review_and_log(
    parent,
    *,
    config,
    action,
    title,
    lines,
    preview_callback=None,
):
    """Show Review Operation and append the accepted settings before execution."""
    if not _show_operation_review(
        parent,
        title=title,
        lines=lines,
        preview_callback=preview_callback,
    ):
        return False
    try:
        append_run_settings(config.TLOHome, action, lines)
    except Exception as exc:
        messagebox.showerror(
            _dialog_title("TLO Run Settings Log"),
            f"The operation was not started because its settings could not be written:\n{exc}",
            parent=parent,
        )
        return False
    return True


def _show_completion_dialog(parent, *, title, monitor, issues, tlo_home, primary_output=""):
    dialog = tk.Toplevel(parent)
    dialog.title(versioned_title(title))
    dialog.transient(parent)
    dialog.resizable(False, False)
    frame = ttk.Frame(dialog, padding=12)
    frame.grid(sticky="nsew")
    ttk.Label(frame, text=monitor.completion_text(), justify="left").grid(row=0, column=0, columnspan=4, sticky="w")
    buttons = ttk.Frame(frame)
    buttons.grid(row=1, column=0, columnspan=4, sticky="e", pady=(12, 0))

    def show_issues():
        IssuesWindow(dialog, issues, tlo_home=tlo_home)

    ttk.Button(buttons, text=f"View Issues ({len(issues)})", command=show_issues, state=("normal" if issues else "disabled")).grid(row=0, column=0, padx=4)
    if primary_output:
        ttk.Button(buttons, text="Open Output", command=lambda: open_path(primary_output)).grid(row=0, column=1, padx=4)
    ttk.Button(buttons, text="Open Logs", command=lambda: open_path(os.path.join(tlo_home, "logs"))).grid(row=0, column=2, padx=4)
    ttk.Button(buttons, text="Close", command=dialog.destroy).grid(row=0, column=3, padx=4)
    try:
        dialog.focus_force()
    except tk.TclError:
        pass


def _show_result_dialog(parent, *, title, summary, issues, tlo_home, primary_output=""):
    """Show a consistent completion summary for workflows without a RunMonitor."""
    dialog = tk.Toplevel(parent)
    dialog.title(versioned_title(title))
    dialog.transient(parent)
    dialog.resizable(False, False)
    frame = ttk.Frame(dialog, padding=12)
    frame.grid(sticky="nsew")
    ttk.Label(frame, text=str(summary or "Operation complete."), justify="left", wraplength=780).grid(
        row=0, column=0, columnspan=4, sticky="w"
    )
    buttons = ttk.Frame(frame)
    buttons.grid(row=1, column=0, columnspan=4, sticky="e", pady=(12, 0))

    def show_issues():
        IssuesWindow(dialog, issues, tlo_home=tlo_home)

    ttk.Button(
        buttons,
        text=f"View Issues ({len(issues)})",
        command=show_issues,
        state=("normal" if issues else "disabled"),
    ).grid(row=0, column=0, padx=4)
    if primary_output:
        ttk.Button(buttons, text="Open Output", command=lambda: open_path(primary_output)).grid(row=0, column=1, padx=4)
    ttk.Button(buttons, text="Open Logs", command=lambda: open_path(os.path.join(tlo_home, "logs"))).grid(row=0, column=2, padx=4)
    ttk.Button(buttons, text="Close", command=dialog.destroy).grid(row=0, column=3, padx=4)
    try:
        dialog.focus_force()
    except tk.TclError:
        pass



def _initial_checkbox_values(cli_args, preferences=None, explicit_fields=()) -> dict[str, bool]:
    """Apply preferences before explicit command-line overrides."""
    preferences = preferences or {}
    explicit_fields = set(explicit_fields)
    values = {
        option.config_field: bool(
            getattr(cli_args, option.config_field, option.default)
            if option.config_field in explicit_fields
            else preferences.get(option.config_field, getattr(cli_args, option.config_field, option.default))
        )
        for option in GUI_CHECKBOX_OPTIONS
    }
    # Explicit CLI selections take priority over conflicting stored GUI defaults.
    if 'compliant' in explicit_fields and values.get('compliant'):
        values['rename_compliantly'] = False
    elif 'rename_compliantly' in explicit_fields and values.get('rename_compliantly'):
        values['compliant'] = False
    tagging_modes = ('tag_during_inventory', 'tag_copy_during_inventory', 'tag_copy_and_delete_enabled')
    explicit_tagging = [field for field in tagging_modes if field in explicit_fields and values.get(field)]
    if len(explicit_tagging) == 1:
        for field in tagging_modes:
            if field != explicit_tagging[0]:
                values[field] = False
    return values


def _parse_gui_command_line(argv=None):
    """Parse GUI launcher arguments. --myTLO is accepted but intentionally not shown in the GUI."""
    argv_list = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(
        prog="tlo-main",
        description="Launch the TLO Main GUI.",
        add_help=True,
    )
    parser.add_argument("--TLOHome", "--tlo-home", dest="TLOHome", default="", help="TLOHome directory. Defaults from the TLOHome environment variable when present.")
    parser.add_argument("--myTLO", dest="myTLO", default="", help=argparse.SUPPRESS)
    parser.add_argument("--/slam", dest="search_path_slam_override", default="", help="Artist override paired with --search-path.")
    parser.add_argument("--/copy", dest="search_path_copy_override", default="", help="Per-search-path Tag Copy destination. Only valid with --search-path.")
    parser.add_argument("--/copy-delete", dest="search_path_copy_delete_override", default="", help="Per-search-path Tag Copy and Delete destination. Only valid with --search-path.")
    parser.add_argument("--debug", dest="debug", nargs="?", const=True, default=False, type=parse_bool, metavar="BOOL", help="Command-line only. Enable debug output; optional BOOL accepts true/false, yes/no, y/n, 1/0. This is the only toggle that accepts an optional BOOL for backwards compatibility.")
    add_options_to_parser(parser, fields=(
        "search_path_override",
        "silent",
        "compliant",
        "compliant_artist_mode",
        "as_is_artist_name",
        "proper_grammar",
        "deep_audio_check",
        "tag_during_inventory",
        "tag_copy_during_inventory",
        "tag_copy_destination",
        "tag_copy_and_delete_enabled",
        "tag_copy_and_delete_path",
        "rename_compliantly",
        "add_identified_events",
        "convert_shn",
        "artist_in_album",
        "delete_extra_tags",
        "etree_lookup",
        "setlistfm_lookup",
        "setlistfm_upgrade",
        "thorough_setlist_matching",
        "corrupt_files",
        "corrupt_folders",
        "corrupt_folder_threshold",
        "performance_mode",
        "max_workers",
        "current_storage_volume",
    ))
    args = parser.parse_args(argv_list)
    args._explicit_preferences_fields = frozenset(
        option.config_field for option in OPTIONS_BY_FIELD.values()
        if (option.flag in argv_list or any(token.startswith(option.flag + '=') for token in argv_list)
            or (option.config_field == 'tag_copy_and_delete_path' and any(
                token == '--tag-move-to' or token.startswith('--tag-move-to=') for token in argv_list)))
    )
    if getattr(args, "search_path_slam_override", "") and not getattr(args, "search_path_override", ""):
        parser.error("--/slam is only valid with --search-path")
    if getattr(args, "search_path_copy_override", "") and not getattr(args, "search_path_override", ""):
        parser.error("--/copy is only valid with --search-path")
    if getattr(args, "search_path_copy_delete_override", "") and not getattr(args, "search_path_override", ""):
        parser.error("--/copy-delete is only valid with --search-path")
    if getattr(args, "search_path_copy_override", "") and getattr(args, "search_path_copy_delete_override", ""):
        parser.error("--/copy and --/copy-delete are mutually exclusive for a single --search-path")
    if hasattr(args, "max_workers") and int(getattr(args, "max_workers", 0) or 0) < 0:
        parser.error("--max-workers must be an integer >= 0")
    try:
        apply_lookup_dependency(vars(args), mode="strict")
        validate_compliant_rename_exclusivity(vars(args))
        validate_corruption_policy(vars(args), require_explicit_threshold=True)
    except ValueError as exc:
        parser.error(str(exc))
    legacy_artist_mode = str(getattr(args, "compliant_artist_mode", "") or "").strip().lower().replace("_", "-")
    if legacy_artist_mode:
        args.as_is_artist_name = legacy_artist_mode in {"as-is", "asis", "as is", "raw"}
    if str(getattr(args, "tag_copy_and_delete_path", "") or "").strip():
        args.tag_copy_and_delete_enabled = True
    cli_modes = [mode for mode in (
        'tag_during_inventory', 'tag_copy_during_inventory', 'tag_copy_and_delete_enabled'
    ) if mode in args._explicit_preferences_fields and bool(getattr(args, mode, False))]
    if args.tag_copy_and_delete_enabled and 'tag_copy_and_delete_enabled' not in cli_modes:
        cli_modes.append('tag_copy_and_delete_enabled')
    if len(cli_modes) > 1:
        parser.error('Tagging modes are mutually exclusive; conflicting command-line options: ' + ', '.join(cli_modes))
    return args

def _backup_alert_message(script_path: str) -> str:
    name = os.path.basename(str(script_path or "")) or "deleteReplacedFolders/deleteBackupFolders script"
    return f"TLOHome/{name} already exists. Continue or abort?"


class App:
    def __init__(self, root, cli_args=None):
        self.root = root
        install_global_ctrl_a(self.root)
        self.cli_args = cli_args or _parse_gui_command_line([])
        self.preferences = tlo_preferences.parse_text(tlo_preferences.default_text())
        self._preferences_home = None
        self._preferences_error = None
        try:
            home = resolve_inventory_tlo_home(
                tlo_home=(getattr(self.cli_args, 'TLOHome', '') or '').strip(),
                my_tlo=(getattr(self.cli_args, 'myTLO', '') or '').strip(),
                error_type=ValueError,
            )
            self._preferences_home = home
            self.preferences = tlo_preferences.load(
                home, initial_auto_update=bool(is_auto_update_enabled(home)))
        except (OSError, ValueError) as exc:
            self._preferences_error = str(exc)
        self._preferences_explicit = getattr(self.cli_args, '_explicit_preferences_fields', None)
        if self._preferences_explicit is None:
            self._preferences_explicit = frozenset(
                option.config_field for option in OPTIONS_BY_FIELD.values()
                if hasattr(self.cli_args, option.config_field)
                and getattr(self.cli_args, option.config_field) != option.default
            )
        self.root.title(WINDOW_TITLE)
        self.queue = queue.Queue()
        self.worker = None
        self.current_config = None
        self.full_inventory_active = False
        self.tag_active = False
        self.reverse_active = False
        self.active_main_operation = ""
        self.inventory_monitor = None
        self.inventory_issues = []
        self._inventory_exit_code = None
        self._form_valid = True
        self._validation_after_id = None
        self.active_updater_window = None
        self.active_manual_updates_window = None
        self.tag_button = None
        self.add_shows_button = None
        self.inventory_button = None
        self.research_button = None
        self.manual_tweaks_button = None
        self.copy_requests_button = None
        self.active_copy_requests_window = None
        self.active_redundancy_window = None
        self.pause_button = None
        self.resume_button = None
        self.progress_bar = None
        self.hamburger_button = None
        self.hamburger_menu = None
        self.donate_menu = None
        self.venmo_menu = None
        self.check_menu = None
        self.help_menu = None
        self.auto_update_var = tk.BooleanVar(value=False)
        self._update_check_thread = None
        self._previous_sigint_handler = None
        self._tag_copy_destination = os.path.normpath(
            normalize_platform_input_path(str(getattr(self.cli_args, "tag_copy_destination", "") or "").strip())
        ) if str(getattr(self.cli_args, "tag_copy_destination", "") or "").strip() else ""
        self._tag_copy_delete_destination = os.path.normpath(
            normalize_platform_input_path(str(getattr(self.cli_args, "tag_copy_and_delete_path", "") or "").strip())
        ) if str(getattr(self.cli_args, "tag_copy_and_delete_path", "") or "").strip() else ""
        self._build()
        if self._preferences_error and self._preferences_home is not None:
            self.root.after_idle(lambda: messagebox.showwarning(
                'TLO Preferences', 'Preferences could not be loaded; startup defaults are being used.\n' + self._preferences_error,
                parent=self.root))
        self.root.protocol("WM_DELETE_WINDOW", self._on_quit)
        self._install_sigint_handler()
        self.root.after(100, self._drain)
        self.root.after(250, self._refresh_inline_validation)
        self.root.after(1000, self._refresh_elapsed_display)

    def _show_main_window(self):
        """Map and stabilize the main window before applying first-open fit.

        Build 499 deliberately fits *after* the Tk root has been mapped.  Some
        Linux/X11/Wayland window managers do not reliably honor geometry that
        is calculated while the root is still withdrawn, which can leave the
        application present in a task switcher without a usable visible main
        window.  Mapping first is harmless on Windows and gives the Linux
        window manager a real client to place before TLO constrains its size.
        """
        try:
            self.root.state("normal")
        except (AttributeError, tk.TclError):
            pass
        try:
            self.root.deiconify()
            self.root.update_idletasks()
        except tk.TclError:
            return
        self._fit_initial_window_to_screen()
        try:
            self.root.lift()
        except tk.TclError:
            pass
        try:
            self.root.after_idle(self._stabilize_main_window)
        except tk.TclError:
            pass

    def _stabilize_main_window(self):
        """Repeat mapping/fit once Tk and the desktop window manager are idle."""
        try:
            state = str(self.root.state() or "").strip().lower()
            if state in {"withdrawn", "iconic"}:
                try:
                    self.root.state("normal")
                except tk.TclError:
                    self.root.deiconify()
            self.root.update_idletasks()
            self._fit_initial_window_to_screen()
            self.root.lift()
        except tk.TclError:
            pass

    def _configure_gui_fonts(self):
        base_font = tkfont.nametofont("TkDefaultFont")
        try:
            target_size = int(base_font.cget("size")) + 2
        except Exception:
            target_size = 12
        if not hasattr(self, '_base_gui_font_size'):
            self._base_gui_font_size = target_size
        pref = self.preferences['main']
        target_size = pref['font_size'] or self._base_gui_font_size
        family = tlo_preferences.resolve_font_family(
            pref['font_family'], tkfont.families(self.root))
        self.gui_font_size = target_size
        for font_name in (
            "TkDefaultFont",
            "TkTextFont",
            "TkFixedFont",
            "TkMenuFont",
            "TkHeadingFont",
            "TkCaptionFont",
            "TkSmallCaptionFont",
            "TkIconFont",
            "TkTooltipFont",
        ):
            try:
                setting = {'size': (pref['fixed_font_size'] or target_size) if font_name == 'TkFixedFont' else (pref['heading_font_size'] or target_size) if font_name == 'TkHeadingFont' else target_size}
                if family != 'system' and font_name != 'TkFixedFont':
                    setting['family'] = family
                tkfont.nametofont(font_name).configure(**setting)
            except tk.TclError:
                pass
        style = ttk.Style(self.root)
        configure_centered_ttk_button_text(style)
        for style_name in (
            "TLabel",
            "TButton",
            "TEntry",
            "TCombobox",
            "TCheckbutton",
            "TFrame",
        ):
            try:
                style.configure(style_name, font=("", target_size))
            except tk.TclError:
                pass
        style.configure(
            "Large.TCheckbutton",
            font=("", target_size),
            padding=(2, 4, 10, 4),
            indicatorsize=target_size + 4,
        )
        font_kwargs = {'family': family} if family != 'system' else {}
        self.main_font = tkfont.Font(size=target_size, weight="bold", **font_kwargs)
        self.title_font = tkfont.Font(size=pref['heading_font_size'] or target_size, weight="bold", **font_kwargs)
        try:
            style.configure("Main.TLabel", font=self.main_font)
            style.configure("Main.TButton", font=self.main_font, padding=(8, 7), anchor="center", justify="center")
            style.configure("Main.Compact.TButton", font=self.main_font, padding=(3, 7), anchor="center", justify="center")
            style.configure("Main.TEntry", font=self.main_font)
            style.configure("Main.TCombobox", font=self.main_font)
            for checkbox_style in ("Main.Large.TCheckbutton", "Main.Multiline.TCheckbutton"):
                style.configure(
                    checkbox_style,
                    font=self.main_font,
                    padding=(1, 0, 3, 0),
                    indicatorsize=target_size + 4,
                    anchor="nw",
                    justify="left",
                )
            # Build 463: center the indicator vertically beside one-line labels so
            # the label and checkbox sit on the same visual line. Wrapped labels
            # keep their indicator aligned with the first line instead of centering
            # the box between both lines.
            style.layout(
                "Main.Large.TCheckbutton",
                [
                    (
                        "Checkbutton.padding",
                        {
                            "sticky": "nswe",
                            "children": [
                                ("Checkbutton.indicator", {"side": "left", "sticky": ""}),
                                (
                                    "Checkbutton.focus",
                                    {
                                        "side": "left",
                                        "sticky": "w",
                                        "children": [("Checkbutton.label", {"sticky": "nswe"})],
                                    },
                                ),
                            ],
                        },
                    )
                ],
            )
            style.layout(
                "Main.Multiline.TCheckbutton",
                [
                    (
                        "Checkbutton.padding",
                        {
                            "sticky": "nswe",
                            "children": [
                                ("Checkbutton.indicator", {"side": "left", "sticky": "n"}),
                                (
                                    "Checkbutton.focus",
                                    {
                                        "side": "left",
                                        "sticky": "w",
                                        "children": [("Checkbutton.label", {"sticky": "nswe"})],
                                    },
                                ),
                            ],
                        },
                    )
                ],
            )
        except tk.TclError:
            pass

    def _fit_initial_window_to_screen(self):
        """Size the first visible main window so it fits inside the current screen."""
        self.root.update_idletasks()
        requested_width = max(1, int(self.root.winfo_reqwidth()))
        requested_height = max(1, int(self.root.winfo_reqheight()))
        screen_width = max(1, int(self.root.winfo_screenwidth()))
        screen_height = max(1, int(self.root.winfo_screenheight()))

        width, height = bounded_initial_window_size(
            requested_width, requested_height, screen_width, screen_height
        )

        if width != requested_width or height != requested_height:
            x = max(0, (screen_width - width) // 2)
            y = max(0, (screen_height - height) // 2)
            self.root.geometry(f"{width}x{height}+{x}+{y}")

    def _build(self):
        self._configure_gui_fonts()
        frm = ttk.Frame(self.root, padding=8)
        frm.grid(sticky="nsew")
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(0, weight=1)
        frm.columnconfigure(0, weight=0)
        frm.columnconfigure(1, weight=1)
        frm.columnconfigure(2, weight=1)

        pref = self.preferences['main']
        explicit = self._preferences_explicit
        performance_mode_default = (
            getattr(self.cli_args, 'performance_mode', 'balanced')
            if 'performance_mode' in explicit
            else pref['performance_mode']
        ).strip().lower()
        cli_max_workers = int(
            getattr(self.cli_args, 'max_workers', 0) if 'max_workers' in explicit
            else pref['max_workers']
        )
        cli_max_workers_supplied = True
        initial_max_workers = (
            cli_max_workers
            if cli_max_workers_supplied and cli_max_workers > 0
            else _default_max_workers_for_mode(performance_mode_default)
        )
        self._max_workers_auto_default = False
        self._setting_max_workers_programmatically = False
        cli_corrupt_files = parse_corrupt_file_policy(
            getattr(self.cli_args, 'corrupt_files', 'keep') if 'corrupt_files' in explicit else pref['corrupt_files'])
        cli_corrupt_folders = parse_corrupt_folder_policy(
            getattr(self.cli_args, 'corrupt_folders', 'never') if 'corrupt_folders' in explicit else pref['corrupt_folders'])
        cli_corrupt_threshold = parse_percent_0_100(
            getattr(self.cli_args, 'corrupt_folder_threshold', 100)
            if 'corrupt_folder_threshold' in explicit else pref['corrupt_folder_threshold'])
        defaults = {
            "search_path_override": (
                (getattr(self.cli_args, 'search_path_override', '') or '')
                if 'search_path_override' in explicit else '').strip(),
            "search_path_slam_override": (getattr(self.cli_args, "search_path_slam_override", "") or "").strip(),
            "performance_mode": performance_mode_default,
            "max_workers": str(initial_max_workers),
            "corrupt_files": CORRUPT_FILE_GUI_VALUES[cli_corrupt_files],
            "corrupt_folders": CORRUPT_FOLDER_GUI_VALUES[cli_corrupt_folders],
            "corrupt_folder_threshold": str(cli_corrupt_threshold),
        }
        self.vars = {key: tk.StringVar(value=value) for key, value in defaults.items()}
        self.option_status_var = tk.StringVar(value="")
        self.progress_stage_var = tk.StringVar(value="Ready")
        self.progress_item_var = tk.StringVar(value="")
        self.progress_counts_var = tk.StringVar(value="")
        self.progress_elapsed_var = tk.StringVar(value="Elapsed: 0:00")
        self.vars["max_workers"].trace_add("write", self._mark_max_workers_manual)
        for validation_field in ("search_path_override", "max_workers", "corrupt_folder_threshold"):
            self.vars[validation_field].trace_add("write", self._schedule_inline_validation)
        self.vars["corrupt_files"].trace_add("write", self._corruption_file_policy_changed)
        self.vars["corrupt_folders"].trace_add("write", self._corruption_folder_policy_changed)

        row = 0
        try:
            tlohome_display = self._resolve_gui_tlo_home(error_type=ValueError)
        except Exception:
            tlohome_display = self._cli_my_tlo_value() or self._cli_tlo_home_value() or os.environ.get("TLOHome", "") or "(not set)"

        header_frame = ttk.Frame(frm)
        header_frame.grid(row=row, column=0, columnspan=3, sticky="ew", padx=(4, 4), pady=(0, 1))
        header_frame.columnconfigure(0, weight=1)
        ttk.Label(header_frame, text="Traders Little Organizer™ Main", font=self.title_font).grid(
            row=0, column=0, sticky="w", padx=(0, 6), pady=0
        )
        ttk.Label(header_frame, text=f"TLOHome: {tlohome_display}", style="Main.TLabel").grid(
            row=0, column=1, sticky="e", padx=(6, 4), pady=0
        )
        self.hamburger_button = ttk.Menubutton(
            header_frame,
            text="☰",
            style="Main.Compact.TButton",
        )
        self.hamburger_menu = tk.Menu(self.hamburger_button, tearoff=False)
        self.donate_menu = tk.Menu(self.hamburger_menu, tearoff=False)
        self.donate_menu.add_command(label="Venmo", command=lambda: self._run_after_menu_closes(
            lambda: self._show_donation_details("Venmo", "@James-Scarano-3")))
        self.donate_menu.add_command(label="Check", command=lambda: self._run_after_menu_closes(
            lambda: self._show_donation_details("Check", "James Scarano\n49 Majestic Ave.\nNashua, NH 03063")))
        self.help_menu = tk.Menu(self.hamburger_menu, tearoff=False)
        self.help_menu.add_command(label="About", command=self._show_about_from_menu)
        self.help_menu.add_command(label="FAQ", command=self._show_faq_from_menu)
        self.hamburger_menu.add_command(label="Check for updates", command=self._check_for_updates_from_menu)
        self.hamburger_menu.add_checkbutton(label="Auto Update", variable=self.auto_update_var, command=self._toggle_auto_update_from_menu)
        self.hamburger_menu.add_command(
            label="Open TLO Folder",
            command=lambda: self._run_after_menu_closes(self._open_tlo_home_folder),
        )
        self.hamburger_menu.add_command(
            label="Edit Preferences",
            command=lambda: self._run_after_menu_closes(self._edit_preferences),
        )
        self.hamburger_menu.add_command(
            label="Copy Requests",
            command=lambda: self._run_after_menu_closes(self._open_copy_requests),
        )
        self.hamburger_menu.add_command(
            label="Redundancy Groups",
            command=lambda: self._run_after_menu_closes(self._open_redundancy_groups),
        )
        self.search_menu = tk.Menu(self.hamburger_menu, tearoff=False)
        for label, database in (("Inventory", "Inventory"), ("Artist DB", "Artist"), ("City DB", "City"), ("Venue DB", "Venue")):
            self.search_menu.add_command(label=label, command=lambda db=database:
                self._run_after_menu_closes(lambda: self._open_search(db)))
        self.hamburger_menu.add_cascade(label="Search", menu=self.search_menu)
        self.hamburger_menu.add_command(
            label="Manage Storage Identities",
            command=lambda: self._run_after_menu_closes(self._open_storage_identities),
        )
        self.hamburger_menu.add_command(
            label="Reverse", command=lambda: self._run_after_menu_closes(self._open_reverse),
        )
        self.hamburger_menu.add_cascade(label="Donate", menu=self.donate_menu)
        self.hamburger_menu.add_separator()
        self.hamburger_menu.add_cascade(label="Help", menu=self.help_menu)
        self.hamburger_button.configure(menu=self.hamburger_menu)
        self.hamburger_button.grid(row=0, column=2, sticky="e", padx=0, pady=0)
        row += 1

        ttk.Label(
            frm,
            text="Path(s)",
            justify="left",
            style="Main.TLabel",
        ).grid(row=row, column=0, sticky="w", padx=(4, 6), pady=0)
        self.search_path_entry = ttk.Entry(frm, textvariable=self.vars["search_path_override"], width=66, style="Main.TEntry")
        self.search_path_entry.grid(
            row=row, column=1, columnspan=2, sticky="ew", padx=(6, 4), pady=0
        )
        self.search_path_drop_status = self._enable_search_path_drag_drop()
        row += 1

        options_frame = ttk.Frame(frm)
        options_frame.grid(
            row=row, column=0, columnspan=3, sticky="ew", padx=(4, 4), pady=0
        )
        options_frame.columnconfigure(0, weight=0)
        options_frame.columnconfigure(1, weight=1)

        performance_frame = ttk.Frame(options_frame)
        performance_frame.grid(row=0, column=0, sticky="nw", padx=(0, 8), pady=0)
        ttk.Label(performance_frame, text="Performance Mode", style="Main.TLabel").grid(
            row=0, column=0, sticky="w", padx=(0, 6), pady=(0, 1)
        )
        self.performance_combo = ttk.Combobox(
            performance_frame,
            textvariable=self.vars["performance_mode"],
            values=("gentle", "balanced", "fast", "extreme"),
            state="readonly",
            width=10,
            style="Main.TCombobox",
        )
        self.performance_combo.grid(row=0, column=1, sticky="w", padx=(0, 4), pady=(0, 1))
        self.performance_combo.bind("<<ComboboxSelected>>", self._sync_max_workers_to_performance_mode)

        ttk.Label(performance_frame, text="Max Workers", style="Main.TLabel").grid(
            row=1, column=0, sticky="w", padx=(0, 6), pady=0
        )
        ttk.Entry(
            performance_frame, textvariable=self.vars["max_workers"], width=12, style="Main.TEntry"
        ).grid(row=1, column=1, sticky="w", padx=(0, 4), pady=0)

        self.bool_vars = {
            field: tk.BooleanVar(value=value)
            for field, value in _initial_checkbox_values(
                self.cli_args, pref, explicit).items()
        }
        self.dry_run_var = tk.BooleanVar(value=pref['dry_run'])
        checkbox_frame = ttk.Frame(options_frame)
        checkbox_frame.grid(
            row=0,
            column=1,
            sticky="nw",
            padx=(0, 0),
            pady=(0, 0),
        )
        checkbox_frame.columnconfigure(0, weight=0)
        checkbox_frame.columnconfigure(1, weight=0)
        checkbox_frame.columnconfigure(2, weight=0)
        checkbox_frame.columnconfigure(3, weight=0)
        # All checkbox rows have the same pitch; wrapped labels use otherwise
        # vacant cells in their own columns instead of stretching a shared row.
        for checkbox_row in range(1 + max(option.gui_row for option in GUI_CHECKBOX_OPTIONS)):
            checkbox_frame.rowconfigure(checkbox_row, weight=0, uniform="main_checkbox_rows")
        self.checkbox_widgets = {}
        for option in GUI_CHECKBOX_OPTIONS:
            checkbox_command = None
            if option.config_field in {"tag_during_inventory", "tag_copy_during_inventory", "tag_copy_and_delete_enabled"}:
                checkbox_command = (lambda field=option.config_field: self._tag_mode_clicked(field))
            elif option.config_field in {"compliant", "rename_compliantly"}:
                checkbox_command = (lambda field=option.config_field: self._compliant_rename_clicked(field))
            if option.config_field == "thorough_setlist_matching":
                checkbox_text = "Thorough Setlist\nMatching"
            elif option.config_field == "tag_copy_and_delete_enabled":
                checkbox_text = "Tag Copy/Delete\nOriginal"
            elif option.config_field == "delete_extra_tags":
                checkbox_text = "Delete Extra\nTags"
            else:
                checkbox_text = option.gui_label
            checkbox_style = (
                "Main.Multiline.TCheckbutton" if "\n" in checkbox_text else "Main.Large.TCheckbutton"
            )
            checkbox = ttk.Checkbutton(
                checkbox_frame,
                text=checkbox_text,
                variable=self.bool_vars[option.config_field],
                command=checkbox_command,
                style=checkbox_style,
            )
            grid_options = {
                "row": option.gui_row,
                "column": option.gui_col,
                "sticky": "nw",
                "padx": (0, 1 if option.gui_col in (0, 1, 2) else 0),
                "pady": (0, 0),
            }
            # These wrapped labels have no checkbox directly beneath them in
            # their columns. Span two compact rows, leaving adjacent one-line
            # checkboxes evenly spaced and the next group immediately below.
            if option.config_field in {
                "tag_copy_and_delete_enabled", "thorough_setlist_matching", "delete_extra_tags",
            }:
                grid_options["rowspan"] = 2
            checkbox.grid(**grid_options)
            self.checkbox_widgets[option.config_field] = checkbox
        self.dry_run_checkbox = ttk.Checkbutton(
            checkbox_frame,
            text="Dry Run",
            variable=self.dry_run_var,
            style="Main.Large.TCheckbutton",
        )
        self.dry_run_checkbox.grid(row=2, column=3, sticky="nw", padx=(0, 0), pady=(0, 0))
        row += 1

        corruption_frame = ttk.LabelFrame(frm, text="Corruption Handling", padding=(4, 1))
        corruption_frame.grid(row=row, column=0, columnspan=3, sticky="ew", padx=4, pady=(0, 1))

        # Build 453: one fully horizontal label/control strip beneath the checkboxes.
        ttk.Label(corruption_frame, text="Corrupt files", style="Main.TLabel").grid(
            row=0, column=0, sticky="w", padx=(0, 4), pady=0
        )
        self.corrupt_files_combo = ttk.Combobox(
            corruption_frame,
            textvariable=self.vars["corrupt_files"],
            values=tuple(CORRUPT_FILE_GUI_VALUES.values()),
            state="readonly",
            width=18,
            style="Main.TCombobox",
        )
        self.corrupt_files_combo.grid(row=0, column=1, sticky="w", padx=(0, 12), pady=0)

        ttk.Label(corruption_frame, text="Folder removal", style="Main.TLabel").grid(
            row=0, column=2, sticky="w", padx=(0, 4), pady=0
        )
        self.corrupt_folders_combo = ttk.Combobox(
            corruption_frame,
            textvariable=self.vars["corrupt_folders"],
            values=tuple(CORRUPT_FOLDER_GUI_VALUES.values()),
            state="readonly",
            width=15,
            style="Main.TCombobox",
        )
        self.corrupt_folders_combo.grid(row=0, column=3, sticky="w", padx=(0, 12), pady=0)

        ttk.Label(corruption_frame, text="Folder corruption threshold", style="Main.TLabel").grid(
            row=0, column=4, sticky="w", padx=(0, 4), pady=0
        )
        threshold_value_frame = ttk.Frame(corruption_frame)
        threshold_value_frame.grid(row=0, column=5, sticky="w", pady=0)
        self.corruption_threshold_entry = ttk.Entry(
            threshold_value_frame, textvariable=self.vars["corrupt_folder_threshold"], width=5, style="Main.TEntry"
        )
        self.corruption_threshold_entry.grid(row=0, column=0, sticky="w")
        ttk.Label(threshold_value_frame, text="%", style="Main.TLabel").grid(
            row=0, column=1, sticky="w", padx=(1, 0)
        )
        self._sync_corruption_threshold_state()
        row += 1

        self._lookup_dependency_syncing = False
        self.bool_vars["setlistfm_lookup"].trace_add("write", self._reapply_lookup_dependency)
        self.bool_vars["etree_lookup"].trace_add("write", self._reapply_lookup_dependency)
        self._apply_setlistfm_key_availability()
        self._tag_mode_syncing = False
        self._compliant_rename_syncing = False
        for option_var in self.bool_vars.values():
            option_var.trace_add("write", self._schedule_inline_validation)
        self._reapply_lookup_dependency()
        self._reapply_tag_mode_exclusivity()
        self._reapply_compliant_rename_exclusivity()
        self.option_status_label = ttk.Label(frm, textvariable=self.option_status_var, justify="left", wraplength=1000)
        self.option_status_label.grid(row=row, column=0, columnspan=3, sticky="w", padx=6, pady=(0, 4))
        self.option_status_label.grid_remove()
        row += 1

        button_frame = ttk.Frame(frm)
        button_frame.grid(row=row, column=0, columnspan=3, sticky="ew", pady=6)
        button_frame.columnconfigure(0, weight=1)
        button_frame.columnconfigure(1, weight=1)
        button_frame.columnconfigure(2, weight=1)

        main_button_style = "Main.Compact.TButton"
        left_button_group = ttk.Frame(button_frame)
        left_button_group.grid(row=0, column=0, sticky="w")
        self.tag_button = ttk.Button(
            left_button_group,
            text="Tag",
            command=self._start_tagging_from_main,
            style=main_button_style,
        )
        self.tag_button.grid(row=0, column=0, padx=4, sticky="nsw")
        self.add_shows_button = ttk.Button(
            left_button_group,
            text="Add New\nShows",
            command=self._open_add_to_inventory,
            style=main_button_style,
        )
        self.add_shows_button.grid(row=0, column=1, padx=4, sticky="nsw")
        self.research_button = ttk.Button(
            left_button_group,
            text="Research",
            command=self._open_research,
            style=main_button_style,
        )
        self.research_button.grid(row=0, column=2, padx=4, sticky="nsw")
        self.manual_tweaks_button = ttk.Button(
            left_button_group,
            text="Manual\nTweaks",
            command=self._open_manual_updates,
            style=main_button_style,
        )
        self.manual_tweaks_button.grid(row=0, column=3, padx=4, sticky="nsw")
        ttk.Button(
            button_frame,
            text="Quit",
            command=self._on_quit,
            style=main_button_style,
        ).grid(row=0, column=1, padx=4, sticky="ns")

        inventory_group = ttk.Frame(button_frame)
        inventory_group.grid(row=0, column=2, sticky="e")
        self.inventory_button = ttk.Button(
            inventory_group,
            text="Inventory\n(full)",
            command=self._start,
            style=main_button_style,
        )
        self.inventory_button.grid(row=0, column=0, padx=4, sticky="ns")
        self.pause_button = ttk.Button(
            inventory_group,
            text="Pause",
            command=self._pause_inventory,
            style=main_button_style,
        )
        self.pause_button.grid(row=0, column=1, padx=4, sticky="ns")
        self.resume_button = ttk.Button(
            inventory_group,
            text="Resume",
            command=self._resume_inventory,
            style=main_button_style,
        )
        self.resume_button.grid(row=0, column=2, padx=4, sticky="ns")
        row += 1

        progress_frame = ttk.LabelFrame(frm, text="Current Operation", padding=6)
        progress_frame.grid(row=row, column=0, columnspan=3, sticky="ew", padx=4, pady=(2, 6))
        progress_frame.columnconfigure(1, weight=1)
        ttk.Label(progress_frame, textvariable=self.progress_stage_var).grid(row=0, column=0, sticky="w", padx=(0, 12))
        ttk.Label(progress_frame, textvariable=self.progress_item_var, wraplength=720).grid(row=0, column=1, sticky="w")
        ttk.Label(progress_frame, textvariable=self.progress_elapsed_var).grid(row=0, column=2, sticky="e", padx=(12, 0))
        ttk.Label(progress_frame, textvariable=self.progress_counts_var).grid(row=1, column=0, columnspan=3, sticky="w", pady=(3, 0))
        self.progress_bar = ttk.Progressbar(progress_frame, mode="indeterminate")
        self.progress_bar.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(5, 0))
        row += 1

        output_frame = ttk.Frame(frm)
        output_frame.grid(row=row, column=0, columnspan=3, sticky="nsew")
        output_frame.columnconfigure(0, weight=1)
        output_frame.rowconfigure(0, weight=1)
        self.output = tk.Text(output_frame, width=96, height=21, font=tkfont.nametofont("TkFixedFont"), wrap="none")
        output_vscroll = ttk.Scrollbar(output_frame, orient="vertical", command=self.output.yview)
        output_hscroll = ttk.Scrollbar(output_frame, orient="horizontal", command=self.output.xview)
        self.output.configure(yscrollcommand=output_vscroll.set, xscrollcommand=output_hscroll.set)
        self.output.grid(row=0, column=0, sticky="nsew")
        output_vscroll.grid(row=0, column=1, sticky="ns")
        output_hscroll.grid(row=1, column=0, sticky="ew")
        frm.rowconfigure(row, weight=1)
        self._initialize_update_menu_state()
        self._update_main_action_states()

    def _enable_search_path_drag_drop(self):
        return enable_search_path_folder_drop(
            self.search_path_entry,
            self.vars["search_path_override"],
            on_error=lambda msg: messagebox.showwarning(_dialog_title("tlo-main"), msg, parent=self.root),
        )

    def _corruption_file_policy_changed(self, *_args):
        self._sync_corruption_controls_state()
        self._schedule_inline_validation()

    def _corruption_folder_policy_changed(self, *_args):
        self._sync_corruption_controls_state()
        self._schedule_inline_validation()

    def _sync_corruption_controls_state(self):
        """Keep/report means report only: no corrupt-file or folder removal controls apply."""
        file_policy = CORRUPT_FILE_GUI_TO_POLICY.get(self.vars["corrupt_files"].get(), "keep")
        keep_report = file_policy == "keep"
        folder_combo = getattr(self, "corrupt_folders_combo", None)
        entry = getattr(self, "corruption_threshold_entry", None)
        if keep_report and self.vars["corrupt_folders"].get() != CORRUPT_FOLDER_GUI_VALUES["never"]:
            self.vars["corrupt_folders"].set(CORRUPT_FOLDER_GUI_VALUES["never"])
        policy = CORRUPT_FOLDER_GUI_TO_POLICY.get(self.vars["corrupt_folders"].get(), "never")
        try:
            if folder_combo is not None:
                folder_combo.configure(state=("disabled" if keep_report else "readonly"))
            if entry is not None:
                if keep_report:
                    entry.configure(state="disabled")
                else:
                    entry.configure(state=("normal" if policy == "threshold" else "disabled"))
        except tk.TclError:
            pass

    # Backward-compatible internal name used by older tests/helpers.
    def _sync_corruption_threshold_state(self):
        self._sync_corruption_controls_state()

    def _apply_setlistfm_key_availability(self):
        """Gate setlist.fm controls on the normal key and optional legacy key compatibility."""
        lookup_available = api_key_available()
        upgrade_available = lookup_available and upgrade_api_key_available()

        if not lookup_available and "setlistfm_lookup" in self.bool_vars:
            self.bool_vars["setlistfm_lookup"].set(False)
        if not upgrade_available and "setlistfm_upgrade" in self.bool_vars:
            self.bool_vars["setlistfm_upgrade"].set(False)

        states = {
            "setlistfm_lookup": lookup_available,
            "setlistfm_upgrade": upgrade_available,
        }
        for field, available in states.items():
            widget = getattr(self, "checkbox_widgets", {}).get(field)
            if widget is not None:
                try:
                    widget.configure(state=("normal" if available else "disabled"))
                except tk.TclError:
                    pass
        self._setlistfm_key_available = lookup_available
        self._setlistfm_upgrade_key_available = upgrade_available
        self._setlistfm_upgrade_key_status = upgrade_api_key_status()

    def _schedule_inline_validation(self, *_args):
        try:
            if self._validation_after_id is not None:
                self.root.after_cancel(self._validation_after_id)
            self._validation_after_id = self.root.after(180, self._refresh_inline_validation)
        except tk.TclError:
            pass

    def _refresh_inline_validation(self):
        self._validation_after_id = None
        try:
            tlo_home = self._resolve_gui_tlo_home(error_type=ValueError)
        except Exception as exc:
            tlo_home = self._cli_my_tlo_value() or self._cli_tlo_home_value() or os.environ.get("TLOHome", "")
            search_status = validate_search_path(self.vars["search_path_override"].get(), tlo_home)
            if not tlo_home:
                search_status = type(search_status)("error", str(exc))
        else:
            search_status = validate_search_path(self.vars["search_path_override"].get(), tlo_home)
        max_workers_valid = True
        try:
            max_workers = int((self.vars["max_workers"].get() or "0").strip())
            if max_workers < 0:
                raise ValueError
        except Exception:
            max_workers_valid = False

        corrupt_file_policy = CORRUPT_FILE_GUI_TO_POLICY.get(self.vars["corrupt_files"].get(), "keep")
        corrupt_folder_policy = CORRUPT_FOLDER_GUI_TO_POLICY.get(self.vars["corrupt_folders"].get(), "never")
        if corrupt_file_policy == "keep":
            corrupt_folder_policy = "never"
        corruption_percent_valid = True
        if corrupt_folder_policy == "threshold":
            try:
                parse_percent_0_100(self.vars["corrupt_folder_threshold"].get())
            except Exception:
                corruption_percent_valid = False

        option_messages = []
        upgrade_status = getattr(self, "_setlistfm_upgrade_key_status", upgrade_api_key_status())
        upgrade_gate_message = _setlistfm_upgrade_gate_message(upgrade_status)
        if upgrade_gate_message:
            option_messages.append(upgrade_gate_message)
        if bool(self.bool_vars["tag_copy_during_inventory"].get()):
            option_messages.append("Tag Copy destination will be requested after Inventory is started. When Tag is started, the same destination prompt is used.")
        if bool(self.bool_vars.get("tag_copy_and_delete_enabled", tk.BooleanVar(value=False)).get()):
            option_messages.append(
                "Tag Copy/Delete Original destination will be requested after Inventory is started; Tag uses the same destination prompt and "
                "the original material will be removed after verified transfer."
            )
        if bool(self.bool_vars.get("convert_shn", tk.BooleanVar(value=False)).get()):
            option_messages.append("Verified SHN conversions remove the original SHN source.")
        if bool(self.bool_vars.get("rename_compliantly", tk.BooleanVar(value=False)).get()):
            option_messages.append("Rename Compliantly may rename original folders.")
        thorough_message = _thorough_setlist_info_message(
            thorough=bool(self.bool_vars.get("thorough_setlist_matching", tk.BooleanVar(value=False)).get()),
            etree_enabled=bool(self.bool_vars.get("etree_lookup", tk.BooleanVar(value=False)).get()),
            setlistfm_enabled=bool(self.bool_vars.get("setlistfm_lookup", tk.BooleanVar(value=False)).get()),
            setlistfm_upgrade=bool(self.bool_vars.get("setlistfm_upgrade", tk.BooleanVar(value=False)).get()),
        )
        if thorough_message:
            option_messages.append(thorough_message)

        validation_message = ""
        if not max_workers_valid:
            validation_message = "Max Workers must be an integer of zero or greater."
        elif not corruption_percent_valid:
            validation_message = "Folder corruption threshold must be an integer from 0 through 100 when Folder removal is At threshold."

        if validation_message:
            status_message = "Error: " + validation_message
        elif option_messages:
            status_message = "Info: " + " ".join(option_messages)
        else:
            status_message = ""
        self.option_status_var.set(status_message)
        status_label = getattr(self, "option_status_label", None)
        if status_label is not None:
            try:
                if status_message:
                    status_label.grid()
                else:
                    status_label.grid_remove()
            except tk.TclError:
                pass
        self._form_valid = bool(search_status.valid and max_workers_valid)
        self._form_valid = bool(self._form_valid and corruption_percent_valid)
        self._update_main_action_states()

    def _refresh_elapsed_display(self):
        monitor = getattr(self, "inventory_monitor", None)
        if monitor is not None and self._inventory_is_running():
            monitor.snapshot.elapsed_seconds = time.monotonic() - monitor.started
            self.progress_elapsed_var.set(f"Elapsed: {format_elapsed(monitor.snapshot.elapsed_seconds)}")
        try:
            self.root.after(1000, self._refresh_elapsed_display)
        except tk.TclError:
            pass

    def _update_progress_display(self):
        monitor = getattr(self, "inventory_monitor", None)
        if monitor is None:
            self.progress_stage_var.set("Ready")
            self.progress_item_var.set("")
            self.progress_counts_var.set("")
            self.progress_elapsed_var.set("Elapsed: 0:00")
            return
        snap = monitor.snapshot
        self.progress_stage_var.set(snap.stage)
        self.progress_item_var.set(snap.current_item)
        self.progress_elapsed_var.set(f"Elapsed: {format_elapsed(snap.elapsed_seconds)}")
        if str(getattr(monitor, "operation", "")).casefold().startswith("tag"):
            self.progress_counts_var.set(
                f"Folders {snap.folders} | Tagged files {snap.tagged_files} | "
                f"Skipped {snap.skipped_folders} | Warnings {snap.warnings} | Errors {snap.errors}"
            )
        else:
            self.progress_counts_var.set(
                f"Paths {snap.roots_completed}/{snap.roots_total or '?'} | "
                f"Music folders {snap.directories} | Shows {snap.show_groups} | "
                f"Warnings {snap.warnings} | Errors {snap.errors}"
            )

    def _review_inventory_operation(self, config, *, dry_run=False):
        lines = operation_review_lines(
            config,
            operation="Full Inventory",
            dry_run=dry_run,
            main_checkbox_source=self._current_main_checkbox_values(),
        )
        return _show_operation_review_and_log(
            self.root,
            config=config,
            action="Full Inventory Dry Run" if dry_run else "Full Inventory",
            title="Review Full Inventory Dry Run" if dry_run else "Review Full Inventory",
            lines=lines,
        )

    def _run_after_menu_closes(self, callback):
        """Run a hamburger-menu action after Tk has dismissed the posted menu."""
        try:
            self.root.after_idle(callback)
        except tk.TclError:
            callback()

    def _open_search(self, database):
        """Open the requested independent search GUI with the current clipboard."""
        try:
            home = self._resolve_gui_tlo_home(error_type=ValueError)
            try:
                term = self.root.clipboard_get().strip()
            except tk.TclError:
                term = ""
            name = "tlo-search" if database == "Inventory" else "searchAuxDBs"
            if getattr(sys, "frozen", False):
                executable = os.path.abspath(sys.executable)
                folder = os.path.dirname(executable)
                # macOS .app/Contents/MacOS -> portable sibling executable.
                if sys.platform == "darwin" and folder.endswith(os.path.join("Contents", "MacOS")):
                    folder = os.path.dirname(os.path.dirname(os.path.dirname(folder)))
                target = os.path.join(folder, name + (".exe" if sys.platform == "win32" else ""))
                command = [target]
            else:
                command = [sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), name + ".py")]
            command += ["--TLOHome", str(home)]
            if database == "Inventory":
                command += ["--find", term]
            else:
                command += ["--database", database, "--find=" + term]
            env = dict(os.environ)
            if getattr(sys, "frozen", False):
                env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
            subprocess.Popen(command, shell=False, env=env)
        except (OSError, ValueError) as exc:
            messagebox.showerror("TLO Search", str(exc), parent=self.root)

    def _show_donation_details(self, method, details):
        dialog = tk.Toplevel(self.root)
        dialog.title(f"Donate by {method}")
        dialog.transient(self.root)
        install_window_icon(dialog, "main")
        text = tk.Text(dialog, height=4, width=44, wrap="word", padx=12, pady=10)
        text.insert("1.0", details)
        text.configure(state="disabled")
        text.pack(fill="both", expand=True, padx=10, pady=10)
        def copy_details():
            dialog.clipboard_clear()
            dialog.clipboard_append(details)
        ttk.Button(dialog, text="Copy Details", command=copy_details).pack(side="left", padx=10, pady=10)
        ttk.Button(dialog, text="Close", command=dialog.destroy).pack(side="right", padx=10, pady=10)

    def _open_storage_identities(self):
        if (self._main_operation_is_running() or self._worker_is_alive()
                or self._updater_is_open() or self._manual_updates_is_open()
                or self._copy_requests_is_open() or self._redundancy_groups_is_open()):
            messagebox.showwarning("Storage Identities", "Finish the active operation and close other operation windows first.", parent=self.root)
            return
        try:
            from tlo_storage_gui import manage_storage_identities
            manage_storage_identities(self.root, self._resolve_gui_tlo_home(error_type=ValueError))
        except (OSError, RuntimeError, ValueError) as exc:
            messagebox.showerror("Storage Identities", str(exc), parent=self.root)

    def _confirm_inventory_loss(self, message):
        return self._run_on_gui_thread(lambda: messagebox.askyesno(
            "Significant Inventory Change", message, default=messagebox.NO, parent=self.root))

    def _confirm_legacy_storage(self, message):
        return self._run_on_gui_thread(lambda: messagebox.askyesno(
            "Connect Existing Inventory?", message, default=messagebox.NO, parent=self.root))

    def _open_reverse(self):
        """Reverse logged folder operations only after an affirmative confirmation."""
        if (self._main_operation_is_running() or self._worker_is_alive()
                or self._updater_is_open() or self._manual_updates_is_open()
                or self._copy_requests_is_open() or self._redundancy_groups_is_open()):
            messagebox.showwarning("TLO Reverse", "Finish the active operation and close other operation windows before starting Reverse.", parent=self.root)
            return
        try:
            raw = str(self.vars["search_path_override"].get() or "").strip()
            literal = strip_optional_quotes(raw)
            # Reverse uses one literal path, not the inventory control-file,
            # directive or wildcard grammar. A quoted literal semicolon is OK.
            if (not literal or (";" in literal and not (raw != literal and raw.count('"') == 2))
                    or any(c in literal for c in ("*", "?", "\n", "\r"))
                    or any(token in literal.casefold() for token in ("--/slam", "--/copy"))
                    or literal.lower().endswith(".txt")):
                raise ValueError("Enter one fully qualified folder or containing path in Path(s), without a path list, control file, wildcard or directive.")
            path = normalize_platform_input_path(literal)
            if not os.path.isabs(path) or os.path.isfile(path):
                raise ValueError("Reverse requires one fully qualified folder or containing path.")
            home = self._resolve_gui_tlo_home(error_type=ValueError)
        except (OSError, ValueError) as exc:
            messagebox.showerror("TLO Reverse", str(exc), parent=self.root)
            return

        dry_run = bool(self.dry_run_var.get())
        if dry_run:
            action = "Preview matching logged folder reversals? No folders or audio tags will be changed."
        else:
            action = ("Reverse matching logged folder operations? This may move or rename folders back to their original paths "
                      "or remove a logged Tag Copy after safety checks. Audio tags and the inventory are not restored.")
        if messagebox.askyesno("Confirm Reverse", f"{action}\n\nPath: {path}\nTLOHome: {home}",
                               default=messagebox.NO, parent=self.root) is not True:
            return

        self.reverse_active = True
        self.active_main_operation = "Reverse"
        self.inventory_monitor = None
        self.output.delete("1.0", tk.END)
        self._update_main_action_states()
        self._update_progress_display()
        self.progress_stage_var.set("Reverse preview" if dry_run else "Reversing logged folders")
        self.queue.put(f"Reverse {'preview' if dry_run else 'request'} accepted: {path}\n")
        try:
            _start_activity_indicator(self.progress_bar)
        except tk.TclError:
            pass

        def target():
            result = None
            error = None
            try:
                from tlo_reverse_folders import prepare_reverse_plan, reverse_folder_operations
                # The same lock and reverse engine as the standalone CLI.
                with inventory_operation_lock(home):
                    plan = prepare_reverse_plan(path, tlo_home=home)
                    self.queue.put(f"Selected log: {plan.log_path}\nMatching folder operations: {len(plan.operations)}\n")
                    for op in plan.operations:
                        self.queue.put(f"  {op.operation}: {op.source} -> {op.destination}\n")
                    result = reverse_folder_operations(
                        plan, dry_run=dry_run, emit=lambda line: self.queue.put(line + "\n"),
                        confirm_unrecorded=None if dry_run else lambda message: self._run_on_gui_thread(
                            lambda: messagebox.askyesno("Confirm Unrecorded Storage", message, default=messagebox.NO, parent=self.root)))
            except Exception as exc:  # noqa: BLE001 - GUI worker must report failures and release state
                error = str(exc)
                self.queue.put(f"ERROR: {error}\n")
            finally:
                if not schedule_tk_after(self.root, 0, lambda: self._finish_reverse(result, error, dry_run)):
                    self.reverse_active = False
                    self.active_main_operation = ""
                    self.worker = None

        # Do not abandon an in-progress folder restoration on GUI shutdown.
        self.worker = threading.Thread(target=target, daemon=False)
        try:
            self.worker.start()
        except RuntimeError as exc:
            self._finish_reverse(None, str(exc), dry_run)

    def _finish_reverse(self, result, error, dry_run):
        self.reverse_active = False
        self.active_main_operation = ""
        self.worker = None
        self._consume_inventory_queue()
        try:
            if self.progress_bar is not None:
                self.progress_bar.stop()
        except tk.TclError:
            pass
        self._update_main_action_states()
        title = "Reverse Preview" if dry_run else "Reverse"
        if error is not None or result is None:
            self.progress_stage_var.set(f"{title} stopped")
            messagebox.showerror(f"TLO {title}", error or "No reverse result was returned.", parent=self.root)
            return
        message = (f"Matched: {result.planned}\n{'Would reverse' if dry_run else 'Reversed'}: {result.reversed}"
                   f"\nAlready reversed: {result.already_reversed}\nConflicts: {result.conflicts}"
                   f"\nSkipped: {result.skipped}\nErrors: {result.errors}\n\nSee the Main output and logs/reverseFolders.log for details.")
        if result.conflicts or result.errors or result.skipped:
            self.progress_stage_var.set(f"{title} completed with issues")
            messagebox.showwarning(f"TLO {title}", message, parent=self.root)
        else:
            self.progress_stage_var.set(f"{title} complete")
            messagebox.showinfo(f"TLO {title}", message, parent=self.root)

    def _open_tlo_home_folder(self):
        try:
            from tlo_msi_install_mode import open_tlo_home_folder
            open_tlo_home_folder(self._resolve_gui_tlo_home(error_type=ValueError))
        except (OSError, ValueError) as exc:
            messagebox.showerror("TLOHome", str(exc), parent=self.root)

    def _edit_preferences(self):
        try:
            tlo_home = self._resolve_gui_tlo_home(error_type=ValueError)
            if not tlo_preferences.path_for(tlo_home).exists():
                tlo_preferences.load(tlo_home)
            tlo_preferences.edit(self.root, tlo_home)
        except (OSError, ValueError) as exc:
            messagebox.showerror('TLO Preferences', str(exc), parent=self.root)

    def _cli_tlo_home_value(self):
        """Return the non-GUI --TLOHome value; myTLO precedence is applied by the resolver."""
        return (getattr(self.cli_args, "TLOHome", "") or "").strip()

    def _cli_my_tlo_value(self):
        return (getattr(self.cli_args, "myTLO", "") or "").strip()

    def _resolve_gui_tlo_home(self, *, error_type=ValueError):
        return resolve_inventory_tlo_home(
            tlo_home=self._cli_tlo_home_value(),
            my_tlo=self._cli_my_tlo_value(),
            error_type=error_type,
        )

    def _show_about_from_menu(self):
        self._run_after_menu_closes(self._show_about)

    def _show_faq_from_menu(self):
        self._run_after_menu_closes(self._show_faq)

    def _resolve_update_tlo_home(self, *, require_existing=True):
        if require_existing:
            return self._resolve_gui_tlo_home(error_type=RuntimeError)
        resolved = self._cli_my_tlo_value() or self._cli_tlo_home_value() or os.environ.get("TLOHome", "")
        return os.path.normpath(resolved) if resolved else ""

    def _initialize_update_menu_state(self):
        try:
            tlo_home = self._resolve_update_tlo_home(require_existing=False)
            enabled = bool(self.preferences['general']['auto_update']) if self._preferences_home else bool(
                tlo_home and is_auto_update_enabled(tlo_home))
            if tlo_home and enabled != bool(is_auto_update_enabled(tlo_home)):
                set_auto_update_enabled(tlo_home, enabled)
            self.auto_update_var.set(enabled)
            if enabled:
                self.root.after(800, self._startup_auto_update_check)
        except Exception:
            self.auto_update_var.set(False)

    def _check_for_updates_from_menu(self):
        self._run_after_menu_closes(lambda: self._start_update_check(manual=True))

    def _toggle_auto_update_from_menu(self):
        self._run_after_menu_closes(self._toggle_auto_update)

    def _toggle_auto_update(self):
        enabled = bool(self.auto_update_var.get())
        try:
            tlo_home = self._resolve_update_tlo_home(require_existing=True)
            if self._preferences_home:
                tlo_preferences.set_auto_update(tlo_home, enabled)
                self.preferences['general']['auto_update'] = enabled
            set_auto_update_enabled(tlo_home, enabled)
        except Exception as exc:
            self.auto_update_var.set(False)
            messagebox.showerror(_dialog_title("TLO Auto update"), str(exc), parent=self.root)
            return
        if enabled:
            messagebox.showinfo(
                _dialog_title("TLO Auto update"),
                "Auto update is enabled. TLO will check GitHub at startup and ask before downloading the preferred signed update to Downloads. On Windows, update_downloads = msi is the default; set update_downloads = zip to download a portable ZIP instead.",
                parent=self.root,
            )
            self._start_update_check(manual=False)

    def _startup_auto_update_check(self):
        try:
            tlo_home = self._resolve_update_tlo_home(require_existing=True)
            if is_auto_update_enabled(tlo_home):
                self.auto_update_var.set(True)
                if should_auto_check(tlo_home):
                    self._start_update_check(manual=False)
        except Exception:
            self.auto_update_var.set(False)

    def _start_update_check(self, *, manual):
        thread = getattr(self, "_update_check_thread", None)
        if thread is not None and thread.is_alive():
            if manual:
                messagebox.showinfo(_dialog_title("TLO update check"), "An update check is already running.", parent=self.root)
            return
        try:
            tlo_home = self._resolve_update_tlo_home(require_existing=False)
        except Exception:
            tlo_home = ""

        def worker():
            # Both manual and automatic checks request consent before downloading.
            result = check_for_updates(tlo_home, manual=manual, download=False)
            schedule_tk_after(self.root, 0, lambda: self._finish_update_check(result, manual))

        if manual:
            self.queue.put("Checking GitHub for TLO updates...\n")
        self._update_check_thread = threading.Thread(target=worker, daemon=True)
        self._update_check_thread.start()

    def _ask_auto_update_download(self, result) -> bool:
        decision = {"download": False}
        dialog = tk.Toplevel(self.root)
        dialog.title("TLO update available")
        dialog.transient(self.root)
        dialog.resizable(False, False)
        frame = ttk.Frame(dialog, padding=14)
        frame.grid(sticky="nsew")
        ttk.Label(frame, text=result.message, justify="left", wraplength=520).grid(
            row=0, column=0, columnspan=2, sticky="w", padx=4, pady=(0, 14)
        )

        def close(download: bool) -> None:
            decision["download"] = bool(download)
            try:
                dialog.grab_release()
            except tk.TclError:
                pass
            dialog.destroy()

        ttk.Button(frame, text="Yes", command=lambda: close(True), style="Main.TButton").grid(
            row=1, column=0, sticky="e", padx=(4, 6)
        )
        ttk.Button(frame, text="Skip", command=lambda: close(False), style="Main.TButton").grid(
            row=1, column=1, sticky="w", padx=(6, 4)
        )
        dialog.protocol("WM_DELETE_WINDOW", lambda: close(False))
        try:
            dialog.grab_set()
            dialog.focus_force()
            self.root.wait_window(dialog)
        except tk.TclError:
            return False
        return bool(decision["download"])

    def _start_auto_update_download(self, available_result) -> None:
        thread = getattr(self, "_update_download_thread", None)
        if thread is not None and thread.is_alive():
            return
        try:
            tlo_home = self._resolve_update_tlo_home(require_existing=False)
        except Exception:
            tlo_home = ""

        def worker():
            result = download_update(available_result, tlo_home)
            schedule_tk_after(self.root, 0, lambda: self._finish_auto_update_download(result))

        self._update_download_thread = threading.Thread(target=worker, daemon=True)
        self._update_download_thread.start()

    def _finish_auto_update_download(self, result) -> None:
        if result.status == "error":
            messagebox.showerror(result.title, result.message, parent=self.root)
            return
        if self._offer_msi_install(result):
            return
        try:
            self.queue.put(result.title + "\n")
        except Exception as exc:  # noqa: BLE001 - best-effort boundary
            debug_suppressed_exception(__name__, exc)

    def _finish_update_check(self, result, manual):
        if result.status == "available":
            if self._ask_auto_update_download(result):
                self._start_auto_update_download(result)
            return
        if manual or result.status in {"downloaded", "already_downloaded", "no_asset", "error"}:
            if self._offer_msi_install(result):
                return
            icon = "error" if result.status == "error" else "info"
            if icon == "error":
                messagebox.showerror(result.title, result.message, parent=self.root)
            else:
                messagebox.showinfo(result.title, result.message, parent=self.root)
        try:
            if result.status in {"downloaded", "already_downloaded", "up_to_date"}:
                self.queue.put(result.title + "\n")
            elif result.status in {"error", "no_asset"}:
                self.queue.put(result.title + ": " + result.message.replace("\n", " ") + "\n")
        except Exception as exc:  # noqa: BLE001 - best-effort boundary
            debug_suppressed_exception(__name__, exc)

    def _offer_msi_install(self, result) -> bool:
        if result.package_kind != "msi" or result.status not in {"downloaded", "already_downloaded"}:
            return False
        if self._main_operation_is_running() or self._worker_is_alive() or bool(
            getattr(getattr(self, "active_copy_requests_window", None), "busy", False)
        ):
            messagebox.showwarning(_dialog_title("TLO MSI update"),
                "An operation is still running. Finish it before installing the downloaded MSI.", parent=self.root)
            return True
        if not messagebox.askyesno(_dialog_title("TLO MSI update"),
            result.message + "\n\nInstall now? TLO will close. Please close any other TLO windows.\nFor an MSI-installed copy, an update progress window normally remains visible while TLO installs and restarts.",
            default=messagebox.NO, parent=self.root):
            return True
        try:
            install_downloaded_msi(result)
        except Exception as exc:
            messagebox.showerror(_dialog_title("TLO MSI update"), str(exc), parent=self.root)
            return True
        self.root.destroy()
        return True

    def _show_about(self):
        dialog = tk.Toplevel(self.root)
        dialog.title(versioned_title("About TLO"))
        dialog.transient(self.root)
        dialog.resizable(False, False)

        about_text = (
            "Traders Little Organizer™ - TLO\n"
            f"V{PUBLIC_VERSION}Build{BUNDLE_BUILD}\n"
            "TLO is developed by Jay Scarano\n"
            "using ChatGPT and Anthropic/Claude\n"
            "Contact me at: support@traderslittleorganizer.com"
        )
        frame = ttk.Frame(dialog, padding=14)
        frame.grid(sticky="nsew")
        ttk.Label(frame, text=about_text, justify="left", style="Main.TLabel").grid(row=0, column=0, sticky="w", padx=4, pady=(0, 12))
        ttk.Button(frame, text="OK", command=dialog.destroy, style="Main.TButton").grid(row=1, column=0, sticky="e", padx=4)
        try:
            dialog.grab_set()
            dialog.focus_force()
        except tk.TclError:
            pass

    def _resolve_faq_path(self):
        tlo_home = self._resolve_gui_tlo_home()
        local = os.path.join(tlo_home, "TLO-FAQ.txt")
        if os.path.isfile(local):
            return local
        from tlo_msi_install_mode import msi_install_root
        program = msi_install_root()
        return str(program / "TLO-FAQ.txt") if program is not None else local

    def _show_faq(self):
        try:
            faq_path = self._resolve_faq_path()
        except Exception as exc:
            messagebox.showerror(_dialog_title("TLO FAQ"), str(exc), parent=self.root)
            return
        if not os.path.isfile(faq_path):
            messagebox.showerror(_dialog_title("TLO FAQ"), f"FAQ file not found: {faq_path}", parent=self.root)
            return
        try:
            with open(faq_path, "r", encoding="utf-8") as handle:
                faq_text = handle.read()
        except Exception as exc:
            messagebox.showerror(_dialog_title("TLO FAQ"), f"Unable to read FAQ file: {exc}", parent=self.root)
            return

        window = tk.Toplevel(self.root)
        window.title(versioned_title("TLO FAQ"))
        window.transient(self.root)
        window.geometry("720x420")
        frame = ttk.Frame(window, padding=8)
        frame.grid(sticky="nsew")
        window.columnconfigure(0, weight=1)
        window.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)
        text_widget = scrolledtext.ScrolledText(frame, width=84, height=20, font=tkfont.nametofont("TkFixedFont"), wrap="word")
        text_widget.grid(row=0, column=0, sticky="nsew")
        text_widget.insert("1.0", faq_text)
        text_widget.configure(state="disabled")
        ttk.Button(frame, text="Close", command=window.destroy, style="Main.TButton").grid(row=1, column=0, sticky="e", pady=(8, 0))
        try:
            window.focus_force()
        except tk.TclError:
            pass


    def _open_research(self):
        try:
            tlo_home = self._resolve_gui_tlo_home(error_type=ValueError)
        except Exception as exc:
            messagebox.showerror(_dialog_title("TLO Research"), str(exc), parent=self.root)
            return

        dialog = tk.Toplevel(self.root)
        dialog.title(versioned_title("TLO Research"))
        dialog.transient(self.root)
        dialog.resizable(True, False)
        frame = ttk.Frame(dialog, padding=10)
        frame.grid(sticky="nsew")
        dialog.columnconfigure(0, weight=1)
        frame.columnconfigure(1, weight=1)

        query_var = tk.StringVar(value="")
        ttk.Label(frame, text="Research", style="Main.TLabel").grid(
            row=0, column=0, sticky="w", padx=(0, 8), pady=(0, 8)
        )
        entry = ttk.Entry(frame, textvariable=query_var, width=72, style="Main.TEntry")
        entry.grid(row=0, column=1, sticky="ew", pady=(0, 8))
        ttk.Label(
            frame,
            text="Enter an artist followed by a date, a venue, or a date.",
            justify="left",
        ).grid(row=1, column=0, columnspan=2, sticky="w", pady=(0, 10))

        buttons = ttk.Frame(frame)
        buttons.grid(row=2, column=0, columnspan=2, sticky="e")

        def run_query(_event=None):
            query_text = query_var.get().strip()
            if not query_text:
                messagebox.showwarning(_dialog_title("TLO Research"), "Enter a research string.", parent=dialog)
                return
            try:
                result = research_logs(tlo_home, query_text)
            except Exception as exc:
                messagebox.showerror(_dialog_title("TLO Research"), str(exc), parent=dialog)
                return
            self._show_research_results(query_text, result)

        search_button = ttk.Button(
            buttons,
            text="Search",
            command=run_query,
            style="Main.TButton",
            default="active",
        )
        search_button.grid(row=0, column=0, padx=4)
        ttk.Button(buttons, text="Close", command=dialog.destroy, style="Main.TButton").grid(row=0, column=1, padx=4)

        def keep_search_live(_event=None):
            # Keep Search visually and behaviorally designated as the dialog's
            # default action whenever this Research window is active, even if a
            # different child widget currently owns keyboard focus.
            try:
                search_button.configure(default="active")
            except tk.TclError:
                pass

        # Return/Keypad-Enter at the Toplevel makes Search the live default
        # action for the entire Research dialog, not just for the entry widget.
        dialog.bind("<Return>", run_query)
        dialog.bind("<KP_Enter>", run_query)
        dialog.bind("<FocusIn>", keep_search_live, add="+")
        keep_search_live()
        try:
            entry.focus_set()
        except tk.TclError:
            pass

    def _show_research_results(self, query_text, result_text):
        window = tk.Toplevel(self.root)
        window.title(versioned_title("TLO Research Results"))
        window.geometry("980x620")
        frame = ttk.Frame(window, padding=8)
        frame.grid(sticky="nsew")
        window.columnconfigure(0, weight=1)
        window.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(1, weight=1)
        ttk.Label(frame, text=f"Research: {query_text}", style="Main.TLabel").grid(
            row=0, column=0, sticky="w", pady=(0, 6)
        )
        output_frame = ttk.Frame(frame)
        output_frame.grid(row=1, column=0, sticky="nsew")
        output_frame.columnconfigure(0, weight=1)
        output_frame.rowconfigure(0, weight=1)

        output = tk.Text(
            output_frame,
            width=110,
            height=32,
            font=tkfont.nametofont("TkFixedFont"),
            wrap="none",
        )
        vscroll = ttk.Scrollbar(output_frame, orient="vertical", command=output.yview)
        hscroll = ttk.Scrollbar(output_frame, orient="horizontal", command=output.xview)
        output.configure(yscrollcommand=vscroll.set, xscrollcommand=hscroll.set)
        output.grid(row=0, column=0, sticky="nsew")
        vscroll.grid(row=0, column=1, sticky="ns")
        hscroll.grid(row=1, column=0, sticky="ew")
        output.insert("1.0", result_text)
        output.mark_set("insert", "1.0")
        output.configure(state="disabled", exportselection=False)

        def select_all(_event=None):
            output.tag_remove("sel", "1.0", "end")
            output.tag_add("sel", "1.0", "end-1c")
            output.mark_set("insert", "1.0")
            output.see("1.0")
            return "break"

        def open_find(_event=None):
            existing = getattr(window, "_tlo_find_dialog", None)
            if existing is not None:
                try:
                    if existing.winfo_exists():
                        existing.deiconify()
                        existing.lift()
                        existing.focus_force()
                        return "break"
                except tk.TclError:
                    pass

            find_dialog = tk.Toplevel(window)
            window._tlo_find_dialog = find_dialog
            find_dialog.title(versioned_title("TLO Research Results Search"))
            find_dialog.transient(window)
            find_dialog.resizable(False, False)
            find_frame = ttk.Frame(find_dialog, padding=10)
            find_frame.grid(sticky="nsew")
            find_frame.columnconfigure(1, weight=1)

            search_var = tk.StringVar(value="")
            direction_var = tk.StringVar(value="forward")
            ttk.Label(find_frame, text="Search for:", style="Main.TLabel").grid(
                row=0, column=0, sticky="w", padx=(0, 8), pady=(0, 8)
            )
            search_entry = ttk.Entry(find_frame, textvariable=search_var, width=44, style="Main.TEntry")
            search_entry.grid(row=0, column=1, columnspan=2, sticky="ew", pady=(0, 8))
            ttk.Radiobutton(
                find_frame, text="Forward", variable=direction_var, value="forward"
            ).grid(row=1, column=1, sticky="w")
            ttk.Radiobutton(
                find_frame, text="Backwards", variable=direction_var, value="backward"
            ).grid(row=1, column=2, sticky="w")
            status_var = tk.StringVar(value="")
            ttk.Label(find_frame, textvariable=status_var).grid(
                row=2, column=0, columnspan=3, sticky="w", pady=(6, 0)
            )
            find_buttons = ttk.Frame(find_frame)
            find_buttons.grid(row=3, column=0, columnspan=3, sticky="e", pady=(10, 0))

            def perform_find(_find_event=None):
                needle = search_var.get()
                if not needle:
                    status_var.set("Enter text to search for.")
                    try:
                        search_entry.focus_set()
                    except tk.TclError:
                        pass
                    return "break"

                direction = direction_var.get()
                try:
                    if output.tag_ranges("sel"):
                        anchor = output.index("sel.last" if direction == "forward" else "sel.first")
                    else:
                        anchor = output.index("insert")
                except tk.TclError:
                    anchor = "1.0" if direction == "forward" else "end-1c"

                count = tk.IntVar(master=find_dialog, value=0)
                if direction == "backward":
                    match = output.search(
                        needle, anchor, stopindex="1.0", backwards=True, nocase=True, count=count
                    )
                    if not match:
                        match = output.search(
                            needle, "end-1c", stopindex=anchor, backwards=True, nocase=True, count=count
                        )
                else:
                    match = output.search(
                        needle, anchor, stopindex="end-1c", nocase=True, count=count
                    )
                    if not match:
                        match = output.search(
                            needle, "1.0", stopindex=anchor, nocase=True, count=count
                        )

                if not match:
                    status_var.set("Not found.")
                    try:
                        find_dialog.bell()
                    except tk.TclError:
                        pass
                    return "break"

                match_len = max(1, int(count.get() or len(needle)))
                end_index = output.index(f"{match}+{match_len}c")
                output.tag_remove("sel", "1.0", "end")
                output.tag_add("sel", match, end_index)
                output.mark_set("insert", end_index if direction == "forward" else match)
                output.see(match)
                status_var.set("")
                return "break"

            find_search_button = ttk.Button(
                find_buttons, text="Search", command=perform_find, style="Main.TButton", default="active"
            )
            find_search_button.grid(row=0, column=0, padx=4)
            ttk.Button(
                find_buttons, text="Close", command=find_dialog.destroy, style="Main.TButton"
            ).grid(row=0, column=1, padx=4)
            find_dialog.bind("<Return>", perform_find)
            find_dialog.bind("<KP_Enter>", perform_find)
            find_dialog.protocol("WM_DELETE_WINDOW", find_dialog.destroy)
            try:
                search_entry.focus_set()
            except tk.TclError:
                pass
            return "break"

        buttons = ttk.Frame(frame)
        buttons.grid(row=2, column=0, sticky="e", pady=(8, 0))
        ttk.Button(buttons, text="Search", command=open_find, style="Main.TButton").grid(
            row=0, column=0, padx=4
        )
        ttk.Button(buttons, text="Close", command=window.destroy, style="Main.TButton").grid(
            row=0, column=1, padx=4
        )
        window.bind("<Control-a>", select_all)
        window.bind("<Control-A>", select_all)
        window.bind("<Control-f>", open_find)
        window.bind("<Control-F>", open_find)
        try:
            output.focus_set()
            window.focus_force()
        except tk.TclError:
            pass

    def _worker_is_alive(self):
        return bool(self.worker and self.worker.is_alive())

    def _inventory_is_running(self):
        return bool(self.full_inventory_active)

    def _tag_is_running(self):
        return bool(self.tag_active)

    def _main_operation_is_running(self):
        return bool(self._inventory_is_running() or self._tag_is_running() or getattr(self, "reverse_active", False))

    def _update_main_action_states(self):
        inventory_active = self._inventory_is_running()
        tag_active = self._tag_is_running()
        reverse_active = bool(getattr(self, "reverse_active", False))
        updater_open = self._updater_is_open()
        manual_open = self._manual_updates_is_open()
        copy_requests_open = self._copy_requests_is_open()
        redundancy_open = self._redundancy_groups_is_open()
        try:
            if self.tag_button is not None:
                self.tag_button.configure(state=("disabled" if reverse_active or inventory_active or updater_open or manual_open or copy_requests_open or redundancy_open or tag_active else "normal"))
            if self.add_shows_button is not None:
                self.add_shows_button.configure(state=("disabled" if reverse_active or inventory_active or manual_open or copy_requests_open or redundancy_open or tag_active else "normal"))
            if self.inventory_button is not None:
                self.inventory_button.configure(state=("disabled" if reverse_active or updater_open or manual_open or copy_requests_open or redundancy_open or tag_active or inventory_active else "normal"))
            if self.manual_tweaks_button is not None:
                self.manual_tweaks_button.configure(state=("disabled" if reverse_active or inventory_active or updater_open or manual_open or copy_requests_open or redundancy_open or tag_active else "normal"))
            if self.copy_requests_button is not None:
                self.copy_requests_button.configure(state=("disabled" if reverse_active or inventory_active or updater_open or manual_open or tag_active else "normal"))
            if getattr(self, "hamburger_menu", None) is not None:
                self.hamburger_menu.entryconfigure("Reverse", state=(
                    "disabled" if reverse_active or inventory_active or tag_active or updater_open
                    or manual_open or copy_requests_open or redundancy_open else "normal"))
            if self.pause_button is not None:
                self.pause_button.configure(state=("normal" if (inventory_active or tag_active) else "disabled"))
            if self.resume_button is not None:
                self.resume_button.configure(state=("normal" if (inventory_active or tag_active) else "disabled"))
        except tk.TclError:
            pass

    def _redundancy_groups_is_open(self):
        manager = getattr(self, "active_redundancy_window", None)
        if manager is None:
            return False
        window = getattr(manager, "window", None)
        if window is None:
            self.active_redundancy_window = None
            return False
        try:
            exists = bool(window.winfo_exists())
        except tk.TclError:
            exists = False
        if not exists:
            self.active_redundancy_window = None
        return exists

    def _copy_requests_is_open(self):
        manager = getattr(self, "active_copy_requests_window", None)
        if manager is None:
            return False
        window = getattr(manager, "window", None)
        if window is None:
            self.active_copy_requests_window = None
            return False
        try:
            exists = bool(window.winfo_exists())
        except tk.TclError:
            exists = False
        if not exists:
            self.active_copy_requests_window = None
        return exists

    def _updater_is_open(self):
        updater = getattr(self, "active_updater_window", None)
        if updater is None:
            return False
        window = getattr(updater, "window", None)
        if window is None:
            self.active_updater_window = None
            return False
        try:
            exists = bool(window.winfo_exists())
        except tk.TclError:
            exists = False
        if not exists:
            self.active_updater_window = None
        return exists

    def _manual_updates_is_open(self):
        manual = getattr(self, "active_manual_updates_window", None)
        if manual is None:
            return False
        window = getattr(manual, "window", None)
        if window is None:
            self.active_manual_updates_window = None
            return False
        try:
            exists = bool(window.winfo_exists())
        except tk.TclError:
            exists = False
        if not exists:
            self.active_manual_updates_window = None
        return exists



    def _focus_active_updater(self):
        updater = getattr(self, "active_updater_window", None)
        window = getattr(updater, "window", None) if updater is not None else None
        if window is None:
            return
        try:
            window.deiconify()
            window.lift()
            window.focus_force()
        except tk.TclError:
            pass

    def _current_main_checkbox_values(self):
        values = {field: bool(var.get()) for field, var in self.bool_vars.items()}
        values["dry_run"] = bool(self.dry_run_var.get())
        return main_window_checkbox_values(values, dry_run=values["dry_run"])

    def _main_tag_jobs(self, config):
        items = parse_search_path_input(
            config.search_path_override,
            slam_override=getattr(config, "search_path_slam_override", ""),
            copy_override=getattr(config, "search_path_copy_override", ""),
            copy_delete_override=getattr(config, "search_path_copy_delete_override", ""),
        )
        jobs = []
        for item in items:
            jobs.append({
                "path": os.path.normpath(str(item[1] or "")),
                "slam": str(item[2] or ""),
                "volume_label": str(item[3] or ""),
                "copy_mode": str(item[4] or "") if len(item) > 4 else "",
                "copy_destination": str(item[5] or "") if len(item) > 5 else "",
            })
        return jobs

    def _start_tagging_from_main(self):
        if getattr(self, "reverse_active", False):
            messagebox.showwarning("TLO Reverse", "Wait for Reverse to finish.", parent=self.root)
            return
        if self._inventory_is_running():
            messagebox.showwarning(
                _dialog_title("tlo-main"),
                "Full Inventory is already running. Tag cannot start until the full inventory run finishes.",
                parent=self.root,
            )
            return
        if self._updater_is_open():
            messagebox.showwarning(
                _dialog_title("tlo-main"),
                "Add Shows is open. Tag cannot start while Add Shows is open.",
                parent=self.root,
            )
            self._focus_active_updater()
            return
        if self._tag_is_running():
            messagebox.showinfo(_dialog_title("tlo-main"), "Tag is already running.", parent=self.root)
            return
        selected_modes = sum(bool(self.bool_vars[field].get()) for field in (
            "tag_during_inventory", "tag_copy_during_inventory", "tag_copy_and_delete_enabled"
        ))
        if selected_modes == 0:
            messagebox.showerror(
                _dialog_title("tlo-main"),
                "Select Tag In Place, Tag Copy, or Tag Copy/Delete Original before starting Tag.",
                parent=self.root,
            )
            return
        try:
            tlo_home = self._resolve_gui_tlo_home(error_type=ValueError)
            search_status = validate_search_path(self.vars["search_path_override"].get(), tlo_home)
            if not search_status.valid:
                raise ValueError(search_status.message)
            config = self._build_config()
            jobs = self._main_tag_jobs(config)
        except _InventoryStartCancelled:
            return
        except Exception as exc:
            messagebox.showerror(_dialog_title("tlo-main"), str(exc), parent=self.root)
            return

        dry_run = bool(self.dry_run_var.get())
        config.main_window_checkbox_values = self._current_main_checkbox_values()
        review_lines = operation_review_lines(
            config,
            operation="Tag",
            path_text=config.search_path_override,
            dry_run=dry_run,
            main_checkbox_source=config.main_window_checkbox_values,
        )
        if not _show_operation_review_and_log(
            self.root,
            config=config,
            action="Tag Dry Run" if dry_run else "Tag",
            title="Review Tag Dry Run" if dry_run else "Review Tagging",
            lines=review_lines,
        ):
            return
        if dry_run:
            PreviewWindow(
                self.root,
                config,
                operation="Tag Dry Run",
                preview_func=lambda cancel_check: preview_operation(
                    config,
                    operation="Tag Dry Run",
                    tag_jobs=jobs,
                    cancel_check=cancel_check,
                ),
            )
            return

        clear_cancel_request()
        clear_pause()
        config.cancel_requested = False
        self.output.delete("1.0", tk.END)
        self.current_config = config
        self.inventory_monitor = RunMonitor("Tag")
        self.inventory_issues = []
        self.tag_active = True
        self.active_main_operation = "Tag"
        self._update_main_action_states()
        self._update_progress_display()
        try:
            _start_activity_indicator(self.progress_bar)
        except tk.TclError:
            pass
        self.queue.put(f"Tag request accepted for {len(jobs)} master Search Path(s).\n")

        def target():
            totals = None
            error = None
            try:
                with inventory_operation_lock(config.TLOHome):
                    totals = run_tagger_jobs(config, jobs, emit=self.queue.put)
            except Exception as exc:
                error = exc
                self.queue.put(f"ERROR: {exc}\n")
            if not schedule_tk_after(self.root, 0, lambda: self._finish_main_tagging(error, totals)):
                self.tag_active = False
                self.worker = None

        self.worker = threading.Thread(target=target, daemon=True)
        self.worker.start()

    def _open_manual_updates(self):
        if self._main_operation_is_running() or self._updater_is_open():
            messagebox.showwarning(
                _dialog_title("tlo-main"),
                "Manual Tweaks cannot be opened while Inventory, Tag, Reverse, or Add New Shows is active.",
                parent=self.root,
            )
            return
        if self._manual_updates_is_open():
            try:
                self.active_manual_updates_window.window.lift()
                self.active_manual_updates_window.window.focus_force()
            except tk.TclError:
                pass
            return
        try:
            config = self._build_config(for_add_shows=True)
        except _InventoryStartCancelled:
            return
        except Exception as exc:
            messagebox.showerror(_dialog_title("tlo-main"), str(exc), parent=self.root)
            return
        ManualUpdatesWindow(self, config)

    def _open_redundancy_groups(self):
        if getattr(self, "reverse_active", False):
            messagebox.showwarning("TLO Reverse", "Wait for Reverse to finish.", parent=self.root)
            return
        if self.full_inventory_active or self.tag_active or self._updater_is_open() or self._manual_updates_is_open():
            messagebox.showwarning(
                _dialog_title("Redundancy Groups"),
                "Redundancy Groups cannot be edited while Inventory, Tag, Add New Shows, or Manual Tweaks is active.",
                parent=self.root,
            )
            return
        manager = getattr(self, "active_redundancy_window", None)
        if manager is not None:
            try:
                if manager.window.winfo_exists():
                    manager.window.lift()
                    manager.window.focus_force()
                    return
            except tk.TclError:
                self.active_redundancy_window = None
        if self._copy_requests_is_open():
            messagebox.showwarning(
                _dialog_title("Redundancy Groups"),
                "Close the Copy Requests window before editing Redundancy Groups.",
                parent=self.root,
            )
            return
        try:
            tlo_home = self._resolve_gui_tlo_home(error_type=ValueError)
            RedundancyGroupsWindow(self, tlo_home)
            self._update_main_action_states()
        except Exception as exc:
            messagebox.showerror(_dialog_title("Redundancy Groups"), str(exc), parent=self.root)

    def _open_copy_requests(self):
        if self._main_operation_is_running() or self._updater_is_open() or self._manual_updates_is_open():
            messagebox.showwarning(
                _dialog_title("tlo-main"),
                "Copy Requests cannot be opened while Inventory, Tag, Reverse, Add New Shows, or Manual Tweaks is active.",
                parent=self.root,
            )
            return
        if self._copy_requests_is_open():
            try:
                self.active_copy_requests_window.window.lift()
                self.active_copy_requests_window.window.focus_force()
            except tk.TclError:
                pass
            return
        try:
            tlo_home = self._resolve_gui_tlo_home(error_type=ValueError)
        except Exception as exc:
            messagebox.showerror(_dialog_title("tlo-main"), str(exc), parent=self.root)
            return
        CopyRequestsWindow(self, tlo_home)

    def _open_add_to_inventory(self):
        if getattr(self, "reverse_active", False):
            messagebox.showwarning("TLO Reverse", "Wait for Reverse to finish.", parent=self.root)
            return
        if self._tag_is_running():
            messagebox.showwarning(
                _dialog_title("tlo-main"),
                "Tag is running. Add Shows cannot be opened until Tag finishes.",
                parent=self.root,
            )
            return
        if self._inventory_is_running():
            messagebox.showwarning(
                _dialog_title("tlo-main"),
                "Full Inventory is already running. Add Shows cannot be opened until the full inventory run finishes.",
                parent=self.root,
            )
            return
        if self._updater_is_open():
            self._focus_active_updater()
            return
        try:
            config = self._build_config(for_add_shows=True)
            prepare_updater_config(config)
            ensure_updater_directories(config.TLOHome)
        except _InventoryStartCancelled:
            return
        except Exception as exc:
            messagebox.showerror(_dialog_title("tlo-main"), str(exc), parent=self.root)
            return
        script_path = updater_delete_script_path(config.TLOHome)
        if os.path.exists(script_path):
            self._show_backup_alert(config, script_path)
            return
        AddToInventoryWindow(self, config)

    def _show_backup_alert(self, config, script_path):
        alert = tk.Toplevel(self.root)
        alert.title(versioned_title("TLO Backup Alert"))
        alert.transient(self.root)
        alert.grab_set()
        ttk.Label(
            alert,
            text=_backup_alert_message(script_path),
            padding=12,
        ).grid(row=0, column=0, columnspan=2, sticky="w")

        def continue_clicked():
            try:
                archive_updater_delete_script_for_new_session(config.TLOHome)
            except Exception as exc:
                messagebox.showerror(_dialog_title("TLO Backup Alert"), f"Unable to archive the existing delete script: {exc}", parent=alert)
                return
            try:
                alert.grab_release()
            except tk.TclError:
                pass
            alert.destroy()
            if self._inventory_is_running():
                messagebox.showwarning(
                    _dialog_title("tlo-main"),
                    "Full Inventory is already running. Add Shows cannot be opened until the full inventory run finishes.",
                    parent=self.root,
                )
                return
            if self._updater_is_open():
                self._focus_active_updater()
                return
            AddToInventoryWindow(self, config)

        def abort_clicked():
            try:
                alert.grab_release()
            except tk.TclError:
                pass
            alert.destroy()
            # Abort only cancels the Add New Shows launch.
            # The main tlo-main application remains open.
            try:
                self.root.focus_force()
            except tk.TclError:
                pass

        ttk.Button(alert, text="Continue", command=continue_clicked).grid(row=1, column=0, padx=8, pady=(0, 10))
        ttk.Button(alert, text="Abort", command=abort_clicked).grid(row=1, column=1, padx=8, pady=(0, 10))
        alert.protocol("WM_DELETE_WINDOW", abort_clicked)
        alert.wait_visibility()
        alert.focus_force()



    def _install_sigint_handler(self):
        try:
            self._previous_sigint_handler = signal.getsignal(signal.SIGINT)
            signal.signal(signal.SIGINT, self._handle_sigint)
        except (ValueError, AttributeError):
            self._previous_sigint_handler = None

    def _mark_max_workers_manual(self, *_args):
        if not getattr(self, "_setting_max_workers_programmatically", False):
            self._max_workers_auto_default = False

    def _sync_max_workers_to_performance_mode(self, *_args):
        """Reset Max Workers to the selected mode's automatic ceiling."""
        mode = (self.vars["performance_mode"].get() or "balanced").strip().lower()
        self._setting_max_workers_programmatically = True
        try:
            self.vars["max_workers"].set(str(_default_max_workers_for_mode(mode)))
        finally:
            self._setting_max_workers_programmatically = False

    def _reapply_lookup_dependency(self, *_args):
        if getattr(self, "_lookup_dependency_syncing", False):
            return
        values = {key: bool(var.get()) for key, var in self.bool_vars.items()}
        apply_lookup_dependency(values, mode="auto")
        self._lookup_dependency_syncing = True
        try:
            for key in ("etree_lookup", "setlistfm_lookup"):
                if key in self.bool_vars and bool(self.bool_vars[key].get()) != bool(values.get(key, False)):
                    self.bool_vars[key].set(bool(values.get(key, False)))
        finally:
            self._lookup_dependency_syncing = False

    def _compliant_rename_clicked(self, field: str):
        if getattr(self, "_compliant_rename_syncing", False):
            return
        self._compliant_rename_syncing = True
        try:
            if bool(self.bool_vars[field].get()):
                other = "rename_compliantly" if field == "compliant" else "compliant"
                if other in self.bool_vars:
                    self.bool_vars[other].set(False)
        finally:
            self._compliant_rename_syncing = False
        self._schedule_inline_validation()

    def _reapply_compliant_rename_exclusivity(self, *_args):
        if not (bool(self.bool_vars.get("compliant").get()) and bool(self.bool_vars.get("rename_compliantly").get())):
            return
        self._compliant_rename_syncing = True
        try:
            # Startup command-line conflicts are rejected before the window is
            # built. This fallback protects direct programmatic construction.
            self.bool_vars["rename_compliantly"].set(False)
        finally:
            self._compliant_rename_syncing = False

    def _sync_delete_extra_tags_state(self, *_args):
        widget = getattr(self, "checkbox_widgets", {}).get("delete_extra_tags")
        if widget is None:
            return
        tag_mode_enabled = any(
            field in self.bool_vars and bool(self.bool_vars[field].get())
            for field in ("tag_during_inventory", "tag_copy_during_inventory", "tag_copy_and_delete_enabled")
        )
        if not tag_mode_enabled and "delete_extra_tags" in self.bool_vars:
            self.bool_vars["delete_extra_tags"].set(False)
        widget.configure(state=("normal" if tag_mode_enabled else "disabled"))

    def _tag_mode_clicked(self, field: str):
        if getattr(self, "_tag_mode_syncing", False):
            return
        self._tag_mode_syncing = True
        try:
            if bool(self.bool_vars[field].get()):
                for other in ("tag_during_inventory", "tag_copy_during_inventory", "tag_copy_and_delete_enabled"):
                    if other != field and other in self.bool_vars:
                        self.bool_vars[other].set(False)
        finally:
            self._tag_mode_syncing = False

        self._sync_delete_extra_tags_state()
        self._schedule_inline_validation()

    def _reapply_tag_mode_exclusivity(self, *_args):
        enabled = [
            field for field in ("tag_during_inventory", "tag_copy_during_inventory", "tag_copy_and_delete_enabled")
            if field in self.bool_vars and bool(self.bool_vars[field].get())
        ]
        if len(enabled) > 1:
            keep = "tag_copy_and_delete_enabled" if "tag_copy_and_delete_enabled" in enabled else enabled[0]
            self._tag_mode_syncing = True
            try:
                for field in enabled:
                    if field != keep:
                        self.bool_vars[field].set(False)
            finally:
                self._tag_mode_syncing = False
        self._sync_delete_extra_tags_state()


    def _cleanup_active_logs(self):
        if self.current_config is None:
            return []
        if getattr(self.current_config, "storage_identity_enabled", False):
            # Let the inventory worker archive its unfinished run and restore metadata.
            return []
        return delete_logs_for_tokens(
            self.current_config.TLOHome,
            getattr(self.current_config, "newly_allocated_log_tokens", []),
        )

    def _run_on_gui_thread(self, func, *args, **kwargs):
        """Run a GUI callback on the Tk thread and return its result.

        Inventory preparation now runs inside the inventory worker so the main
        window can gray out buttons, show startup output, and respond to Quit
        immediately.  Any Tk prompt needed by that worker must be marshaled
        back to the GUI thread; direct Tk calls from the worker can hang or
        crash on some platforms.
        """
        if threading.current_thread() is threading.main_thread():
            return func(*args, **kwargs)

        done = threading.Event()
        entered_gui = threading.Event()
        result = {}

        def invoke():
            # Once the Tk callback begins, a human may deliberate indefinitely.
            entered_gui.set()
            try:
                result["value"] = func(*args, **kwargs)
            except BaseException as exc:  # propagate back to worker thread
                result["error"] = exc
            finally:
                done.set()

        try:
            self.root.after(0, invoke)
        except (tk.TclError, RuntimeError) as exc:
            raise RuntimeError("GUI closed before the inventory prompt could be shown.") from exc

        # Only scheduling a GUI callback is bounded. If Tk never dispatches
        # it (e.g., a destroyed event loop), fail rather than hang the worker.
        # Once invoked, modal human decisions have no 30-second time limit.
        if not entered_gui.wait(timeout=GUI_THREAD_CALLBACK_TIMEOUT_SECONDS):
            raise RuntimeError("GUI closed before the inventory prompt could be shown.")
        done.wait()
        if "error" in result:
            raise result["error"]
        return result.get("value")

    def _ask_existing_volume_action_threadsafe(self, *args):
        return self._run_on_gui_thread(self._ask_existing_volume_action, *args)

    def _cancel_active_inventory_and_clean_logs(self):
        if self.current_config is not None:
            self.current_config.cancel_requested = True
        terminated = request_cancel_and_terminate_active_executor()
        deleted = self._cleanup_active_logs()
        try:
            self.queue.put(
                f"Inventory cancelled; terminated active worker process(es): {terminated}; "
                f"deleted active log file(s): {len(deleted)}\n"
            )
        except Exception as exc:  # noqa: BLE001 - best-effort boundary
            debug_suppressed_exception(__name__, exc)
        return deleted

    def _force_exit_after_child_cleanup(self, code: int = 130):
        terminate_all_children()
        flush_standard_streams()
        os._exit(code)

    def _handle_sigint(self, _signum, _frame):
        if getattr(self, "reverse_active", False):
            self.queue.put("Reverse is still running; wait for folder restoration to finish before exiting.\n")
            return
        self._cancel_active_inventory_and_clean_logs()
        try:
            self.root.quit()
            self.root.destroy()
        except tk.TclError:
            pass
        self._force_exit_after_child_cleanup(130)

    def _on_quit(self):
        if getattr(self, "reverse_active", False):
            messagebox.showwarning("TLO Reverse", "Reverse is still running. Let it finish before exiting TLO.", parent=self.root)
            return
        copy_manager = getattr(self, "active_copy_requests_window", None)
        if copy_manager is not None and bool(getattr(copy_manager, "busy", False)):
            messagebox.showwarning(
                _dialog_title("tlo-main"),
                "A Copy Request operation is still running. Let it finish before exiting TLO.",
                parent=self.root,
            )
            return
        if self._tag_is_running():
            messagebox.showinfo(
                _dialog_title("tlo-main"),
                "Tag is stopping. TLO will cancel the active tagging work before exiting.",
                parent=self.root,
            )
            request_cancel()
            clear_pause()
            try:
                self.root.quit()
                self.root.destroy()
            except tk.TclError:
                pass
            self._force_exit_after_child_cleanup(130)

        inventory_complete = bool(getattr(self.current_config, "inventory_complete", False))
        scanning_complete = bool(getattr(self.current_config, "inventory_scanning_complete", False))
        worker_alive = bool(self.worker and self.worker.is_alive())

        if worker_alive and not inventory_complete and scanning_complete:
            force_exit = messagebox.askyesno(
                _dialog_title("tlo-main"),
                "Cleanup, collection aggregation, or output generation is still running. "
                "Forcing exit can interrupt a collection move. TLO records recovery information "
                "and will attempt an automatic rollback on the next normal Inventory run. "
                "Force exit now?",
                default=messagebox.NO,
            )
            if not force_exit:
                return

        if worker_alive and not inventory_complete and not scanning_complete:
            messagebox.showinfo(
                _dialog_title("tlo-main"),
                "Inventory is stopping. It will take a moment to clean up before exiting.",
                parent=self.root,
            )
            self._cancel_active_inventory_and_clean_logs()
            try:
                self.root.quit()
                self.root.destroy()
            except tk.TclError:
                pass
            self._force_exit_after_child_cleanup(130)

        if worker_alive and not inventory_complete and scanning_complete:
            if self.current_config is not None:
                self.current_config.cancel_requested = True
            try:
                self.root.quit()
                self.root.destroy()
            except tk.TclError:
                pass
            self._force_exit_after_child_cleanup(130)

        try:
            self.root.quit()
            self.root.destroy()
        except tk.TclError:
            pass


    def _is_valid_copy_destination(self, value: str) -> bool:
        try:
            normalized = normalize_platform_input_path(str(value or "").strip())
        except Exception:
            return False
        return bool(normalized and os.path.isabs(normalized) and os.path.isdir(normalized))

    @staticmethod
    def _format_storage_bytes(value):
        size = float(max(0, int(value or 0)))
        for unit in ("bytes", "KB", "MB", "GB", "TB", "PB"):
            if size < 1024.0 or unit == "PB":
                return f"{int(size)} {unit}" if unit == "bytes" else f"{size:.2f} {unit}"
            size /= 1024.0
        return f"{int(size)} bytes"

    def _destination_storage_status(self, value: str):
        normalized = normalize_platform_input_path(str(value or "").strip())
        if not self._is_valid_copy_destination(normalized):
            return False, "Enter an existing fully qualified destination directory.", ""
        try:
            free_bytes = shutil.disk_usage(normalized).free
        except OSError as exc:
            return False, f"Unable to check available storage: {exc}", ""
        return True, f"Valid destination - {self._format_storage_bytes(free_bytes)} available.", os.path.normpath(normalized)

    def _confirm_copy_destination(self, *, delete_original: bool, initial_value="") -> str:
        result = {"destination": ""}
        title = "Tag Copy/Delete Original" if delete_original else "Tag Copy"
        dialog = tk.Toplevel(self.root)
        dialog.title(versioned_title(title))
        dialog.transient(self.root)
        dialog.grab_set()
        dialog.resizable(False, False)

        if delete_original:
            message = (
                "WARNING: Tag Copy/Delete Original transfers each identified show to the selected destination "
                "and removes the original material.\n\n"
                "On the same partition, TLO renames/moves the folder without totaling or comparing file sizes. "
                "On a different partition, TLO checks required capacity, copies the folder, and verifies every "
                "file by relative path and size, then by SHA-256 contents, before deleting the original."
            )
        else:
            message = (
                "Tag Copy copies each identified show to the selected destination and tags the copy. "
                "The original material is retained.\n\n"
                "TLO checks required capacity before changes begin and verifies copied relative paths, folder structure, and file sizes, "
                "including when the source and destination are on the same partition."
            )

        ttk.Label(
            dialog,
            text=message,
            justify="left",
            wraplength=720,
            padding=12,
        ).grid(row=0, column=0, columnspan=3, sticky="w")
        ttk.Label(dialog, text="Destination of Copies", padding=(12, 4)).grid(row=1, column=0, sticky="w")
        initial = str(initial_value or "").strip()
        dest_var = tk.StringVar(value=normalize_platform_input_path(initial) if initial else "")
        entry = ttk.Entry(dialog, textvariable=dest_var, width=72)
        entry.grid(row=1, column=1, columnspan=2, sticky="ew", padx=(4, 12), pady=4)
        # Tag Copy and Tag Copy/Delete Original use this same destination dialog.
        # All folder-path entries must accept Explorer drops on native Windows.
        # dest_var's trace below also updates validation after a drop.
        enable_folder_path_drop(
            entry,
            dest_var,
            field_label="Destination of Copies",
            on_error=lambda msg: messagebox.showwarning(_dialog_title(title), msg, parent=dialog),
        )
        status_var = tk.StringVar(value="Enter an existing fully qualified destination directory.")
        ttk.Label(dialog, textvariable=status_var, justify="left", wraplength=650).grid(
            row=2, column=1, columnspan=2, sticky="w", padx=(4, 12), pady=(0, 6)
        )
        ok_button = ttk.Button(dialog, text="OK")

        def close_abort():
            try:
                dialog.grab_release()
            except tk.TclError:
                pass
            dialog.destroy()

        def refresh(*_args):
            valid, status_message, normalized = self._destination_storage_status(dest_var.get())
            status_var.set(status_message)
            ok_button.configure(state=("normal" if valid else "disabled"))
            result["candidate"] = normalized

        def close_ok():
            valid, status_message, normalized = self._destination_storage_status(dest_var.get())
            if not valid:
                status_var.set(status_message)
                return
            result["destination"] = normalized
            try:
                dialog.grab_release()
            except tk.TclError:
                pass
            dialog.destroy()

        dest_var.trace_add("write", refresh)
        ttk.Button(dialog, text="Cancel", command=close_abort).grid(row=3, column=1, padx=8, pady=(8, 12), sticky="e")
        ok_button.configure(command=close_ok)
        ok_button.grid(row=3, column=2, padx=(0, 12), pady=(8, 12), sticky="w")
        dialog.protocol("WM_DELETE_WINDOW", close_abort)
        refresh()
        dialog.wait_visibility()
        entry.focus_force()
        dialog.wait_window()
        return result["destination"]

    def _confirm_tag_copy_destination(self, initial_value=None) -> str:
        if initial_value is None:
            initial_value = self._tag_copy_destination or getattr(self.cli_args, "tag_copy_destination", "")
        return self._confirm_copy_destination(delete_original=False, initial_value=initial_value)

    def _confirm_tag_copy_delete_destination(self, initial_value="") -> str:
        return self._confirm_copy_destination(delete_original=True, initial_value=initial_value)


    def _build_config(self, *, for_add_shows=False):
        tlo_home = self._resolve_gui_tlo_home(error_type=ValueError)
        silent = bool(getattr(self.cli_args, "silent", False))
        performance_mode = (self.vars["performance_mode"].get() or "balanced").strip().lower()
        if performance_mode not in {"gentle", "balanced", "fast", "extreme"}:
            raise ValueError("Performance Mode must be gentle, balanced, fast, or extreme")
        max_workers_text = self.vars["max_workers"].get().strip()
        max_workers = 0 if not max_workers_text else int(max_workers_text)
        if max_workers < 0:
            raise ValueError("Max Workers must be blank, 0, or a positive integer")
        as_is_artist_name = bool(self.bool_vars["as_is_artist_name"].get())
        compliant_artist_mode = "as-is" if as_is_artist_name else "master"
        rename_compliantly = bool(self.bool_vars["rename_compliantly"].get())
        validate_compliant_rename_exclusivity({
            "compliant": bool(self.bool_vars["compliant"].get()),
            "rename_compliantly": rename_compliantly,
        })
        requested_copy_delete = bool(self.bool_vars["tag_copy_and_delete_enabled"].get())
        requested_tag_copy = bool(self.bool_vars["tag_copy_during_inventory"].get())
        copy_delete_enabled = requested_copy_delete and not for_add_shows
        tag_in_place = bool(self.bool_vars["tag_during_inventory"].get())
        tag_copy = requested_tag_copy
        if for_add_shows:
            # Add Shows stages accepted folders inside TLOHome and therefore does
            # not execute either inventory copy mode. Preserve the main-window
            # selections separately so the unified review dialog still reports
            # every main-window flag accurately.
            tag_copy = False
            copy_delete_enabled = False
        elif sum(bool(value) for value in (tag_in_place, tag_copy, copy_delete_enabled)) > 1:
            raise ValueError("Tag In Place, Tag Copy, and Tag Copy/Delete Original are mutually exclusive")

        tag_copy_destination = ""
        tag_copy_and_delete_path = ""
        if tag_copy:
            selected_destination = self._confirm_tag_copy_destination(self._tag_copy_destination)
            if not selected_destination:
                raise _InventoryStartCancelled()
            self._tag_copy_destination = selected_destination
            tag_copy_destination = selected_destination
        elif copy_delete_enabled:
            selected_destination = self._confirm_tag_copy_delete_destination(self._tag_copy_delete_destination)
            if not selected_destination:
                raise _InventoryStartCancelled()
            self._tag_copy_delete_destination = selected_destination
            tag_copy_and_delete_path = selected_destination
        config = Config(
            debug=bool(getattr(self.cli_args, "debug", False)),
            silent=silent,
            TLOHome=tlo_home,
            search_path_override=self.vars["search_path_override"].get().strip(),
            search_path_slam_override=self.vars["search_path_slam_override"].get().strip(),
            search_path_copy_override=(getattr(self.cli_args, "search_path_copy_override", "") or "").strip(),
            search_path_copy_delete_override=(getattr(self.cli_args, "search_path_copy_delete_override", "") or "").strip(),
            compliant=self.bool_vars["compliant"].get(),
            compliant_artist_mode=compliant_artist_mode,
            as_is_artist_name=as_is_artist_name,
            proper_grammar=bool(getattr(self.bool_vars.get("proper_grammar"), "get", lambda: False)()),
            deep_audio_check=bool(getattr(self.bool_vars.get("deep_audio_check"), "get", lambda: False)()),
            tag_during_inventory=tag_in_place,
            tag_copy_during_inventory=tag_copy,
            tag_copy_destination=tag_copy_destination,
            tag_copy_and_delete_path=tag_copy_and_delete_path,
            rename_compliantly=rename_compliantly,
            add_identified_events=bool(getattr(self.bool_vars.get("add_identified_events"), "get", lambda: False)()),
            convert_shn=self.bool_vars["convert_shn"].get(),
            artist_in_album=self.bool_vars["artist_in_album"].get(),
            delete_extra_tags=(
                bool(getattr(self.bool_vars.get("delete_extra_tags"), "get", lambda: False)())
                and bool(tag_in_place or requested_tag_copy or requested_copy_delete)
            ),
            etree_lookup=self.bool_vars["etree_lookup"].get(),
            setlistfm_lookup=self.bool_vars["setlistfm_lookup"].get(),
            setlistfm_upgrade=bool(getattr(self.bool_vars.get("setlistfm_upgrade"), "get", lambda: False)()),
            thorough_setlist_matching=bool(getattr(self.bool_vars.get("thorough_setlist_matching"), "get", lambda: False)()),
            corrupt_files=CORRUPT_FILE_GUI_TO_POLICY.get(
                getattr(self.vars.get("corrupt_files"), "get", lambda: CORRUPT_FILE_GUI_VALUES["keep"])(), "keep"
            ),
            corrupt_folders=(
                "never"
                if CORRUPT_FILE_GUI_TO_POLICY.get(
                    getattr(self.vars.get("corrupt_files"), "get", lambda: CORRUPT_FILE_GUI_VALUES["keep"])(), "keep"
                ) == "keep"
                else CORRUPT_FOLDER_GUI_TO_POLICY.get(
                    getattr(self.vars.get("corrupt_folders"), "get", lambda: CORRUPT_FOLDER_GUI_VALUES["never"])(), "never"
                )
            ),
            corrupt_folder_threshold=(
                parse_percent_0_100(getattr(self.vars.get("corrupt_folder_threshold"), "get", lambda: "100")())
                if CORRUPT_FILE_GUI_TO_POLICY.get(
                    getattr(self.vars.get("corrupt_files"), "get", lambda: CORRUPT_FILE_GUI_VALUES["keep"])(), "keep"
                ) != "keep" and CORRUPT_FOLDER_GUI_TO_POLICY.get(
                    getattr(self.vars.get("corrupt_folders"), "get", lambda: CORRUPT_FOLDER_GUI_VALUES["never"])(), "never"
                ) == "threshold"
                else 100
            ),
            performance_mode=performance_mode,
            max_workers=max_workers,
        )
        config.current_volume_label = resolve_current_storage_volume(getattr(self.cli_args, "current_storage_volume", None))
        config.capacity_alert_callback = self._show_copy_capacity_alert_threadsafe
        config.main_window_tag_copy_selected = requested_tag_copy
        config.main_window_tag_copy_delete_selected = requested_copy_delete
        config.main_window_dry_run = bool(getattr(getattr(self, "dry_run_var", None), "get", lambda: False)())
        apply_lookup_dependency(vars(config), mode="auto")
        if config.setlistfm_lookup and config.setlistfm_upgrade:
            config.setlistfm_min_interval_seconds = 1.0 / UPGRADE_REQUESTS_PER_SECOND
            config.setlistfm_max_calls = 0
            config.setlistfm_max_calls_per_day = UPGRADE_MAX_REQUESTS_PER_DAY
        return config

    def _pause_inventory(self):
        if getattr(self, "reverse_active", False):
            return
        if not self._main_operation_is_running():
            return
        label = "Tag" if self._tag_is_running() else "Inventory"
        if is_pause_requested(self.current_config):
            self.queue.put(f"{label} is already paused.\n")
            return
        request_pause()
        self.queue.put(f"{label} paused. Click Resume to continue.\n")

    def _resume_inventory(self):
        if getattr(self, "reverse_active", False):
            return
        if not self._main_operation_is_running():
            return
        label = "Tag" if self._tag_is_running() else "Inventory"
        if not is_pause_requested(self.current_config):
            self.queue.put(f"{label} is not paused.\n")
            return
        clear_pause()
        self.queue.put(f"{label} resumed.\n")

    def _consume_inventory_queue(self):
        changed = False
        try:
            while True:
                msg = self.queue.get_nowait()
                self.output.insert(tk.END, msg)
                self.output.see(tk.END)
                if self.inventory_monitor is not None:
                    self.inventory_monitor.feed(msg)
                    changed = True
        except queue.Empty:
            pass
        if changed:
            self._update_progress_display()
        return changed

    def _finish_inventory_thread(self, exit_code=None):
        self.full_inventory_active = False
        self.active_main_operation = ""
        self.worker = None
        self._inventory_exit_code = exit_code
        success = int(exit_code or 0) == 0
        self._consume_inventory_queue()
        if self.inventory_monitor is not None:
            self.inventory_monitor.finish(success=success)
            log_issues = collect_current_log_issues(
                getattr(self.current_config, "TLOHome", ""),
                getattr(self.current_config, "current_run_log_tokens", []),
            )
            self.inventory_issues = merge_issues(self.inventory_monitor.issues, log_issues)
        try:
            if self.progress_bar is not None:
                self.progress_bar.stop()
        except tk.TclError:
            pass
        self._update_progress_display()
        self._update_main_action_states()
        if self.inventory_monitor is not None and self.current_config is not None:
            _show_completion_dialog(
                self.root,
                title="Inventory Complete" if success else "Inventory Stopped",
                monitor=self.inventory_monitor,
                issues=self.inventory_issues,
                tlo_home=self.current_config.TLOHome,
                primary_output=os.path.join(self.current_config.TLOHome, "bootlist.csv") if success else "",
            )


    def _finish_main_tagging(self, error, totals):
        self.tag_active = False
        self.active_main_operation = ""
        self.worker = None
        clear_pause()
        self._consume_inventory_queue()
        success = error is None and not is_cancel_requested()
        if self.inventory_monitor is None:
            self.inventory_monitor = RunMonitor("Tag")
        if totals:
            self.inventory_monitor.snapshot.folders = int(totals.get("groups", 0) or 0)
            self.inventory_monitor.snapshot.tagged_files = int(totals.get("tagged", 0) or 0)
            self.inventory_monitor.snapshot.skipped_folders = int(totals.get("skipped", 0) or 0)
            self.inventory_monitor.snapshot.errors = max(
                self.inventory_monitor.snapshot.errors,
                int(totals.get("errors", 0) or 0),
            )
        self.inventory_monitor.finish(success=success)
        tlo_home = getattr(self.current_config, "TLOHome", "") if self.current_config is not None else ""
        log_issues = collect_current_log_issues(tlo_home, ["T"], tagger=True)
        self.inventory_issues = merge_issues(self.inventory_monitor.issues, log_issues)
        try:
            if self.progress_bar is not None:
                self.progress_bar.stop()
        except tk.TclError:
            pass
        self._update_progress_display()
        self._update_main_action_states()
        _show_completion_dialog(
            self.root,
            title="Tagging Complete" if success else "Tagging Stopped",
            monitor=self.inventory_monitor,
            issues=self.inventory_issues,
            tlo_home=tlo_home,
        )


    def _ask_existing_volume_action(self, *args):
        """Ask how to handle existing group-log collisions.

        v208 passes a list of collision dictionaries and expects a mapping of
        item_index -> action.  Older callback signatures are also accepted so
        tests or stale callers do not break abruptly.
        """
        if len(args) == 1 and isinstance(args[0], list):
            collisions = list(args[0])
            if not collisions:
                return {}
            if len(collisions) == 1:
                item = collisions[0]
                action = self._ask_single_existing_path_action(item)
                return {item.get("item_index", 0): action}
            return self._ask_multiple_existing_path_actions(collisions)

        # Legacy path: volume, existing_count, queued_count or volume, path,
        # existing_count, queued_count.  Present only Skip/Re-inventory.
        if len(args) >= 4:
            volume_label, path_name, row_count, _path_count = args[:4]
        else:
            volume_label = args[0] if len(args) > 0 else ""
            path_name = ""
            row_count = args[1] if len(args) > 1 else 0
            _path_count = args[2] if len(args) > 2 else 1
        item = {
            "item_index": 0,
            "volume": volume_label,
            "path": path_name,
            "related_count": row_count,
            "related_group_paths": [],
        }
        return self._ask_single_existing_path_action(item)

    def _ask_single_existing_path_action(self, item):
        result = {"action": "reinventory"}
        dialog = tk.Toplevel(self.root)
        dialog.title(versioned_title("Existing TLO Inventory"))
        dialog.transient(self.root)
        dialog.grab_set()
        dialog.resizable(False, False)
        volume_label = item.get("volume", "")
        path_name = item.get("path", "")
        related_count = item.get("related_count", 0)
        related_paths = [p for p in item.get("related_group_paths", []) if p]
        detail = ""
        if related_paths:
            shown = "\n".join(f"  {p}" for p in related_paths[:5])
            if len(related_paths) > 5:
                shown += f"\n  ... {len(related_paths) - 5} more"
            detail = f"\n\nRelated prior group-log path(s):\n{shown}"
        label_text = (
            f"Search path [{volume_label}] {path_name} overlaps {related_count} existing group log entry/entries.\n\n"
            "Skip aborts inventory for this path.\n"
            "Re-inventory scans this path now and replaces prior output for this path/subtree."
            f"{detail}"
        )
        ttk.Label(dialog, text=label_text, padding=12, justify="left").grid(row=0, column=0, columnspan=2, sticky="w")

        def choose(action):
            result["action"] = normalize_volume_action(action)
            try:
                dialog.grab_release()
            except tk.TclError:
                pass
            dialog.destroy()

        ttk.Button(dialog, text="Skip", command=lambda: choose("skip")).grid(row=1, column=0, padx=8, pady=(0, 12))
        ttk.Button(dialog, text="Re-inventory", command=lambda: choose("re-inventory")).grid(row=1, column=1, padx=8, pady=(0, 12))
        # Closing the prompt must not initiate a destructive re-inventory.
        dialog.protocol("WM_DELETE_WINDOW", lambda: choose("skip"))
        dialog.wait_visibility()
        dialog.focus_force()
        dialog.wait_window()
        return result["action"]

    def _ask_multiple_existing_path_actions(self, collisions):
        result = {item.get("item_index", idx): "skip" for idx, item in enumerate(collisions)}
        variables = {}
        dialog = tk.Toplevel(self.root)
        dialog.title(versioned_title("Existing TLO Inventory"))
        dialog.transient(self.root)
        dialog.grab_set()
        dialog.resizable(True, True)
        ttk.Label(
            dialog,
            text="Some queued search paths overlap existing group logs. Choose Skip or Re-inventory for each path.",
            padding=12,
            justify="left",
        ).grid(row=0, column=0, columnspan=3, sticky="w")

        for row, item in enumerate(collisions, start=1):
            key = item.get("item_index", row - 1)
            var = tk.StringVar(value="skip")
            variables[key] = var
            volume_label = item.get("volume", "")
            path_name = item.get("path", "")
            related_count = item.get("related_count", 0)
            ttk.Label(dialog, text=f"[{volume_label}] {path_name}\n{related_count} related group-log entry/entries", justify="left").grid(row=row, column=0, sticky="w", padx=12, pady=4)
            ttk.Radiobutton(dialog, text="Skip", variable=var, value="skip").grid(row=row, column=1, sticky="w", padx=8, pady=4)
            ttk.Radiobutton(dialog, text="Re-inventory", variable=var, value="reinventory").grid(row=row, column=2, sticky="w", padx=8, pady=4)

        def choose():
            for key, var in variables.items():
                result[key] = normalize_volume_action(var.get())
            try:
                dialog.grab_release()
            except tk.TclError:
                pass
            dialog.destroy()

        ttk.Button(dialog, text="Continue", command=choose).grid(row=len(collisions) + 1, column=0, columnspan=3, pady=(8, 12))
        dialog.protocol("WM_DELETE_WINDOW", choose)
        dialog.wait_visibility()
        dialog.focus_force()
        dialog.wait_window()
        return result

    def _show_copy_capacity_alert_threadsafe(self, message):
        done = threading.Event()

        def show():
            try:
                messagebox.showerror(_dialog_title("TLO copy destination capacity"), str(message), parent=self.root)
            finally:
                done.set()

        try:
            self.root.after(0, show)
            done.wait()
        except Exception:
            done.set()

    def _start(self):
        if getattr(self, "reverse_active", False):
            messagebox.showwarning("TLO Reverse", "Wait for Reverse to finish.", parent=self.root)
            return
        if self._tag_is_running():
            messagebox.showwarning(
                _dialog_title("tlo-main"),
                "Tag is running. Full Inventory cannot be started until Tag finishes.",
                parent=self.root,
            )
            return
        if self._inventory_is_running():
            messagebox.showinfo(_dialog_title("tlo-main"), "Full Inventory is already running.", parent=self.root)
            return
        if self._updater_is_open():
            messagebox.showwarning(
                _dialog_title("tlo-main"),
                "Add Shows is open. Full Inventory cannot be started while Add Shows is open.",
                parent=self.root,
            )
            self._focus_active_updater()
            return
        try:
            tlo_home = self._resolve_gui_tlo_home(error_type=ValueError)
            search_status = validate_search_path(self.vars["search_path_override"].get(), tlo_home)
            if not search_status.valid:
                raise ValueError(search_status.message)
            config = self._build_config()
            config.volume_action_callback = self._ask_existing_volume_action_threadsafe
            config.inventory_loss_callback = self._confirm_inventory_loss
            config.storage_legacy_callback = self._confirm_legacy_storage
        except _InventoryStartCancelled:
            return
        except Exception as exc:
            messagebox.showerror(_dialog_title("tlo-main"), str(exc), parent=self.root)
            return
        dry_run = bool(self.dry_run_var.get())
        if not self._review_inventory_operation(config, dry_run=dry_run):
            return
        if dry_run:
            PreviewWindow(self.root, config, operation="Full Inventory Dry Run")
            return
        clear_cancel_request()
        clear_pause()
        config.cancel_requested = False
        self.output.delete("1.0", tk.END)
        self.current_config = config
        self.inventory_monitor = RunMonitor("Full Inventory")
        self.inventory_issues = []
        self._inventory_exit_code = None
        self.full_inventory_active = True
        self.active_main_operation = "Full Inventory"
        self._update_main_action_states()
        self._update_progress_display()
        try:
            _start_activity_indicator(self.progress_bar)
        except tk.TclError:
            pass
        self.queue.put("Inventory request accepted; preparing inventory roots.\n")

        def target():
            old_out, old_err = sys.stdout, sys.stderr
            writer = _QueueWriter(self.queue)
            sys.stdout = writer
            sys.stderr = writer
            exit_code = 1
            try:
                exit_code = run_inventory(config)
            except Exception as exc:
                self.queue.put(f"ERROR: {exc}\n")
                exit_code = 1
            finally:
                sys.stdout = old_out
                sys.stderr = old_err
                if not schedule_tk_after(self.root, 0, lambda: self._finish_inventory_thread(exit_code)):
                    self.full_inventory_active = False
                    self.worker = None

        self.worker = threading.Thread(target=target, daemon=True)
        self.worker.start()

    def _drain(self):
        self._consume_inventory_queue()
        self.root.after(100, self._drain)



class RedundancyGroupsWindow:
    """Editor for ordered equivalent-volume declarations used by Copy Requests."""

    def __init__(self, app, tlo_home):
        self.app = app
        self.tlo_home = os.path.abspath(tlo_home)
        self.window = tk.Toplevel(app.root)
        self.window.title(versioned_title("TLO Redundancy Groups"))
        self.window.geometry("760x430")
        self.window.minsize(650, 340)
        self.window.protocol("WM_DELETE_WINDOW", self._close)
        self.app.active_redundancy_window = self

        frame = ttk.Frame(self.window, padding=10)
        frame.pack(fill="both", expand=True)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(2, weight=1)

        ttk.Label(
            frame,
            text=(
                "Declare one equivalent-volume group per line. Left-to-right order is source precedence: "
                "A = B = C uses A first, then B, then C. Enter visible volume labels or currently accessible "
                "volume/root paths. Paths with spaces do not require quotes."
            ),
            wraplength=720,
            justify="left",
        ).grid(row=0, column=0, sticky="ew", pady=(0, 6))
        ttk.Label(
            frame,
            text="Example: Juke3 = Back-up3 = Back-up3a",
        ).grid(row=1, column=0, sticky="w", pady=(0, 6))

        self.editor = scrolledtext.ScrolledText(frame, width=86, height=16, wrap="none")
        self.editor.grid(row=2, column=0, sticky="nsew")
        try:
            groups = load_redundancy_groups(self.tlo_home)
            self.editor.insert("1.0", canonical_redundancy_text(groups))
        except Exception as exc:
            messagebox.showerror(_dialog_title("Redundancy Groups"), str(exc), parent=self.window)

        ttk.Label(
            frame,
            text=f"Saved in: {redundancy_path(self.tlo_home)}",
        ).grid(row=3, column=0, sticky="w", pady=(6, 4))

        buttons = ttk.Frame(frame)
        buttons.grid(row=4, column=0, sticky="e")
        ttk.Button(buttons, text="Save", command=self._save).grid(row=0, column=0, padx=4)
        ttk.Button(buttons, text="Close", command=self._close).grid(row=0, column=1, padx=(4, 0))
        self.window.transient(app.root)
        try:
            self.window.focus_force()
        except tk.TclError:
            pass

    def _save(self):
        try:
            groups = save_redundancy_text(self.tlo_home, self.editor.get("1.0", "end"))
        except RedundancyError as exc:
            messagebox.showerror(_dialog_title("Redundancy Groups"), str(exc), parent=self.window)
            return
        except Exception as exc:
            messagebox.showerror(_dialog_title("Redundancy Groups"), f"Cannot save Redundancy Groups: {exc}", parent=self.window)
            return
        # Normalize path entries to their resolved visible labels so the saved
        # declaration remains stable after drive letters or mount points change.
        self.editor.delete("1.0", "end")
        self.editor.insert("1.0", canonical_redundancy_text(groups))
        messagebox.showinfo(
            _dialog_title("Redundancy Groups"),
            f"Saved {len(groups)} redundancy group(s). Copy Requests will use each group's left-to-right precedence.",
            parent=self.window,
        )

    def _close(self):
        try:
            self.app.active_redundancy_window = None
        except Exception:
            pass
        try:
            self.window.destroy()
        except tk.TclError:
            pass
        try:
            self.app._update_main_action_states()
        except Exception:
            pass


class CopyRequestsWindow:
    """Persistent Copy Request manager for multi-volume, multi-day transfers."""

    def __init__(self, app, tlo_home):
        self.app = app
        self.root = app.root
        self.tlo_home = os.path.abspath(tlo_home)
        self.busy = False
        self.copy_cancel_event = threading.Event()
        self._copy_operation_cancellable = False
        self.window = tk.Toplevel(self.root)
        self.window.title(versioned_title("TLO Copy Requests"))
        self.window.geometry("980x500")
        self.window.minsize(820, 380)
        self.window.protocol("WM_DELETE_WINDOW", self._close)
        self.app.active_copy_requests_window = self

        frame = ttk.Frame(self.window, padding=10)
        frame.pack(fill="both", expand=True)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(1, weight=1)

        ttk.Label(
            frame,
            text=(
                "Copy Requests remain active across sessions and drive swaps. "
                "Connect source volumes, then Continue a request or Process All Active Requests."
            ),
            wraplength=930,
            justify="left",
        ).grid(row=0, column=0, sticky="ew", pady=(0, 8))

        columns = ("request", "destination", "completed", "waiting", "unmatched", "status")
        self.tree = ttk.Treeview(frame, columns=columns, show="headings", selectmode="browse")
        headings = {
            "request": "Request",
            "destination": "Destination",
            "completed": "Complete",
            "waiting": "Waiting",
            "unmatched": "Unmatched",
            "status": "Status",
        }
        widths = {"request": 170, "destination": 290, "completed": 75, "waiting": 75, "unmatched": 80, "status": 210}
        for column in columns:
            self.tree.heading(column, text=headings[column])
            self.tree.column(column, width=widths[column], anchor=("center" if column in {"completed", "waiting", "unmatched"} else "w"))
        scrollbar = ttk.Scrollbar(frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)
        self.tree.grid(row=1, column=0, sticky="nsew")
        scrollbar.grid(row=1, column=1, sticky="ns")
        self.tree.bind("<Double-1>", lambda _event: self._continue_selected())
        self.tree.bind("<<TreeviewSelect>>", lambda _event: self._sync_buttons())

        buttons = ttk.Frame(frame)
        buttons.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(10, 4))
        self.new_button = ttk.Button(buttons, text="New Request", command=self._new_request)
        self.new_button.grid(row=0, column=0, padx=(0, 4))
        self.continue_button = ttk.Button(buttons, text="Continue", command=self._continue_selected)
        self.continue_button.grid(row=0, column=1, padx=4)
        self.all_button = ttk.Button(buttons, text="Process All Active Requests", command=self._process_all)
        self.all_button.grid(row=0, column=2, padx=4)
        self.report_button = ttk.Button(buttons, text="View Report", command=self._view_report)
        self.report_button.grid(row=0, column=3, padx=4)
        self.close_request_button = ttk.Button(buttons, text="Close Request", command=self._close_selected_request)
        self.close_request_button.grid(row=0, column=4, padx=4)
        self.delete_button = ttk.Button(buttons, text="Delete Request", command=self._delete_selected)
        self.delete_button.grid(row=0, column=5, padx=4)
        self.cancel_copy_button = ttk.Button(buttons, text="Cancel Copy", command=self._cancel_copy)
        self.cancel_copy_button.grid(row=0, column=6, padx=4)
        ttk.Button(buttons, text="Exit", command=self._close).grid(row=0, column=7, padx=(12, 0))

        footer = ttk.Frame(frame)
        footer.grid(row=3, column=0, columnspan=2, sticky="ew", pady=(4, 0))
        footer.columnconfigure(0, weight=1)
        self.status_var = tk.StringVar(value="Ready")
        ttk.Label(footer, textvariable=self.status_var).grid(row=0, column=0, sticky="w")
        self.progress = ttk.Progressbar(footer, mode="indeterminate", length=180)
        self.progress.grid(row=0, column=1, sticky="e")

        self._refresh()
        self._sync_buttons()
        self.window.transient(self.root)
        try:
            self.window.focus_force()
        except tk.TclError:
            pass
        self.app._update_main_action_states()

    def _close(self):
        if self.busy:
            messagebox.showwarning(_dialog_title("Copy Requests"), "A Copy Request operation is still running.", parent=self.window)
            return
        try:
            self.window.destroy()
        finally:
            self.app.active_copy_requests_window = None
            self.app._update_main_action_states()

    def _selected_id(self):
        selection = self.tree.selection()
        return selection[0] if selection else ""

    def _selected_state(self):
        request_id = self._selected_id()
        if not request_id:
            return None
        try:
            return load_request(self.tlo_home, request_id)
        except Exception:
            return None

    def _refresh(self):
        selected = self._selected_id()
        for item in self.tree.get_children():
            self.tree.delete(item)
        for request_id, state in list_request_entries(self.tlo_home):
            summary = state.get("summary") if isinstance(state.get("summary"), dict) else {}
            completed = int(summary.get("completed", 0) or 0)
            waiting = int(summary.get("waiting", 0) or 0)
            unmatched = int(summary.get("unmatched", 0) or 0) + int(summary.get("invalid", 0) or 0)
            self.tree.insert(
                "",
                "end",
                iid=request_id,
                values=(
                    str(state.get("name", request_id)),
                    str(state.get("destination", "")),
                    completed,
                    waiting,
                    unmatched,
                    str(state.get("status", "In Progress")),
                ),
            )
        if selected and self.tree.exists(selected):
            self.tree.selection_set(selected)
        self._sync_buttons()

    def _set_busy(self, busy, message=""):
        self.busy = bool(busy)
        self.status_var.set(message or ("Working..." if busy else "Ready"))
        if busy:
            self.progress.start(ACTIVITY_INDICATOR_INTERVAL_MS)
        else:
            self.progress.stop()
        self._sync_buttons()

    def _sync_buttons(self):
        state = self._selected_state()
        has_selection = state is not None
        closed = bool(state and state.get("closed"))
        normal = "normal"
        disabled = "disabled"
        try:
            self.new_button.configure(state=(disabled if self.busy else normal))
            self.continue_button.configure(state=(normal if has_selection and not closed and not self.busy else disabled))
            self.report_button.configure(state=(normal if has_selection and not self.busy else disabled))
            self.close_request_button.configure(state=(normal if has_selection and not closed and not self.busy else disabled))
            self.delete_button.configure(state=(normal if has_selection and not self.busy else disabled))
            self.cancel_copy_button.configure(state=(normal if self.busy and self._copy_operation_cancellable else disabled))
            active_exists = any(not bool(item.get("closed")) for item in list_requests(self.tlo_home))
            self.all_button.configure(state=(normal if active_exists and not self.busy else disabled))
        except tk.TclError:
            pass

    def _cancel_copy(self):
        if self.busy and self._copy_operation_cancellable:
            self.copy_cancel_event.set()
            self.status_var.set("Cancelling after the current file...")
            self._sync_buttons()

    def _run_background(self, message, function, done_callback, *, cancellable=False):
        if self.busy:
            return
        self.copy_cancel_event.clear()
        self._copy_operation_cancellable = bool(cancellable)
        self._set_busy(True, message)

        def worker():
            value = None
            error = None
            try:
                value = function()
            except Exception as exc:  # noqa: BLE001 - worker boundary
                error = exc
            schedule_tk_after(self.window, 0, lambda: finish(value, error))

        def finish(value, error):
            self._copy_operation_cancellable = False
            self._set_busy(False)
            if error is not None:
                messagebox.showerror(_dialog_title("Copy Requests"), str(error), parent=self.window)
                self._refresh()
                return
            self._refresh()
            done_callback(value)

        threading.Thread(target=worker, daemon=True).start()

    def _new_request(self):
        dialog = tk.Toplevel(self.window)
        dialog.title(versioned_title("New Copy Request"))
        dialog.transient(self.window)
        dialog.grab_set()
        frame = ttk.Frame(dialog, padding=12)
        frame.pack(fill="both", expand=True)
        frame.columnconfigure(1, weight=1)
        request_var = tk.StringVar()
        destination_var = tk.StringVar()

        ttk.Label(frame, text="Path(s)").grid(row=0, column=0, sticky="w", padx=(0, 6), pady=5)
        request_entry = ttk.Entry(frame, textvariable=request_var, width=72)
        request_entry.grid(row=0, column=1, sticky="ew", pady=5)

        def browse_request_files():
            selected = filedialog.askopenfilenames(
                parent=dialog,
                title="Select Copy Request text file(s)",
                filetypes=[("Text files", "*.txt")],
            )
            if selected:
                request_var.set(append_search_path_values(request_var.get(), list(selected)))

        ttk.Button(
            frame,
            text="Browse .txt",
            command=browse_request_files,
        ).grid(row=0, column=2, padx=(6, 0), pady=5)

        ttk.Label(frame, text="Destination").grid(row=1, column=0, sticky="w", padx=(0, 6), pady=5)
        destination_entry = ttk.Entry(frame, textvariable=destination_var, width=72)
        destination_entry.grid(row=1, column=1, sticky="ew", pady=5)
        ttk.Button(
            frame,
            text="Browse",
            command=lambda: destination_var.set(filedialog.askdirectory(parent=dialog, title="Select Copy Request Destination") or destination_var.get()),
        ).grid(row=1, column=2, padx=(6, 0), pady=5)

        enable_search_path_folder_drop(
            request_entry,
            request_var,
            on_error=lambda message: messagebox.showerror(_dialog_title("New Copy Request"), message, parent=dialog),
        )
        enable_folder_path_drop(
            destination_entry,
            destination_var,
            field_label="Destination",
            on_error=lambda message: messagebox.showerror(_dialog_title("New Copy Request"), message, parent=dialog),
        )

        ttk.Label(
            frame,
            text=(
                "Path(s) accepts semicolon-separated request items, folders/paths, and .txt request files in any mix. "
                "Repeated drag/drop appends like the main Path(s) field. A .txt file uses the same blank-line/#/REM "
                "comment convention as toBeInventoried.txt; its usable lines are expanded and saved immediately, so the "
                "file is not needed again. A direct path ending in * expands immediately to matching folders: C:\\TLO* "
                "matches top-level folders whose names begin with TLO, while C:\\TLO\\* selects the immediate folders "
                "inside C:\\TLO without copying C:\\TLO itself. Request items may also be a complete Show Name, Artist, "
                "Artist plus yyyy-mm-dd, Artist plus yyyy-yyyy/yy-yy range, or a direct path/volume."
            ),
            wraplength=700,
            justify="left",
        ).grid(row=2, column=0, columnspan=3, sticky="w", pady=(6, 8))

        buttons = ttk.Frame(frame)
        buttons.grid(row=3, column=0, columnspan=3, sticky="e")

        def create():
            request_paths = request_var.get().strip()
            destination = destination_var.get().strip()
            try:
                state = create_or_open_request_paths(self.tlo_home, request_paths, destination)
            except Exception as exc:
                messagebox.showerror(_dialog_title("New Copy Request"), str(exc), parent=dialog)
                return
            request_id = str(state.get("request_id", ""))
            dialog.destroy()
            self._refresh()
            if self.tree.exists(request_id):
                self.tree.selection_set(request_id)
                self.tree.see(request_id)
            self._continue_id(request_id)

        ttk.Button(buttons, text="Create / Open", command=create).grid(row=0, column=0, padx=4)
        ttk.Button(buttons, text="Cancel", command=dialog.destroy).grid(row=0, column=1, padx=4)
        request_entry.focus_set()

    def _prepare_request_for_continue(self, request_id):
        state = load_request(self.tlo_home, request_id)
        if bool(state.get("closed")):
            raise CopyRequestError("This Copy Request is Closed.")
        source_state = source_request_change_state(self.tlo_home, state)
        if source_state == "changed":
            choice = messagebox.askyesnocancel(
                _dialog_title("Copy Request Changed"),
                "The original request file has changed since this Copy Request was created.\n\n"
                "Yes = Update Request from the changed file\n"
                "No = Continue with the saved request\n"
                "Cancel = Do nothing",
                parent=self.window,
            )
            if choice is None:
                return None
            if choice:
                state = update_request_from_source(self.tlo_home, state)
        elif source_state == "missing":
            messagebox.showinfo(
                _dialog_title("Copy Request"),
                "The original request file is not currently available. TLO will continue using its saved copy of the request.",
                parent=self.window,
            )
        return state

    def _continue_selected(self):
        request_id = self._selected_id()
        if request_id:
            self._continue_id(request_id)

    def _continue_id(self, request_id):
        try:
            state = self._prepare_request_for_continue(request_id)
        except Exception as exc:
            messagebox.showerror(_dialog_title("Copy Requests"), str(exc), parent=self.window)
            return
        if state is None:
            return
        self._run_background(
            f"Previewing {state.get('name', request_id)}...",
            lambda: preview_request(self.tlo_home, request_id),
            lambda value: self._show_preview(request_id, *value),
        )

    def _show_preview(self, request_id, evaluation, required_bytes, free_bytes, preflight_errors):
        dialog = tk.Toplevel(self.window)
        dialog.title(versioned_title(f"Copy Request Preview - {evaluation.name}"))
        dialog.transient(self.window)
        frame = ttk.Frame(dialog, padding=10)
        frame.pack(fill="both", expand=True)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)
        output = scrolledtext.ScrolledText(frame, width=100, height=28, wrap="word")
        output.grid(row=0, column=0, sticky="nsew")
        lines = [
            f"Request: {evaluation.name}",
            f"Destination: {evaluation.destination}",
            f"Status: {evaluation.status}",
            "",
            f"Request items: {len(evaluation.items)}",
            f"Unique shows matched: {len(evaluation.matched_shows)}",
            f"Already completed shows: {len(evaluation.completed_shows)}",
            f"Already completed direct items: {len(evaluation.completed_direct_items)}",
            f"Available matched shows: {len(evaluation.available)}",
            f"Available direct path/volume items: {len(evaluation.direct_available)}",
            f"Waiting matched shows: {len(evaluation.waiting)}",
            f"Waiting direct path/volume items: {len(evaluation.direct_waiting)}",
            f"Stale/missing source folders on connected volumes: {len(evaluation.stale_missing)}",
            f"Unmatched request items: {len(evaluation.unmatched_items)}",
            f"Invalid request items: {len(evaluation.invalid_items)}",
            "",
            f"Space required for copies planned this pass: {format_bytes(required_bytes)}",
            f"Destination free space: {format_bytes(free_bytes)}",
        ]
        if required_bytes > free_bytes:
            lines.extend(["", "INSUFFICIENT FREE SPACE: no folders will be copied until the entire current pass fits."])
        if evaluation.preview_notes:
            lines.extend(["", "NOTES"] + list(evaluation.preview_notes))
        if preflight_errors:
            lines.extend(["", "PREFLIGHT ISSUES"])
            for show, error in preflight_errors:
                lines.append(f"{show}: {error}")
        lines.extend(["", "BEST VOLUMES TO CONNECT NEXT"])
        if evaluation.volume_opportunities:
            for volume, count in evaluation.volume_opportunities.items():
                lines.append(f"{volume}: {count} remaining show(s)")
        else:
            lines.append("None")
        if evaluation.unmatched_items:
            lines.extend(["", "UNMATCHED REQUEST ITEMS"] + evaluation.unmatched_items)
        if evaluation.invalid_items:
            lines.extend(["", "INVALID REQUEST ITEMS"])
            lines.extend(f"{raw}: {error}" for raw, error in evaluation.invalid_items.items())
        output.insert("1.0", "\n".join(lines))
        output.configure(state="disabled")

        buttons = ttk.Frame(frame)
        buttons.grid(row=1, column=0, sticky="e", pady=(8, 0))
        can_copy = bool(evaluation.available or evaluation.direct_available) and required_bytes <= free_bytes and evaluation.status != STATUS_CLOSED

        def start_copy():
            stale = destination_stale_lock_details(evaluation.destination)
            if stale:
                host = str(stale.get("hostname", "another computer"))
                age_hours = float(stale.get("age_seconds", 0.0) or 0.0) / 3600.0
                if not messagebox.askyesno(
                    _dialog_title("Clear Stale Copy Request Lock"),
                    f"A stale Copy Request lock from {host} was found on the destination.\n\n"
                    f"Approximate age: {age_hours:.1f} hours.\n\nClear this stale lock and continue?",
                    default=messagebox.NO, parent=dialog,
                ):
                    return
                if not clear_destination_stale_lock(evaluation.destination):
                    messagebox.showerror(_dialog_title("Copy Request"), "The stale destination lock could not be cleared.", parent=dialog)
                    return
            dialog.destroy()
            self._run_background(
                f"Copying available shows for {evaluation.name}...",
                lambda: copy_available(self.tlo_home, request_id, cancel_check=self.copy_cancel_event.is_set),
                self._copy_finished,
                cancellable=True,
            )

        ttk.Button(buttons, text="Copy Available", command=start_copy, state=("normal" if can_copy else "disabled")).grid(row=0, column=0, padx=4)
        ttk.Button(buttons, text="View Report", command=lambda: self._view_report_id(request_id)).grid(row=0, column=1, padx=4)
        ttk.Button(buttons, text="Close", command=dialog.destroy).grid(row=0, column=2, padx=4)

    def _copy_finished(self, result):
        message = (
            f"Copied: {len(result.copied)}\n"
            f"Already satisfied: {len(result.already_satisfied)}\n"
            f"Failures: {len(result.failures)}\n"
            f"Status: {result.status}"
        )
        if result.cancelled:
            message += "\n\nCancelled. Completed folders remain complete; the request remains Open for a later Continue pass."
        if result.insufficient_space:
            message += "\n\nNo folders were copied because the destination did not have enough free space for the entire current pass."
        messagebox.showinfo(_dialog_title("Copy Request"), message, parent=self.window)
        self._refresh()

    def _process_all(self):
        states = [state for state in list_requests(self.tlo_home) if not bool(state.get("closed"))]
        if not states:
            return
        for state in states:
            source_state = source_request_change_state(self.tlo_home, state)
            if source_state == "changed":
                choice = messagebox.askyesnocancel(
                    _dialog_title("Copy Request Changed"),
                    f"{state.get('name')} has changed.\n\nYes = Update it before processing all requests\nNo = Use the saved request\nCancel = Abort Process All",
                    parent=self.window,
                )
                if choice is None:
                    return
                if choice:
                    try:
                        update_request_from_source(self.tlo_home, state)
                    except Exception as exc:
                        messagebox.showerror(_dialog_title("Copy Requests"), str(exc), parent=self.window)
                        return
        for state in states:
            destination = os.path.abspath(str(state.get("destination", "") or ""))
            stale = destination_stale_lock_details(destination)
            if not stale:
                continue
            host = str(stale.get("hostname", "another computer"))
            age_hours = float(stale.get("age_seconds", 0.0) or 0.0) / 3600.0
            if not messagebox.askyesno(
                _dialog_title("Clear Stale Copy Request Lock"),
                f"A stale Copy Request lock from {host} was found on:\n{destination}\n\n"
                f"Approximate age: {age_hours:.1f} hours.\n\nClear this stale lock before Process All?",
                default=messagebox.NO, parent=self.window,
            ):
                return
            if not clear_destination_stale_lock(destination):
                messagebox.showerror(_dialog_title("Copy Requests"), f"Could not clear stale lock on {destination}.", parent=self.window)
                return
        if not messagebox.askyesno(
            _dialog_title("Process All Active Requests"),
            f"Process {len(states)} active Copy Request(s) against the volumes that are connected now?\n\nEach request performs its own complete free-space preflight before copying.",
            default=messagebox.NO, parent=self.window,
        ):
            return

        def run_all():
            results = []
            for state in states:
                request_id = str(state.get("request_id", ""))
                try:
                    if self.copy_cancel_event.is_set():
                        break
                    results.append((request_id, copy_available(self.tlo_home, request_id, cancel_check=self.copy_cancel_event.is_set), None))
                except Exception as exc:  # noqa: BLE001 - continue independent requests
                    results.append((request_id, None, exc))
            return results

        def done(results):
            copied = sum(len(result.copied) for _rid, result, error in results if result is not None and error is None)
            failures = sum(len(result.failures) for _rid, result, error in results if result is not None and error is None)
            request_errors = sum(1 for _rid, _result, error in results if error is not None)
            messagebox.showinfo(
                _dialog_title("Process All Active Requests"),
                f"Requests processed: {len(results)}\nFolders copied: {copied}\nCopy failures: {failures}\nRequest-level errors: {request_errors}",
                default=messagebox.NO, parent=self.window,
            )
            self._refresh()

        self._run_background("Processing all active Copy Requests...", run_all, done, cancellable=True)

    def _view_report(self):
        request_id = self._selected_id()
        if request_id:
            self._view_report_id(request_id)

    def _view_report_id(self, request_id):
        path_name = os.path.join(request_dir(self.tlo_home, request_id), "latest-report.txt")
        if not os.path.isfile(path_name):
            messagebox.showinfo(_dialog_title("Copy Request Report"), "No report has been generated for this request yet.", parent=self.window)
            return
        try:
            with open(path_name, "r", encoding="utf-8", errors="replace") as infile:
                text = infile.read(2 * 1024 * 1024 + 1)
            if len(text) > 2 * 1024 * 1024:
                text = text[: 2 * 1024 * 1024] + "\n\n[Report display truncated at 2 MiB.]\n"
        except OSError as exc:
            messagebox.showerror(_dialog_title("Copy Request Report"), str(exc), parent=self.window)
            return
        report = tk.Toplevel(self.window)
        report.title(versioned_title("Copy Request Report"))
        view = scrolledtext.ScrolledText(report, width=110, height=36, wrap="word")
        view.pack(fill="both", expand=True, padx=8, pady=8)
        view.insert("1.0", text)
        view.configure(state="disabled")
        ttk.Button(report, text="Close", command=report.destroy).pack(pady=(0, 8))

    def _close_selected_request(self):
        state = self._selected_state()
        if not state:
            return
        request_id = str(state.get("request_id", ""))
        if not messagebox.askyesno(
            _dialog_title("Close Copy Request"),
            "Close this request? Closed requests are kept for history but are not processed again. Copied music is not changed.",
            default=messagebox.NO, parent=self.window,
        ):
            return
        try:
            close_request(self.tlo_home, request_id)
        except Exception as exc:
            messagebox.showerror(_dialog_title("Copy Requests"), str(exc), parent=self.window)
        self._refresh()

    def _delete_selected(self):
        request_id = self._selected_id()
        if not request_id:
            return
        if not messagebox.askyesno(
            _dialog_title("Delete Copy Request"),
            "Delete this request's TLO state and report history?\n\nThis does NOT delete any copied music.",
            default=messagebox.NO, parent=self.window,
        ):
            return
        try:
            delete_request(self.tlo_home, request_id)
        except Exception as exc:
            messagebox.showerror(_dialog_title("Copy Requests"), str(exc), parent=self.window)
        self._refresh()




class ManualUpdatesWindow:
    """User-directed folder-name and inventory corrections."""

    def __init__(self, parent_app, config):
        self.parent_app = parent_app
        self.config = config
        self._processing = False
        self.window = tk.Toplevel(parent_app.root)
        self.window.title("Manual Updates")
        parent_app.active_manual_updates_window = self
        parent_app._update_main_action_states()
        self.window.protocol("WM_DELETE_WINDOW", self._quit)
        self._build()

    def _build(self):
        frm = ttk.Frame(self.window, padding=10)
        frm.grid(sticky="nsew")
        self.window.columnconfigure(0, weight=1)
        self.window.rowconfigure(0, weight=1)
        frm.columnconfigure(1, weight=1)

        title_font = getattr(self.parent_app, "title_font", None) or tkfont.Font(size=12, weight="bold")
        header = ttk.Frame(frm)
        header.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 10))
        header.columnconfigure(0, weight=1)
        ttk.Label(header, text="Traders Little Organizer™ Manual Updates", font=title_font).grid(row=0, column=0, sticky="w")
        ttk.Label(header, text=f"TLOHome: {self.config.TLOHome}").grid(row=0, column=1, sticky="e", padx=(12, 0))

        self.original_var = tk.StringVar(value="")
        self.new_name_var = tk.StringVar(value="")
        self.update_tags_var = tk.BooleanVar(
            value=self.parent_app.preferences['manual_updates']['update_tags'])
        self.status_var = tk.StringVar(value="Ready")

        ttk.Label(frm, text="Original (to be edited)").grid(row=1, column=0, sticky="w", padx=(0, 8), pady=4)
        self.original_entry = ttk.Entry(frm, textvariable=self.original_var, width=66)
        self.original_entry.grid(row=1, column=1, sticky="ew", pady=4)

        ttk.Label(frm, text="New Name").grid(row=2, column=0, sticky="w", padx=(0, 8), pady=4)
        self.new_name_entry = ttk.Entry(frm, textvariable=self.new_name_var, width=66)
        self.new_name_entry.grid(row=2, column=1, sticky="ew", pady=4)

        self.update_tags_check = ttk.Checkbutton(frm, text="Update Tags", variable=self.update_tags_var)
        self.update_tags_check.grid(row=3, column=1, sticky="w", pady=(4, 2))

        buttons = ttk.Frame(frm)
        buttons.grid(row=4, column=0, columnspan=2, sticky="w", pady=(8, 4))
        self.save_button = ttk.Button(buttons, text="Apply Changes", command=self._save)
        self.save_button.grid(row=0, column=0, padx=(0, 6))
        self.quit_button = ttk.Button(buttons, text="Close", command=self._quit)
        self.quit_button.grid(row=0, column=1, padx=6)
        ttk.Label(frm, textvariable=self.status_var, justify="left", wraplength=900).grid(
            row=5, column=0, columnspan=2, sticky="w", pady=(6, 0)
        )
        ttk.Label(frm, text="Bulk .txt: Original full folder path ::: New full folder path "
                  "(one rename or same-filesystem move per line). "
                  "Legacy: Original path ----> New Name.",
                  wraplength=760, justify="left").grid(
            row=6, column=0, columnspan=2, sticky="w", pady=(4, 0))

        self.original_var.trace_add("write", self._original_changed)
        self._original_drop = enable_single_folder_or_txt_drop(
            self.original_entry,
            self.original_var,
            field_label="Original",
            on_error=lambda msg: messagebox.showwarning(_dialog_title("Manual Updates"), msg, parent=self.window),
        )
        self._new_drop = enable_leaf_folder_drop(
            self.new_name_entry,
            self.new_name_var,
            enabled_callback=self._new_name_drop_enabled,
            field_label="New Name",
            on_error=lambda msg: messagebox.showwarning(_dialog_title("Manual Updates"), msg, parent=self.window),
        )
        self._original_changed()

    def _new_name_drop_enabled(self):
        value = strip_optional_quotes(self.original_var.get())
        # New Name accepts one dropped folder independently of Original.
        # It is disabled only for batch .txt Manual Updates, where New Name
        # comes from each control-file line instead of this entry.
        return not value.lower().endswith(".txt")

    def _original_changed(self, *_args):
        value = strip_optional_quotes(self.original_var.get())
        is_txt = value.lower().endswith(".txt")
        try:
            self.new_name_entry.configure(state=("disabled" if is_txt else "normal"))
        except tk.TclError:
            pass
        if is_txt:
            self.new_name_var.set("")

    def _set_processing(self, active: bool):
        self._processing = active
        state = "disabled" if active else "normal"
        try:
            self.save_button.configure(state=state)
            self.quit_button.configure(state=state)
            self.original_entry.configure(state=state)
            self.update_tags_check.configure(state=state)
            if not strip_optional_quotes(self.original_var.get()).lower().endswith(".txt"):
                self.new_name_entry.configure(state=state)
        except tk.TclError:
            pass

    def _prompt_unidentified_destination(self, new_name: str):
        result = {"path": ""}
        dialog = tk.Toplevel(self.window)
        dialog.title("Where is the unidentified show going?")
        dialog.transient(self.window)
        dialog.grab_set()
        frame = ttk.Frame(dialog, padding=10)
        frame.grid(sticky="nsew")
        dialog.columnconfigure(0, weight=1)
        dialog.rowconfigure(0, weight=1)
        frame.columnconfigure(1, weight=1)

        title_font = getattr(self.parent_app, "title_font", None) or tkfont.Font(size=12, weight="bold")
        header = ttk.Frame(frame)
        header.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 10))
        header.columnconfigure(0, weight=1)
        ttk.Label(
            header,
            text="Traders Little Organizer™ Where is the unidentified show going?",
            font=title_font,
        ).grid(row=0, column=0, sticky="w")
        ttk.Label(header, text=f"TLOHome: {self.config.TLOHome}").grid(
            row=0, column=1, sticky="e", padx=(12, 0)
        )

        path_var = tk.StringVar(value="")
        ttk.Label(frame, text="Path").grid(row=1, column=0, sticky="w", padx=(0, 8), pady=4)
        path_entry = ttk.Entry(frame, textvariable=path_var, width=66)
        path_entry.grid(row=1, column=1, sticky="ew", pady=4)
        ttk.Label(
            frame,
            text=(
                f"Drop or enter either the destination parent folder or the already-renamed '{new_name}' folder. "
                "TLO will not move or rename anything."
            ),
            justify="left",
            wraplength=760,
        ).grid(row=2, column=0, columnspan=2, sticky="w", pady=(4, 8))

        enable_folder_path_drop(
            path_entry,
            path_var,
            field_label="Path",
            on_error=lambda msg: messagebox.showwarning(
                _dialog_title("Where is the unidentified show going?"), msg, parent=dialog
            ),
        )

        buttons = ttk.Frame(frame)
        buttons.grid(row=3, column=0, columnspan=2, sticky="e", pady=(6, 0))

        def close(accept=False):
            if accept:
                value = path_var.get().strip()
                if not value:
                    messagebox.showerror(
                        _dialog_title("Where is the unidentified show going?"),
                        "Path is required.",
                        parent=dialog,
                    )
                    return
                result["path"] = value
            try:
                dialog.grab_release()
            except tk.TclError:
                pass
            dialog.destroy()

        ttk.Button(buttons, text="Continue", command=lambda: close(True)).grid(row=0, column=0, padx=4)
        ttk.Button(buttons, text="Cancel", command=lambda: close(False)).grid(row=0, column=1, padx=4)
        dialog.protocol("WM_DELETE_WINDOW", lambda: close(False))
        dialog.wait_visibility()
        path_entry.focus_set()
        dialog.wait_window()
        return result["path"]

    def _collect_unidentified_destinations_for_file(self, path_name: str):
        destinations = {}
        for item in parse_manual_updates_file(path_name):
            if item.destination_path:
                continue  # Explicit full path: TLO performs the move itself.
            kind = manual_update_source_kind(self.config.TLOHome, item.original_path)
            if kind != "unidentified":
                continue
            destination = self._prompt_unidentified_destination(item.new_name)
            if not destination:
                return None
            destinations[item.line_number] = destination
        return destinations

    def _save(self):
        if self._processing:
            return
        dry_var = getattr(self.parent_app, 'dry_run_var', None)
        if dry_var is not None and bool(dry_var.get()):
            messagebox.showwarning(_dialog_title("Manual Updates"),
                                   "Dry Run is selected in the main window. Manual Updates will not rename folders, write tags, or alter catalog files. Clear Dry Run before applying changes.",
                                   parent=self.window)
            return
        original = strip_optional_quotes(self.original_var.get())
        if not original:
            messagebox.showerror(_dialog_title("Manual Updates"), "Original is required.", parent=self.window)
            return
        is_file = original.lower().endswith(".txt")
        new_name = self.new_name_var.get().strip()
        if not is_file and not new_name:
            messagebox.showerror(_dialog_title("Manual Updates"), "New Name is required for a folder update.", parent=self.window)
            return
        unidentified_destinations = {}
        unidentified_destination = ""
        update_tags = bool(self.update_tags_var.get())
        try:
            if is_file:
                collected = self._collect_unidentified_destinations_for_file(original)
                if collected is None:
                    return
                unidentified_destinations = collected
            else:
                source_kind = manual_update_source_kind(self.config.TLOHome, original)
                if source_kind == "unidentified":
                    unidentified_destination = self._prompt_unidentified_destination(new_name)
                    if not unidentified_destination:
                        return
        except Exception as exc:
            messagebox.showerror(_dialog_title("Manual Updates"), str(exc), parent=self.window)
            return

        self._set_processing(True)
        self.status_var.set("Applying manual inventory update...")

        def worker():
            result = None
            error = None
            try:
                with inventory_operation_lock(self.config.TLOHome):
                    if is_file:
                        result = apply_manual_updates_file(
                        self.config,
                        original,
                        unidentified_destinations=unidentified_destinations,
                        update_tags=update_tags,
                    )
                    elif unidentified_destination:
                        result = apply_unidentified_manual_update(
                            self.config, original, new_name, unidentified_destination,
                            update_tags=update_tags,
                        )
                    else:
                        result = apply_folder_manual_update(
                            self.config, original, new_name, update_tags=update_tags
                        )
            except Exception as exc:  # noqa: BLE001 - report at GUI boundary
                error = exc
            schedule_tk_after(self.window, 0, lambda: self._finish_save(is_file, result, error))

        threading.Thread(target=worker, daemon=True).start()

    def _finish_save(self, is_file, result, error):
        self._set_processing(False)
        if error is not None:
            self.status_var.set("Manual update failed.")
            messagebox.showerror(_dialog_title("Manual Updates"), str(error), parent=self.window)
            return
        if is_file:
            updated = int((result or {}).get("updated", 0))
            errors = list((result or {}).get("errors", []) or [])
            tag_warnings = list((result or {}).get("tag_warnings", []) or [])
            if errors:
                detail = "\n".join(
                    f"Line {item.get('line')}: {item.get('error')}" for item in errors[:12]
                )
                self.status_var.set(f"Updated {updated}; {len(errors)} failed.")
                messagebox.showwarning(
                    _dialog_title("Manual Updates"),
                    f"Updated {updated} folder(s); {len(errors)} failed.\n\n{detail}",
                    parent=self.window,
                )
            elif tag_warnings:
                detail = "\n".join(str(item) for item in tag_warnings[:12])
                self.status_var.set(f"Updated {updated}; tag update warnings: {len(tag_warnings)}.")
                messagebox.showwarning(
                    _dialog_title("Manual Updates"),
                    f"Updated {updated} folder(s); tag updates reported {len(tag_warnings)} warning(s).\n\n{detail}",
                    parent=self.window,
                )
            else:
                self.status_var.set(f"Updated {updated} folder(s).")
                messagebox.showinfo(_dialog_title("Manual Updates"), f"Updated {updated} folder(s).", parent=self.window)
        else:
            new_path = (result or {}).get("new_path", "")
            tag_warnings = list((result or {}).get("tag_warnings", []) or [])
            self.status_var.set(f"Updated inventory: {new_path}")
            self.original_var.set(str(new_path or ""))
            self.new_name_var.set("")
            if tag_warnings:
                detail = "\n".join(str(item) for item in tag_warnings[:12])
                messagebox.showwarning(
                    _dialog_title("Manual Updates"),
                    f"Folder and inventory updated, but tag updating reported {len(tag_warnings)} warning(s).\n\n{detail}",
                    parent=self.window,
                )
            else:
                messagebox.showinfo(_dialog_title("Manual Updates"), "Folder and inventory updated.", parent=self.window)

    def _quit(self):
        if self._processing:
            return
        if getattr(self.parent_app, "active_manual_updates_window", None) is self:
            self.parent_app.active_manual_updates_window = None
        try:
            self.window.destroy()
        except tk.TclError:
            pass
        self.parent_app._update_main_action_states()


class AddToInventoryWindow:
    def __init__(self, parent_app, config):
        self.parent_app = parent_app
        self.config = config
        self.child_windows = []
        self._processing = False
        self._processing_thread = None
        self._close_after_processing = False
        self._finish_notice_shown = False
        self._started_at = None
        self._elapsed_after_id = None
        self._add_shows_events = queue.SimpleQueue()
        self.window = tk.Toplevel(parent_app.root)
        parent_app.active_updater_window = self
        parent_app._update_main_action_states()
        self.window.title(UPDATER_DISPLAY_VERSION)
        self.window.protocol("WM_DELETE_WINDOW", self._request_exit)
        self._build()
        self._refresh_volume_validation()
        self._refresh_elapsed_display()

    def _build(self):
        frm = ttk.Frame(self.window, padding=10)
        frm.grid(sticky="nsew")
        self.window.columnconfigure(0, weight=1)
        self.window.rowconfigure(0, weight=1)
        frm.columnconfigure(1, weight=1)

        title_font = getattr(self.parent_app, "title_font", None) or tkfont.Font(size=12, weight="bold")
        ttk.Label(frm, text=UPDATER_TITLE, font=title_font).grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 10))

        self.search_path_var = tk.StringVar(value=os.path.join(self.config.TLOHome, "readyForXfer"))
        self.volume_var = tk.StringVar(value=getattr(self.config, "current_volume_label", "") or "")
        self.check_dups_var = tk.BooleanVar(
            value=self.parent_app.preferences['add_new_shows']['check_for_duplicates'])
        self.volume_status_var = tk.StringVar(value="")
        self.status_var = tk.StringVar(value="Ready")
        self.elapsed_var = tk.StringVar(value="Elapsed: 0:00")
        self.add_shows_progress_var = tk.StringVar(value="")

        ttk.Label(frm, text="Search Path").grid(row=1, column=0, sticky="w", padx=(0, 8), pady=4)
        self.search_path_entry = ttk.Entry(frm, textvariable=self.search_path_var, width=56)
        self.search_path_entry.grid(row=1, column=1, columnspan=2, sticky="ew", pady=4)
        self.search_path_drop_status = enable_folder_path_drop(
            self.search_path_entry,
            self.search_path_var,
            field_label="Search Path",
            on_error=lambda msg: messagebox.showwarning(_dialog_title("TLO Inventory Updater"), msg, parent=self.window),
        )

        ttk.Label(frm, text="Current Backup/Storage Drive and Volume").grid(row=2, column=0, sticky="w", padx=(0, 8), pady=4)
        ttk.Entry(frm, textvariable=self.volume_var, width=56).grid(row=2, column=1, columnspan=2, sticky="ew", pady=4)
        self.volume_status_label = ttk.Label(frm, textvariable=self.volume_status_var, justify="left", wraplength=850)
        self.volume_status_label.grid(row=3, column=0, columnspan=3, sticky="w", pady=(0, 4))
        ttk.Checkbutton(frm, text="Check For Duplicates", variable=self.check_dups_var).grid(row=4, column=0, sticky="w", pady=(4, 1))
        buttons = ttk.Frame(frm)
        buttons.grid(row=5, column=0, columnspan=3, sticky="w", pady=(6, 0))
        self.process_new_button = ttk.Button(buttons, text="Process New Shows", command=self._process_new_shows)
        self.process_new_button.grid(row=0, column=0, padx=(0, 6))
        self.process_dups_button = ttk.Button(buttons, text="Process Potential\nDuplicate/Upgrades", command=self._process_duplicates)
        self.process_dups_button.grid(row=0, column=1, padx=6)
        self.exit_button = ttk.Button(buttons, text="Exit", command=self._request_exit)
        self.exit_button.grid(row=0, column=2, padx=6)

        status_box = ttk.LabelFrame(frm, text="Current Operation", padding=8)
        status_box.grid(row=6, column=0, columnspan=3, sticky="ew", pady=(12, 0))
        status_box.columnconfigure(0, weight=1)
        ttk.Label(status_box, textvariable=self.status_var, justify="left", wraplength=900).grid(row=0, column=0, sticky="w")
        ttk.Label(status_box, textvariable=self.elapsed_var).grid(row=0, column=1, sticky="e", padx=(12, 0))
        self.progress_bar = ttk.Progressbar(status_box, mode="indeterminate")
        self.progress_bar.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(6, 0))
        ttk.Label(status_box, textvariable=self.add_shows_progress_var, justify="left", wraplength=900).grid(
            row=2, column=0, columnspan=2, sticky="w", pady=(5, 0)
        )

        self.volume_var.trace_add("write", lambda *_args: self._refresh_volume_validation())

    def _current_main_checkbox_values(self):
        getter = getattr(self.parent_app, "_current_main_checkbox_values", None)
        if callable(getter):
            return getter()
        bool_vars = getattr(self.parent_app, "bool_vars", {}) or {}
        values = {field: bool(var.get()) for field, var in bool_vars.items()}
        dry_var = getattr(self.parent_app, "dry_run_var", None)
        values["dry_run"] = bool(dry_var.get()) if dry_var is not None else bool(getattr(self.config, "main_window_dry_run", False))
        return main_window_checkbox_values(values or self.config, dry_run=values["dry_run"])

    def _current_dry_run(self):
        return bool(self._current_main_checkbox_values()["dry_run"])

    def _refresh_config(self):
        values = self._current_main_checkbox_values()
        validate_compliant_rename_exclusivity(values)
        self.config.compliant = values["compliant"]
        self.config.compliant_artist_mode = "as-is" if values["as_is_artist_name"] else "master"
        self.config.as_is_artist_name = values["as_is_artist_name"]
        self.config.proper_grammar = bool(values.get("proper_grammar", False))
        self.config.deep_audio_check = bool(values.get("deep_audio_check", False))
        self.config.tag_during_inventory = values["tag_during_inventory"]
        # Add Shows stages material inside TLOHome and does not run either
        # Full Inventory copy mode. Preserve those main selections only for
        # the consistent review dialog.
        self.config.tag_copy_during_inventory = False
        self.config.tag_copy_destination = ""
        self.config.tag_copy_and_delete_path = ""
        self.config.main_window_tag_copy_selected = values["tag_copy_during_inventory"]
        self.config.main_window_tag_copy_delete_selected = values["tag_copy_and_delete_enabled"]
        self.config.rename_compliantly = values["rename_compliantly"]
        self.config.add_identified_events = values.get("add_identified_events", False)
        self.config.convert_shn = values["convert_shn"]
        self.config.artist_in_album = values["artist_in_album"]
        self.config.delete_extra_tags = (
            bool(values.get("delete_extra_tags", False))
            and bool(values.get("tag_during_inventory") or values.get("tag_copy_during_inventory") or values.get("tag_copy_and_delete_enabled"))
        )
        self.config.etree_lookup = values["etree_lookup"]
        self.config.setlistfm_lookup = values["setlistfm_lookup"]
        self.config.setlistfm_upgrade = bool(values.get("setlistfm_upgrade", False))
        self.config.thorough_setlist_matching = bool(values.get("thorough_setlist_matching", False))
        if self.config.setlistfm_lookup and self.config.setlistfm_upgrade:
            self.config.setlistfm_min_interval_seconds = 1.0 / UPGRADE_REQUESTS_PER_SECOND
            self.config.setlistfm_max_calls = 0
            self.config.setlistfm_max_calls_per_day = UPGRADE_MAX_REQUESTS_PER_DAY
        else:
            self.config.setlistfm_min_interval_seconds = MIN_REQUEST_INTERVAL_SECONDS
            self.config.setlistfm_max_calls = MAX_REQUESTS_PER_RUN
            self.config.setlistfm_max_calls_per_day = 0
        self.config.current_volume_label = self.volume_var.get().strip()
        self.config.main_window_dry_run = values["dry_run"]
        self.config.add_shows_dry_run = values["dry_run"]
        self.config.main_window_checkbox_values = dict(values)
        return self.config

    def _search_path_validation(self):
        raw = self.search_path_var.get().strip()
        if not raw:
            return "error", "Choose a Search Path.", ""
        status = validate_tag_path(raw)
        if status.valid:
            return "ok", f"Search Path is ready: {status.normalized}", status.normalized
        message = str(status.message or "Invalid Search Path.").replace("Tagging Path", "Search Path")
        return "error", message, str(status.normalized or "")

    def _volume_validation(self):
        current_volume = self.volume_var.get().strip()
        bootlist_exists = os.path.isfile(self._bootlist_path())
        if current_volume:
            return "ok", "Current storage volume is available for new bootlist rows."
        if bootlist_exists:
            return "warning", "Current storage volume is blank. New bootlist rows will not include a volume label."
        return "error", "Enter the Current Backup/Storage Drive and Volume before creating the first bootlist."

    def _refresh_volume_validation(self):
        level, message = self._volume_validation()
        marker = {"ok": "OK", "warning": "Warning", "error": "Error"}[level]
        self.volume_status_var.set(f"{marker}: {message}")
        self._set_processing_controls(not self._processing)

    def _set_processing_controls(self, enabled):
        base_state = "normal" if enabled else "disabled"
        search_entry = getattr(self, "search_path_entry", None)
        if search_entry is not None:
            try:
                search_entry.configure(state=base_state)
            except tk.TclError:
                pass
        for button_name in ("process_dups_button",):
            button = getattr(self, button_name, None)
            if button is not None:
                try:
                    button.configure(state=base_state)
                except tk.TclError:
                    pass
        process_new = getattr(self, "process_new_button", None)
        if process_new is not None:
            level, _message = self._volume_validation()
            try:
                process_new.configure(state=("normal" if enabled and (level != "error" or self._current_dry_run()) else "disabled"))
            except tk.TclError:
                pass

    def _drain_add_shows_progress(self):
        """Consume worker progress only on Tk's UI thread."""
        events = getattr(self, "_add_shows_events", None)
        if events is None:
            return
        latest = None
        while True:
            try:
                latest = events.get_nowait()
            except queue.Empty:
                break
        if latest is None:
            return
        text = (
            f"Finished: {latest.get('finished', latest['processed'])}/{latest['total']}  |  "
            f"Staged: {latest['staged']}  |  Potential duplicates: {latest['duplicates']}  |  "
            f"Held: {latest['held']}  |  Errors: {latest['errors']}"
        )
        if latest.get("stage") == "processing":
            text += f"\nProcessing: {latest.get('folder', '')}"
        elif latest.get("stage") == "complete":
            text += "\nProcess New Shows complete."
        self.add_shows_progress_var.set(text)

    def _refresh_elapsed_display(self):
        try:
            self._drain_add_shows_progress()
            if self._processing and self._started_at is not None:
                self.elapsed_var.set(f"Elapsed: {format_elapsed(time.monotonic() - self._started_at)}")
            self._elapsed_after_id = self.window.after(500, self._refresh_elapsed_display)
        except tk.TclError:
            self._elapsed_after_id = None

    def _start_background_task(self, task_name, worker_func, done_func):
        if self._processing:
            messagebox.showinfo(_dialog_title("TLO Inventory Updater"), "Processing is already running.", parent=self.window)
            return False
        self._processing = True
        self._close_after_processing = False
        self._finish_notice_shown = False
        self._started_at = time.monotonic()
        self.status_var.set(f"{task_name}: running")
        self.elapsed_var.set("Elapsed: 0:00")
        try:
            _start_activity_indicator(self.progress_bar)
        except tk.TclError:
            pass
        self._set_processing_controls(False)

        def run_task():
            try:
                result = worker_func()
                error = None
            except Exception as exc:
                result = None
                error = exc
            schedule_tk_after(
                self.parent_app.root,
                0,
                lambda: self._finish_background_task(task_name, result, error, done_func),
            )

        self._processing_thread = threading.Thread(target=run_task, daemon=True)
        self._processing_thread.start()
        return True

    def _finish_background_task(self, task_name, result, error, done_func):
        elapsed = time.monotonic() - self._started_at if self._started_at is not None else 0.0
        self._processing = False
        self._processing_thread = None
        self._started_at = None
        try:
            self.progress_bar.stop()
        except tk.TclError:
            pass
        self.elapsed_var.set(f"Elapsed: {format_elapsed(elapsed)}")
        self._set_processing_controls(True)
        should_close = bool(self._close_after_processing)
        self._close_after_processing = False

        if error is not None:
            self.status_var.set(f"{task_name}: stopped with an error")
            if not should_close:
                messagebox.showerror(_dialog_title("TLO Inventory Updater"), str(error), parent=self.window)
            else:
                messagebox.showerror(_dialog_title("TLO Inventory Updater"), f"{task_name} did not complete: {error}", parent=self.window)
                self._destroy_updater_window()
            return

        self.status_var.set(f"{task_name}: complete")
        if should_close:
            self._destroy_updater_window()
            return

        done_func(result, elapsed_seconds=elapsed)

    def _bootlist_path(self):
        return os.path.join(self.config.TLOHome, "bootlist.csv")

    def _confirm_first_add_shows_run(self, current_volume, search_path=None):
        if os.path.exists(self._bootlist_path()):
            return True
        search_path = str(search_path or os.path.join(self.config.TLOHome, "readyForXfer"))
        if not current_volume:
            messagebox.showwarning(
                _dialog_title("TLO Inventory Updater"),
                (
                    "No existing bootlist.csv was found. Add Shows can create a new bootlist "
                    f"from {search_path}, but this is normally used after a full inventory. "
                    "Enter the Current Backup/Storage Drive and Volume before continuing."
                ),
                parent=self.window,
            )
            return False
        return messagebox.askokcancel(
            _dialog_title("TLO Inventory Updater"),
            (
                "No existing bootlist.csv was found. Add Shows can create a new bootlist "
                f"from {search_path}, but this is normally used after a full inventory. "
                "Continue with Add Shows as the first inventory output?"
            ),
            parent=self.window,
        )

    def _new_show_review_lines(self, current_volume, check_duplicates, search_path, *, dry_run):
        staged = os.path.join(self.config.TLOHome, "staged")
        dups = os.path.join(self.config.TLOHome, "dups")
        lines = operation_review_lines(
            self.config,
            operation="Add Shows - Process New Shows",
            path_text=search_path,
            dry_run=dry_run,
            main_checkbox_source=self.config.main_window_checkbox_values,
            original_files_may_change=True,
        )
        lines[2:2] = [
            f"Accepted destination: {staged}",
            f"Potential duplicate destination: {dups}",
            f"Current storage volume: {current_volume or '(blank)'}",
            f"Check for Duplicates: {'Yes' if check_duplicates else 'No'}",
            f"Folders will be moved from Search Path: {'No' if dry_run else 'Yes'}",
        ]
        return lines

    def _process_new_shows(self):
        self._refresh_config()
        current_volume = self.volume_var.get().strip()
        check_duplicates = bool(self.check_dups_var.get())
        dry_run = self._current_dry_run()
        search_level, search_message, search_path = self._search_path_validation()
        if search_level == "error":
            messagebox.showerror(_dialog_title("TLO Inventory Updater"), search_message, parent=self.window)
            return
        if not dry_run and not self._confirm_first_add_shows_run(current_volume, search_path):
            return
        review_lines = self._new_show_review_lines(current_volume, check_duplicates, search_path, dry_run=dry_run)
        if not _show_operation_review_and_log(
            self.window,
            config=self.config,
            action="Add Shows - Process New Shows Dry Run" if dry_run else "Add Shows - Process New Shows",
            title="Review Add Shows Dry Run" if dry_run else "Review Add Shows",
            lines=review_lines,
        ):
            return
        if dry_run:
            PreviewWindow(
                self.window,
                self.config,
                operation="Add Shows - New Shows Dry Run",
                preview_func=lambda cancel_check: preview_add_shows(
                    self.config,
                    mode="new",
                    search_path=search_path,
                    check_duplicates=check_duplicates,
                    cancel_check=cancel_check,
                ),
            )
            return

        self._add_shows_events = queue.SimpleQueue()
        self.add_shows_progress_var.set("Scanning candidate folders...")

        def worker():
            with inventory_operation_lock(self.config.TLOHome):
                return process_new_shows(
                    self.config,
                    current_volume=current_volume,
                    check_duplicates=check_duplicates,
                    search_path=search_path,
                    progress_callback=self._add_shows_events.put,
                )

        self._start_background_task("Process New Shows", worker, self._show_process_new_result)

    def _show_process_new_result(self, result, *, elapsed_seconds=0.0):
        self._drain_add_shows_progress()
        result = result or {}
        processed = int(result.get("processed", 0) or 0)
        duplicates = int(result.get("duplicates", 0) or 0)
        errors = int(result.get("errors", 0) or 0)
        staged = int(result.get("staged", 0) or 0)
        issues = []
        for entry in result.get("issues", []) or []:
            if isinstance(entry, RunIssue):
                issues.append(entry)
            elif isinstance(entry, dict):
                issues.append(RunIssue(
                    "Add Shows held for review" if str(entry.get("level")) == "warning" else "Add Shows folder error",
                    str(entry.get("message") or "Folder processing failed."),
                    str(entry.get("path") or ""),
                    str(entry.get("level") or "error"),
                    "add-shows",
                ))
        summary = "\n".join([
            "Add Shows processing complete",
            f"Folders considered: {processed}",
            f"Folders staged: {staged}",
            f"Held for review (remain at source): {int(result.get('held', 0) or 0)}",
            f"Removed by corruption policy: {int(result.get('removed_corrupt', 0) or 0)}",
            f"Potential duplicates moved to dups: {duplicates}",
            f"Files successfully tagged or already correct: {int(result.get('tagged', 0) or 0)}",
            f"Of those, already unchanged: {int(result.get('unchanged', 0) or 0)}",
            f"Tagging groups skipped: {int(result.get('tag_skipped', 0) or 0)}",
            f"Tagging errors: {int(result.get('tag_errors', 0) or 0)}",
            f"Files excluded from direct tagging: {int(result.get('tag_excluded', 0) or 0)}",
            f"Folder errors: {errors}",
            f"Elapsed: {format_elapsed(elapsed_seconds)}",
        ])
        _show_result_dialog(
            self.window,
            title="Add Shows Complete",
            summary=summary,
            issues=issues,
            tlo_home=self.config.TLOHome,
            primary_output=self._bootlist_path() if os.path.isfile(self._bootlist_path()) else "",
        )
        # Automatically review pre-existing and newly discovered dups. Users
        # may quit any item without resolving it; it stays in dups and can be
        # revisited with the still-available Process Duplicates button.
        self._start_automatic_duplicate_review()

    def _start_automatic_duplicate_review(self):
        dups_dir = os.path.join(self.config.TLOHome, "dups")
        if not os.path.isdir(dups_dir):
            self.status_var.set("Process New Shows complete; no potential duplicates waiting")
            return
        try:
            with os.scandir(dups_dir) as entries:
                has_pending = any(entry.is_dir(follow_symlinks=False) for entry in entries)
        except OSError as exc:
            self.status_var.set(f"Unable to scan pending duplicates: {exc}; use Process Duplicates to retry")
            return
        if not has_pending:
            self.status_var.set("Process New Shows complete; no potential duplicates waiting")
            return
        self.status_var.set("Checking potential duplicates/updates for automatic review...")
        self._start_background_task(
            "Scan Potential Duplicate/Upgrades",
            lambda: duplicate_work_items(self.config),
            self._show_duplicate_work_items,
        )

    def _process_duplicates(self):
        self._refresh_config()
        dry_run = self._current_dry_run()
        lines = operation_review_lines(
            self.config,
            operation="Add Shows - Process Potential Duplicate/Upgrades",
            path_text=os.path.join(self.config.TLOHome, "dups"),
            dry_run=dry_run,
            main_checkbox_source=self.config.main_window_checkbox_values,
            original_files_may_change=False,
        )
        lines[2:2] = [
            "Action: identify folders and open a review window for each potential match",
            "Folders are not changed during this scan: Yes",
        ]
        if not _show_operation_review_and_log(
            self.window,
            config=self.config,
            action=(
                "Add Shows - Process Potential Duplicate/Upgrades Dry Run"
                if dry_run
                else "Add Shows - Process Potential Duplicate/Upgrades"
            ),
            title="Review Potential Duplicate/Upgrades Dry Run" if dry_run else "Review Potential Duplicate/Upgrades",
            lines=lines,
        ):
            return
        if dry_run:
            PreviewWindow(
                self.window,
                self.config,
                operation="Add Shows - Potential Duplicate/Upgrades Dry Run",
                preview_func=lambda cancel_check: preview_add_shows(
                    self.config,
                    mode="duplicates",
                    cancel_check=cancel_check,
                ),
            )
            return

        def worker():
            return duplicate_work_items(self.config)

        self._start_background_task("Process Potential Duplicate/Upgrades", worker, self._show_duplicate_work_items)

    def _show_duplicate_work_items(self, items, *, elapsed_seconds=0.0):
        if not items:
            summary = "\n".join([
                "Potential duplicate/upgrade scan complete",
                "Review items found: 0",
                f"Elapsed: {format_elapsed(elapsed_seconds)}",
            ])
            _show_result_dialog(
                self.window,
                title="Duplicate Scan Complete",
                summary=summary,
                issues=[],
                tlo_home=self.config.TLOHome,
            )
            return
        self.status_var.set(f"Duplicate review ready: {len(items)} folder(s); Quit leaves a folder in dups for later review")
        self._duplicate_batch_active = True
        self._duplicate_batch_reported_complete = False
        for item in items:
            child = DuplicateHandlerWindow(self, item)
            self.child_windows.append(child)

    def _remove_child(self, child, completed_action=False):
        self.child_windows = [item for item in self.child_windows if item is not child]
        if completed_action and getattr(self, "_duplicate_batch_active", False):
            self._maybe_report_duplicate_batch_complete()

    def _maybe_report_duplicate_batch_complete(self):
        if self.child_windows or getattr(self, "_duplicate_batch_reported_complete", False):
            return
        try:
            remaining = duplicate_work_items(self.config)
        except Exception:
            remaining = []
        if remaining:
            return
        self._duplicate_batch_reported_complete = True
        self._duplicate_batch_active = False
        self.status_var.set("Potential duplicate/upgrade processing complete")
        _show_result_dialog(
            self.window,
            title="Duplicate Processing Complete",
            summary="Potential duplicate/upgrade processing complete.\nAll reviewed folders have been resolved.",
            issues=[],
            tlo_home=self.config.TLOHome,
            primary_output=self._bootlist_path() if os.path.isfile(self._bootlist_path()) else "",
        )
        try:
            self.window.deiconify()
            self.window.lift()
            self.window.focus_force()
        except tk.TclError:
            pass

    def _request_exit(self):
        if self._processing:
            if not messagebox.askokcancel(
                _dialog_title("TLO Inventory Updater"),
                "Processing is still running. Close the updater after the current operation finishes?",
                parent=self.window,
            ):
                return
            self._close_after_processing = True
            self.status_var.set("Current operation will finish before the updater closes.")
            return
        if self.child_windows:
            if not messagebox.askokcancel(
                _dialog_title("TLO Inventory Updater"),
                "Duplicate review windows are still open. Close all updater windows?",
                parent=self.window,
            ):
                return
            for child in list(self.child_windows):
                try:
                    child.window.destroy()
                except Exception as exc:  # noqa: BLE001 - best-effort boundary
                    debug_suppressed_exception(__name__, exc)
            self.child_windows = []
        self._destroy_updater_window()

    def _destroy_updater_window(self):
        if self._elapsed_after_id is not None:
            try:
                self.window.after_cancel(self._elapsed_after_id)
            except tk.TclError:
                pass
            self._elapsed_after_id = None
        try:
            self.window.destroy()
        except tk.TclError:
            pass
        self.parent_app.active_updater_window = None
        self.parent_app._update_main_action_states()


class DuplicateHandlerWindow:
    def __init__(self, updater_window, item):
        self.updater_window = updater_window
        self.config = updater_window.config
        self.item = item
        self.matches = list(item.get("matches") or [])
        self.window = tk.Toplevel(updater_window.window)
        self.window.title(versioned_title("TLO Handle Duplicates"))
        self.window.protocol("WM_DELETE_WINDOW", self.close_no_action)
        self._build()

    def _build(self):
        frm = ttk.Frame(self.window, padding=10)
        frm.grid(sticky="nsew")
        self.window.columnconfigure(0, weight=1)
        self.window.rowconfigure(0, weight=1)
        frm.columnconfigure(0, weight=1)

        title_font = getattr(self.updater_window.parent_app, "title_font", None) or tkfont.Font(size=12, weight="bold")
        show_name = str(self.item.get("show_name") or "")
        ttk.Label(frm, text=f"New Folder: {show_name}", font=title_font).grid(row=0, column=0, sticky="w", pady=(0, 4))
        ttk.Label(frm, text=f"New Folder: {show_name}").grid(row=1, column=0, sticky="w", pady=(0, 8))

        self.listbox = tk.Listbox(frm, selectmode=tk.EXTENDED, width=100, height=min(12, max(4, len(self.matches))))
        self.listbox.grid(row=2, column=0, sticky="nsew", pady=(0, 8))
        frm.rowconfigure(2, weight=1)
        for row in self.matches:
            show = row.get("Show", "")
            volume_path = row.get("VolumePath", "")
            display = f"{show}    {volume_path}" if volume_path else show
            self.listbox.insert(tk.END, display)

        buttons = ttk.Frame(frm)
        buttons.grid(row=3, column=0, sticky="w")
        ttk.Button(buttons, text="Review Selected Txt Files", command=self._review_selected_txt_files).grid(row=0, column=0, padx=(0, 6), pady=3)
        ttk.Button(buttons, text="Process Folders (Delete/Move)", command=self._process_folders).grid(row=0, column=1, padx=6, pady=3)
        ttk.Button(buttons, text="Delete New / Keep Old", command=self._delete_new_keep_old).grid(row=0, column=2, padx=6, pady=3)
        ttk.Button(buttons, text="Quit", command=self.close_no_action).grid(row=0, column=3, padx=6, pady=3)
        note_font = tkfont.Font(size=max(8, getattr(self.updater_window.parent_app, "gui_font_size", 10) - 2), weight="bold")
        ttk.Label(buttons, text="Keep all when none selected", font=note_font).grid(row=1, column=1, sticky="n", padx=6, pady=(0, 0))

    def _selected_rows(self):
        indices = list(self.listbox.curselection())
        return [self.matches[index] for index in indices]

    def _rows_for_review(self):
        selected = self._selected_rows()
        return selected if selected else list(self.matches)

    def _open_text_review_window(self, path_name):
        review = tk.Toplevel(self.window)
        review.title(versioned_title(f"TLO Txt Review - {os.path.basename(path_name)}"))
        review.columnconfigure(0, weight=1)
        review.rowconfigure(1, weight=1)
        ttk.Label(review, text=path_name, padding=(8, 8, 8, 4)).grid(row=0, column=0, sticky="w")
        viewer = scrolledtext.ScrolledText(review, width=110, height=34, font=tkfont.nametofont("TkFixedFont"))
        viewer.grid(row=1, column=0, sticky="nsew", padx=8, pady=(0, 8))
        try:
            text = read_text_file_sample(path_name, max_chars=1_000_000)
            if not text and os.path.getsize(path_name) > 0:
                text = "File is too large or unreadable for the review window."
        except Exception as exc:
            text = f"Unable to read file: {exc}"
        viewer.insert("1.0", text)
        viewer.configure(state="disabled")
        ttk.Button(review, text="Close", command=review.destroy).grid(row=2, column=0, sticky="e", padx=8, pady=(0, 8))

    def _review_selected_txt_files(self):
        try:
            paths = review_paths_for_duplicate(self.config, self.item, self._rows_for_review())
        except Exception as exc:
            messagebox.showerror(_dialog_title("TLO Handle Duplicates"), str(exc), parent=self.window)
            return
        existing = []
        seen = set()
        for path_name in paths:
            if not path_name or not os.path.isfile(path_name):
                continue
            key = os.path.normcase(os.path.normpath(path_name))
            if key in seen:
                continue
            seen.add(key)
            existing.append(path_name)
        if not existing:
            messagebox.showinfo(_dialog_title("TLO Handle Duplicates"), "No txt files were found to review.", parent=self.window)
            return
        for path_name in existing:
            self._open_text_review_window(path_name)

    def _process_folders(self):
        try:
            with inventory_operation_lock(self.config.TLOHome):
                result = process_duplicate_folder(
                    self.config,
                    self.item,
                    self._selected_rows(),
                    current_volume=self.updater_window.volume_var.get().strip(),
                )
            skipped = int((result or {}).get("delete_commands_skipped", 0) or 0)
            if skipped:
                messagebox.showwarning(
                    _dialog_title("TLO Handle Duplicates"),
                    f"{skipped} old duplicate path(s) could not be safely translated for this platform. "
                    "No delete command was written for those paths and their bootlist rows were retained.",
                    parent=self.window,
                )
        except Exception as exc:
            messagebox.showerror(_dialog_title("TLO Handle Duplicates"), str(exc), parent=self.window)
            return
        self.close_no_action(completed_action=True)

    def _delete_new_keep_old(self):
        try:
            delete_new_keep_old(self.item)
        except Exception as exc:
            messagebox.showerror(_dialog_title("TLO Handle Duplicates"), str(exc), parent=self.window)
            return
        self.close_no_action(completed_action=True)

    def close_no_action(self, completed_action=False):
        try:
            self.window.destroy()
        except tk.TclError:
            pass
        self.updater_window._remove_child(self, completed_action=completed_action)


def main() -> int:
    if any(arg in {"-h", "--help"} for arg in sys.argv[1:]):
        console_emit(HELP_TEXT)
        return 0
    cli_args = _parse_gui_command_line(sys.argv[1:])
    try:
        resolve_inventory_tlo_home(
            tlo_home=getattr(cli_args, "TLOHome", "") or "",
            my_tlo=getattr(cli_args, "myTLO", "") or "",
        )
    except ValueError as exc:
        if not ((getattr(cli_args, "myTLO", "") or "").strip()
                or (getattr(cli_args, "TLOHome", "") or "").strip()
                or os.environ.get("TLOHome", "").strip()):
            return report_missing_tlo_home("tlo-main")
        try:
            error_root = tk.Tk()
            error_root.withdraw()
            try:
                messagebox.showerror("TLO configuration error", str(exc), parent=error_root)
            finally:
                error_root.destroy()
        except Exception:
            console_emit(f"ERROR: {exc}", error=True)
        return 2
    root, _drop_provider = create_tk_root(tk)
    install_window_icon(root, "main")
    root.withdraw()
    app = App(root, cli_args=cli_args)
    app._show_main_window()
    try:
        root.mainloop()
    except KeyboardInterrupt:
        app._cancel_active_inventory_and_clean_logs()
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
