#!/usr/bin/env python3
"""
tlo-search.py

Tkinter GUI that:
- Uses clipboard text for the first search unless --find is supplied
- Prefills the Search box
- Automatically runs the first search on startup
- In normal mode, searches TLOHome/bootlist.csv and shows matches in a multi-select results window
- In Deep mode, searches individual text files under TLOHome/setlists and shows matching filenames
- Opens one viewer window per selected setlist file using a direct setlist filename lookup
- Maintains an in-memory search history dropdown for the current app session only
"""

from __future__ import annotations

from tlo_version import VERSION as _TLO_CANONICAL_VERSION
__version__ = _TLO_CANONICAL_VERSION

import csv
import os
import sys
import threading
import re
import unicodedata
import tkinter as tk
import tkinter.font as tkfont
from dataclasses import dataclass
from pathlib import Path
from tkinter import messagebox, ttk
from typing import Callable, Iterable, List, Sequence

APP_FILE_NAME = "tlo-search"
try:
    from tlo_version import DISPLAY_VERSION, VERSION
except ImportError:
    DISPLAY_VERSION = "version unavailable"
    VERSION = "version unavailable"
from tlo_window_icons import install_window_icon
from tlo_startup_help import missing_tlo_home_message, report_missing_tlo_home, SETUP_HEADING
import tlo_preferences
from tlo_gui_shortcuts import install_global_ctrl_a
from tlo_gui_shortcuts import configure_centered_ttk_button_text, schedule_tk_after
from tlo_postprocess import setlist_filename_from_show_name
from tlo_text_utils import ASCII_TEXT_TRANSLATION, read_text_file_full

try:
    from tlo_github_updates import (
        check_for_updates,
        download_update,
        install_downloaded_msi,
        is_auto_update_enabled,
        set_auto_update_enabled,
        should_auto_check,
    )
except ImportError:
    check_for_updates = None
    download_update = None
    install_downloaded_msi = None
    is_auto_update_enabled = None
    set_auto_update_enabled = None
    should_auto_check = None

APP_INTERNAL_VERSION = VERSION
DISPLAY_COLUMNS = ("Show", "Volume/Path")
DEEP_RESULTS_COLUMN = ("File",)
MAX_FILES_TO_OPEN_WITHOUT_PROMPT = 5
MAX_SETLIST_FILES_TO_OPEN = 30
TLOHOME_ENV_VAR = "TLOHome"
SETLIST_VIEWER_WIDTH = 900
SETLIST_VIEWER_HEIGHT = 700
SETLIST_VIEWER_CASCADE_LEFT = 60
SETLIST_VIEWER_CASCADE_TOP = 60
SETLIST_VIEWER_CASCADE_X_STEP = 40
SETLIST_VIEWER_CASCADE_Y_STEP = 34
_setlist_viewer_cascade_index = 0

EditableTextWidget = tk.Entry | ttk.Entry | ttk.Combobox


HELP_TEXT = f"""{APP_FILE_NAME}

Usage:
  {APP_FILE_NAME}
  {APP_FILE_NAME} -h
  {APP_FILE_NAME} --help
  {APP_FILE_NAME} --TLOHome /full/path
  {APP_FILE_NAME} --find \"Deep Purple |AND| 1976\"
  {APP_FILE_NAME} --TLOHome /full/path --find \"(Deep Purple |OR| Rainbow) |AND| 'Fillmore West'\"

TLOHome:
- TLOHome can be supplied by environment variable {TLOHOME_ENV_VAR} or by --TLOHome.
- --TLOHome overrides the environment variable.
- TLOHome must be a non-empty, full, accessible directory path.
- The app uses these paths under TLOHome:
    bootlist.csv
    setlists/

Startup behavior:
- On startup, the app fills the Search box and automatically runs the first search.
- If --find is supplied, that value is used for the first search instead of the clipboard.
- When --find is absent, the clipboard is always read; no INI setting disables it.
- The Search box stays focused in the main window.

Search modes:
- If Deep is unchecked, the app searches bootlist.csv.
- If Deep is checked, the app searches the text files under setlists/.
- Deep search requires a non-empty search term.
- In normal mode, an empty Search box returns all CSV rows.

Search logic:
- Use |AND| and |OR| to combine terms.
- Parentheses are supported.
- Operators are case-insensitive.
- If a term is surrounded by single or double quotes, those outer quotes are removed before searching.

Results windows:
- You can select multiple rows/files with normal Shift and Control selection.
- View is the default action in the results windows.
- If no files are selected, the app says so.
- View uses the Show and Volume/Path row identity to open the correct setlist; older ambiguous inventories require re-inventory.
- View does not scan the setlists directory while opening normal search results.
- If you try to open more than {MAX_FILES_TO_OPEN_WITHOUT_PROMPT} files at once, the app asks:
  \"You're trying to open x files!  Are you sure?\"
  The default answer is No.
- Text file display windows are cascaded down and right when multiple setlists are opened.
- More than {MAX_SETLIST_FILES_TO_OPEN} setlist files cannot be opened at once.

CSV handling:
- The app honors a leading sep= line for the delimiter.
- It ignores the actual header names.
- It treats the data positionally as 2 columns:
    Show, Volume/Path
- Setlist filenames are derived from the Show value with the same filename normalization used by inventory: spaces and ordinary punctuation are removed, parentheses and ampersands are retained, and hyphens are retained only when they are part of recognized date/date-range tokens.
- When opening normal results, Search uses setlist-index.json for exact identities; it never guesses when two shows share a name.

Search box shortcuts:
- Control-A select all
- Control-C copy
- Control-X cut
- Control-V paste
- Shift-Insert paste
- Delete delete selection or next character
- Numeric keypad Delete is enabled

Font selector:
- The main window includes a pulldown to change the font family for the running app session.

Preferences:
- TLOHome/tlo-preferences.ini stores shared startup settings for TLO Main and Search.
- The hamburger > Edit Preferences command opens an editable text window; Save & Close validates and writes startup defaults; the current session is unchanged.
- An explicit --find takes precedence over clipboard text at startup.
"""


@dataclass(frozen=True)
class AppPaths:
    tlohome: Path
    bootlist_csv: Path
    setlist_dir: Path


@dataclass(frozen=True)
class CsvRow:
    show: str
    volume_path: str
    master: str = ""
    family: str = ""
    relationship_kind: str = ""
    part: int = 0

    def as_display_values(self) -> tuple[str, str]:
        return (self.show, self.volume_path)

    def search_text(self) -> str:
        return " | ".join((*self.as_display_values(), self.master, self.relationship_kind))


class SearchExpressionError(ValueError):
    pass


def normalize_search_text(value: str) -> str:
    # Normalize pasted web text and the inventoried haystack identically.
    # Use the same Latin transliterations as TLO-written ASCII show names,
    # but preserve non-Latin scripts instead of dropping their characters.
    normalized = unicodedata.normalize("NFKD", str(value or "").translate(ASCII_TEXT_TRANSLATION))
    cleaned = []
    last_base_is_latin = False
    for ch in normalized:
        if unicodedata.category(ch).startswith("M"):
            if not last_base_is_latin:
                cleaned.append(ch)
            continue
        last_base_is_latin = "LATIN" in unicodedata.name(ch, "")
        cleaned.append(ch)
    normalized = "".join(cleaned)
    normalized = normalized.translate(str.maketrans({"\u2018": "'", "\u2019": "'", "\u02bc": "'"}))
    return re.sub(r"\s+", " ", normalized).strip().casefold()


class ExprNode:
    def evaluate(self, haystack_casefolded: str) -> bool:
        raise NotImplementedError


@dataclass(frozen=True)
class TermNode(ExprNode):
    term: str

    def evaluate(self, haystack_casefolded: str) -> bool:
        return normalize_search_text(self.term) in haystack_casefolded


@dataclass(frozen=True)
class AndNode(ExprNode):
    left: ExprNode
    right: ExprNode

    def evaluate(self, haystack_casefolded: str) -> bool:
        return self.left.evaluate(haystack_casefolded) and self.right.evaluate(haystack_casefolded)


@dataclass(frozen=True)
class OrNode(ExprNode):
    left: ExprNode
    right: ExprNode

    def evaluate(self, haystack_casefolded: str) -> bool:
        return self.left.evaluate(haystack_casefolded) or self.right.evaluate(haystack_casefolded)


class ExpressionParser:
    def __init__(self, tokens: Sequence[str]) -> None:
        self.tokens = list(tokens)
        self.index = 0

    def parse(self) -> ExprNode:
        if not self.tokens:
            raise SearchExpressionError("Empty search expression.")
        node = self._parse_or()
        if self.index != len(self.tokens):
            raise SearchExpressionError(f"Unexpected token: {self.tokens[self.index]}")
        return node

    def _parse_or(self) -> ExprNode:
        node = self._parse_and()
        while self._peek_is_operator("|OR|"):
            self.index += 1
            node = OrNode(node, self._parse_and())
        return node

    def _parse_and(self) -> ExprNode:
        node = self._parse_factor()
        while self._peek_is_operator("|AND|"):
            self.index += 1
            node = AndNode(node, self._parse_factor())
        return node

    def _parse_factor(self) -> ExprNode:
        if self.index >= len(self.tokens):
            raise SearchExpressionError("Incomplete search expression.")

        token = self.tokens[self.index]
        if token == "(":
            self.index += 1
            node = self._parse_or()
            if self.index >= len(self.tokens) or self.tokens[self.index] != ")":
                raise SearchExpressionError("Missing closing parenthesis.")
            self.index += 1
            return node

        if token == ")":
            raise SearchExpressionError("Unexpected closing parenthesis.")

        if token.casefold() in ("|and|", "|or|"):
            raise SearchExpressionError(f"Unexpected operator: {token}")

        self.index += 1
        cleaned = strip_outer_quotes(token)
        if not cleaned:
            raise SearchExpressionError("Empty quoted term in search expression.")
        return TermNode(cleaned)

    def _peek_is_operator(self, operator: str) -> bool:
        return self.index < len(self.tokens) and self.tokens[self.index].casefold() == operator.casefold()


class AppConfigError(ValueError):
    pass


class BootlistSearchApp:
    def __init__(self, root: tk.Tk, paths: AppPaths, initial_find: str | None) -> None:
        self.root = root
        install_global_ctrl_a(self.root)
        self.paths = paths
        self.preferences = tlo_preferences.parse_text(tlo_preferences.default_text())
        self._preferences_loaded = False
        try:
            self.preferences = tlo_preferences.load(
                paths.tlohome,
                initial_auto_update=bool(is_auto_update_enabled(paths.tlohome)) if is_auto_update_enabled else False)
            self._preferences_loaded = True
        except (ValueError, OSError) as exc:
            detail = str(exc)
            self.root.after_idle(lambda: messagebox.showwarning(
                'TLO Preferences', f'Preferences could not be loaded: {detail}', parent=self.root))
        self.initial_find = initial_find

        self.root.title(f"TLO Search {DISPLAY_VERSION}")
        self.root.geometry("860x280")

        self.style = ttk.Style(self.root)
        configure_centered_ttk_button_text(self.style)
        pref = self.preferences['search']
        selected_family = tlo_preferences.resolve_font_family(
            pref['font_family'], tkfont.families(self.root))
        for font_name in ('TkDefaultFont', 'TkTextFont', 'TkMenuFont', 'TkHeadingFont',
                          'TkCaptionFont', 'TkSmallCaptionFont', 'TkIconFont', 'TkTooltipFont',
                          'TkFixedFont'):
            try:
                font = tkfont.nametofont(font_name)
                settings = {}
                size = (pref['fixed_font_size'] if font_name == 'TkFixedFont' else
                        pref['heading_font_size'] if font_name == 'TkHeadingFont' else pref['font_size'])
                if size:
                    settings['size'] = size
                if selected_family != 'system' and font_name != 'TkFixedFont':
                    settings['family'] = selected_family
                if settings:
                    font.configure(**settings)
            except tk.TclError:
                pass
        self.search_var = tk.StringVar()
        self.deep_var = tk.BooleanVar(value=pref['deep'])
        self.font_family_var = tk.StringVar()
        self.search_history: List[str] = []
        self.search_entry: ttk.Combobox | None = None
        self.font_selector: ttk.Combobox | None = None
        self.auto_update_var = tk.BooleanVar(value=False)
        self.update_status_var = tk.StringVar(value="")
        self._update_check_thread = None
        self.csv_result_windows: List[CsvSearchResultsWindow] = []
        self.available_font_families = self._build_font_family_list()
        self.font_family_var.set(
            tlo_preferences.resolve_font_family(pref['font_family'], self.available_font_families)
            if tlo_preferences.resolve_font_family(pref['font_family'], self.available_font_families) != 'system'
            else self._default_font_family())
        self._apply_font_family(self.font_family_var.get())

        self._build_main_window()
        self._initialize_update_menu_state()
        self.root.after(150, self._startup_first_search)
        self.root.after(650, self._startup_auto_update_check)

    def _default_font_family(self) -> str:
        try:
            return str(tkfont.nametofont("TkDefaultFont").actual("family"))
        except tk.TclError:
            return "TkDefaultFont"

    def _build_font_family_list(self) -> List[str]:
        try:
            available = sorted({name for name in tkfont.families(self.root) if name and not name.startswith("@")}, key=str.casefold)
        except tk.TclError:
            available = []

        preferred = [
            self._default_font_family(),
            "Arial",
            "Segoe UI",
            "Calibri",
            "Helvetica",
            "Verdana",
            "Tahoma",
            "Ubuntu",
            "DejaVu Sans",
            "Liberation Sans",
            "Noto Sans",
            "Cantarell",
            "Times New Roman",
            "Courier New",
        ]

        ordered: List[str] = []
        for name in preferred:
            if name and name not in ordered and (not available or name in available):
                ordered.append(name)

        for name in available:
            if name not in ordered:
                ordered.append(name)

        return ordered or [self._default_font_family()]

    def _apply_font_family(self, family: str) -> None:
        chosen = family.strip() or self._default_font_family()

        for font_name in (
            "TkDefaultFont",
            "TkTextFont",
            "TkMenuFont",
            "TkHeadingFont",
            "TkCaptionFont",
            "TkSmallCaptionFont",
            "TkIconFont",
            "TkTooltipFont",
        ):
            try:
                tkfont.nametofont(font_name).configure(family=chosen)
            except tk.TclError:
                pass

        self.style.configure("Treeview", font="TkDefaultFont")
        self.style.configure("Treeview.Heading", font="TkHeadingFont")
        self._refresh_csv_result_windows()

    def _on_font_family_changed(self, _event: tk.Event | None = None) -> None:
        self._apply_font_family(self.font_family_var.get())

    def register_csv_result_window(self, window: CsvSearchResultsWindow) -> None:
        self.csv_result_windows.append(window)

    def unregister_csv_result_window(self, window: CsvSearchResultsWindow) -> None:
        self.csv_result_windows = [item for item in self.csv_result_windows if item is not window]

    def _refresh_csv_result_windows(self) -> None:
        alive: List[CsvSearchResultsWindow] = []
        for window in self.csv_result_windows:
            try:
                if window.window.winfo_exists():
                    window.apply_column_layout()
                    alive.append(window)
            except tk.TclError:
                continue
        self.csv_result_windows = alive

    def _build_main_window(self) -> None:
        outer = ttk.Frame(self.root, padding=12)
        outer.pack(fill="both", expand=True)

        header_font = tkfont.nametofont("TkHeadingFont").copy()
        try:
            header_font.configure(weight="bold")
        except tk.TclError:
            pass
        header_frame = ttk.Frame(outer)
        header_frame.pack(fill="x", pady=(0, 12))
        ttk.Label(
            header_frame,
            text="Traders Little Organizer™ Collection Search App",
            font=header_font,
        ).pack(side="left", anchor="w")
        self.hamburger_button = ttk.Menubutton(header_frame, text="☰")
        self.hamburger_menu = tk.Menu(self.hamburger_button, tearoff=False)
        self.hamburger_menu.add_command(label="Check for updates", command=lambda: self._run_after_menu_closes(lambda: self._start_update_check(manual=True)))
        self.hamburger_menu.add_checkbutton(label="Auto Update", variable=self.auto_update_var, command=lambda: self._run_after_menu_closes(self._toggle_auto_update))
        self.hamburger_menu.add_command(label="Open TLO Folder", command=lambda: self._run_after_menu_closes(self._open_tlo_home_folder))
        self.hamburger_menu.add_command(label="Edit Preferences", command=lambda: self._run_after_menu_closes(self._edit_preferences))
        self.hamburger_button.configure(menu=self.hamburger_menu)
        self.hamburger_button.pack(side="right", anchor="e")

        ttk.Label(outer, text=f"TLOHome: {self.paths.tlohome}").pack(anchor="w", pady=(0, 8))

        search_frame = ttk.Frame(outer)
        search_frame.pack(fill="x", expand=True)

        ttk.Label(search_frame, text="Search").grid(row=0, column=0, sticky="w", padx=(0, 8))

        self.search_entry = ttk.Combobox(
            search_frame,
            textvariable=self.search_var,
            values=self.search_history,
            state="normal",
        )
        self.search_entry.grid(row=0, column=1, sticky="ew")
        self.search_entry.focus_set()
        bind_standard_entry_shortcuts(self.search_entry)
        self.search_entry.bind("<Return>", lambda event: self.execute_search())
        self.search_entry.bind("<<ComboboxSelected>>", lambda event: self.search_entry.icursor(tk.END))

        deep_check = ttk.Checkbutton(search_frame, text="Deep", variable=self.deep_var)
        deep_check.grid(row=1, column=1, sticky="w", pady=(8, 0))

        ttk.Label(search_frame, text="Font").grid(row=2, column=0, sticky="w", padx=(0, 8), pady=(8, 0))
        self.font_selector = ttk.Combobox(
            search_frame,
            textvariable=self.font_family_var,
            values=self.available_font_families,
            state="readonly",
            width=28,
        )
        self.font_selector.grid(row=2, column=1, sticky="w", pady=(8, 0))
        self.font_selector.bind("<<ComboboxSelected>>", self._on_font_family_changed)

        search_frame.columnconfigure(1, weight=1)

        button_frame = ttk.Frame(outer)
        button_frame.pack(fill="x", pady=(12, 0))

        ttk.Button(button_frame, text="Execute search", command=self.execute_search).pack(side="left")
        ttk.Button(button_frame, text="Quit", command=self.root.destroy).pack(side="left", padx=(8, 0))
        ttk.Label(outer, textvariable=self.update_status_var).pack(anchor="w", pady=(6, 0))

    def _run_after_menu_closes(self, callback: Callable[[], None]) -> None:
        try:
            self.root.after_idle(callback)
        except tk.TclError:
            callback()

    def _open_tlo_home_folder(self):
        try:
            from tlo_msi_install_mode import open_tlo_home_folder
            open_tlo_home_folder(self.paths.tlohome)
        except (OSError, ValueError) as exc:
            messagebox.showerror("TLOHome", str(exc), parent=self.root)

    def _edit_preferences(self):
        try:
            if not tlo_preferences.path_for(self.paths.tlohome).exists():
                tlo_preferences.load(self.paths.tlohome)
            tlo_preferences.edit(self.root, self.paths.tlohome)
        except (OSError, ValueError) as exc:
            messagebox.showerror('TLO Preferences', str(exc), parent=self.root)

    def _initialize_update_menu_state(self) -> None:
        if is_auto_update_enabled is None:
            return
        try:
            enabled = bool(self.preferences['general']['auto_update']) if self._preferences_loaded else bool(
                is_auto_update_enabled(self.paths.tlohome))
            if enabled != bool(is_auto_update_enabled(self.paths.tlohome)):
                set_auto_update_enabled(self.paths.tlohome, enabled)
            self.auto_update_var.set(enabled)
        except Exception:
            self.auto_update_var.set(False)

    def _toggle_auto_update(self) -> None:
        if set_auto_update_enabled is None:
            messagebox.showerror("Traders Little Organizer™ Auto Update", "The update checker is not available in this build.")
            self.auto_update_var.set(False)
            return
        enabled = bool(self.auto_update_var.get())
        try:
            if getattr(self, "_preferences_loaded", False):
                tlo_preferences.set_auto_update(self.paths.tlohome, enabled)
                self.preferences["general"]["auto_update"] = enabled
            set_auto_update_enabled(self.paths.tlohome, enabled)
        except Exception as exc:
            self.auto_update_var.set(False)
            messagebox.showerror("Traders Little Organizer™ Auto Update", str(exc))
            return
        if enabled:
            messagebox.showinfo(
                "Traders Little Organizer™ Auto Update",
                "Auto update is enabled. TLO will check GitHub at startup and ask before downloading the preferred signed update to Downloads. On Windows, update_downloads = msi is the default; set update_downloads = zip to download a portable ZIP instead.",
            )
            self._start_update_check(manual=False)

    def _startup_auto_update_check(self) -> None:
        if getattr(self, "_startup_update_checked", False):
            return
        self._startup_update_checked = True
        if is_auto_update_enabled is None or should_auto_check is None:
            return
        try:
            if is_auto_update_enabled(self.paths.tlohome):
                self.auto_update_var.set(True)
                if should_auto_check(self.paths.tlohome, minimum_hours=0):
                    self._start_update_check(manual=False)
        except Exception:
            self.auto_update_var.set(False)

    def _start_update_check(self, *, manual: bool) -> None:
        if check_for_updates is None:
            if manual:
                messagebox.showerror("TLO update check", "The update checker is not available in this build.")
            return
        thread = getattr(self, "_update_check_thread", None)
        if thread is not None and thread.is_alive():
            if manual:
                messagebox.showinfo("TLO update check", "An update check is already running.")
            return

        def worker() -> None:
            result = check_for_updates(self.paths.tlohome, manual=manual, download=False)
            schedule_tk_after(self.root, 0, lambda: self._finish_update_check(result, manual))

        status = getattr(self, "update_status_var", None)
        if status is not None:
            status.set("Checking for Traders Little Organizer™ updates…")
        self._update_check_thread = threading.Thread(target=worker, daemon=True)
        self._update_check_thread.start()

    def _ask_auto_update_download(self, result) -> bool:
        decision = {"download": False}
        dialog = tk.Toplevel(self.root)
        dialog.title("Traders Little Organizer™ update available")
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

        ttk.Button(frame, text="Yes", command=lambda: close(True)).grid(
            row=1, column=0, sticky="e", padx=(4, 6)
        )
        ttk.Button(frame, text="Skip", command=lambda: close(False)).grid(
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
        if download_update is None:
            return
        thread = getattr(self, "_update_download_thread", None)
        if thread is not None and thread.is_alive():
            return

        def worker() -> None:
            result = download_update(available_result, self.paths.tlohome)
            schedule_tk_after(self.root, 0, lambda: self._finish_auto_update_download(result))

        self._update_download_thread = threading.Thread(target=worker, daemon=True)
        self._update_download_thread.start()

    def _finish_auto_update_download(self, result) -> None:
        if result.status == "error":
            messagebox.showerror(result.title, result.message)
            return
        if self._offer_msi_install(result):
            return
        if result.status in {"downloaded", "already_downloaded"}:
            messagebox.showinfo(result.title, result.message)

    def _finish_update_check(self, result, manual: bool) -> None:
        status = getattr(self, "update_status_var", None)
        if status is not None:
            status.set(result.title)
        if result.status == "available":
            if self._ask_auto_update_download(result):
                self._start_auto_update_download(result)
            return
        if manual or result.status in {"downloaded", "already_downloaded", "no_asset", "error"}:
            if self._offer_msi_install(result):
                return
            if result.status == "error":
                messagebox.showerror(result.title, result.message)
            else:
                messagebox.showinfo(result.title, result.message)

    def _offer_msi_install(self, result) -> bool:
        if result.package_kind != "msi" or result.status not in {"downloaded", "already_downloaded"}:
            return False
        if not messagebox.askyesno(result.title,
            result.message + "\n\nInstall now? TLO will close. Please close any other TLO windows.\nFor an MSI-installed copy, an update progress window normally remains visible while TLO installs and restarts.",
            default=messagebox.NO, parent=self.root):
            return True
        try:
            install_downloaded_msi(result)
        except Exception as exc:
            messagebox.showerror("Traders Little Organizer™ MSI update", str(exc), parent=self.root)
            return True
        self.root.destroy()
        return True

    def _startup_first_search(self) -> None:
        initial_value = ""

        if self.initial_find is not None:
            initial_value = self.initial_find
        else:
            try:
                initial_value = self.root.clipboard_get().strip()
            except tk.TclError:
                initial_value = ""

        if initial_value:
            self.search_var.set(initial_value)

        self.execute_search()

        if not self._app_is_alive():
            return

        try:
            self.root.deiconify()
            self.root.lift()
        except tk.TclError:
            pass

        if self.search_entry is not None and self._app_is_alive():
            try:
                self.search_entry.focus_set()
            except tk.TclError:
                pass

    def _app_is_alive(self) -> bool:
        try:
            return bool(self.root.winfo_exists())
        except tk.TclError:
            return False

    def _remember_search(self, search_text: str) -> None:
        cleaned = search_text.strip()
        if not cleaned:
            return

        updated = [cleaned]
        updated.extend(item for item in self.search_history if item != cleaned)
        self.search_history = updated

        if self.search_entry is not None:
            self.search_entry["values"] = self.search_history

    def execute_search(self) -> None:
        search_text = self.search_var.get().strip()
        self._remember_search(search_text)

        if self.deep_var.get():
            self._execute_deep_search(search_text)
        else:
            self._execute_csv_search(search_text)

    def _execute_csv_search(self, search_text: str) -> None:
        if not self.paths.bootlist_csv.is_file():
            messagebox.showerror("Error", f"bootlist.csv not found:\n{self.paths.bootlist_csv}", parent=self.root)
            self.root.destroy()
            return

        try:
            rows = load_bootlist_rows(self.paths.bootlist_csv)
            matched_rows = search_rows(rows, search_text)
        except SearchExpressionError as exc:
            messagebox.showerror("Search error", str(exc), parent=self.root)
            return
        except (UnicodeError, csv.Error, OSError) as exc:
            messagebox.showerror(
                "CSV search error",
                format_bootlist_search_error(self.paths.bootlist_csv, exc),
                parent=self.root,
            )
            return
        except Exception as exc:
            messagebox.showerror(
                "CSV search error",
                format_bootlist_search_error(self.paths.bootlist_csv, exc),
                parent=self.root,
            )
            return

        if not matched_rows:
            messagebox.showinfo(
                "No matches",
                f"No matching rows found in:\n{self.paths.bootlist_csv}\n\nSearch: {search_text or '(empty string)'}",
                parent=self.root,
            )
            if self._app_is_alive():
                try:
                    self.root.deiconify()
                    self.root.lift()
                except tk.TclError:
                    pass
            return

        CsvSearchResultsWindow(self.root, self, self.paths, matched_rows)

    def _execute_deep_search(self, search_text: str) -> None:
        if not search_text:
            messagebox.showerror(
                "Error",
                "Must have a search term for deep search! Please try again.",
                parent=self.root,
            )
            return

        if not self.paths.setlist_dir.is_dir():
            messagebox.showerror("Error", f"Setlist directory not found:\n{self.paths.setlist_dir}", parent=self.root)
            return

        try:
            matched_files = search_setlist_files(self.paths.setlist_dir, search_text)
        except SearchExpressionError as exc:
            messagebox.showerror("Search error", str(exc), parent=self.root)
            return
        except Exception as exc:
            messagebox.showerror(
                "Error",
                f"Failed during deep search in:\n{self.paths.setlist_dir}\n\n{exc}",
                parent=self.root,
            )
            return

        if not matched_files:
            messagebox.showinfo(
                "No matches",
                f"No matching files found in:\n{self.paths.setlist_dir}\n\nSearch: {search_text}",
                parent=self.root,
            )
            if self._app_is_alive():
                try:
                    self.root.deiconify()
                    self.root.lift()
                except tk.TclError:
                    pass
            return

        DeepSearchResultsWindow(self.root, self.paths, matched_files)


class CsvSearchResultsWindow:
    def __init__(self, parent: tk.Misc, app: BootlistSearchApp, paths: AppPaths, rows: Sequence[CsvRow]) -> None:
        self.app = app
        self.paths = paths
        self.rows = list(rows)
        self.window = tk.Toplevel(parent)
        self.window.title(f"Search Results ({len(self.rows)})")
        self.window.geometry("1200x500")
        self.tree: ttk.Treeview | None = None
        self._resize_after_id: str | None = None
        self._view_in_progress = False
        self._build_window()

    def _build_window(self) -> None:
        outer = ttk.Frame(self.window, padding=12)
        outer.pack(fill="both", expand=True)

        tree_frame = ttk.Frame(outer)
        tree_frame.pack(fill="both", expand=True)

        self.tree = ttk.Treeview(tree_frame, columns=DISPLAY_COLUMNS, show="tree headings", selectmode="extended")
        self.tree.column("#0", width=32, minwidth=32, stretch=False)
        self.tree.heading("#0", text="")

        for column in DISPLAY_COLUMNS:
            self.tree.heading(column, text=column)
            self.tree.column(column, width=180, anchor="w", stretch=True)

        vscroll = ttk.Scrollbar(tree_frame, orient="vertical", command=self.tree.yview)
        hscroll = ttk.Scrollbar(tree_frame, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=vscroll.set, xscrollcommand=hscroll.set)

        self.tree.grid(row=0, column=0, sticky="nsew")
        vscroll.grid(row=0, column=1, sticky="ns")
        hscroll.grid(row=1, column=0, sticky="ew")

        tree_frame.rowconfigure(0, weight=1)
        tree_frame.columnconfigure(0, weight=1)

        self._master_children = {}
        groups = group_search_rows(self.rows)
        for master, indices in groups:
            parent = ""
            if master:
                parent = f"master:{indices[0]}"
                self._master_children[parent] = indices
                self.tree.insert("", "end", iid=parent, values=(master, f"{len(indices)} recording(s)"), open=True)
            for idx in indices:
                self.tree.insert(parent, "end", iid=str(idx), values=self.rows[idx].as_display_values())

        button_frame = ttk.Frame(outer)
        button_frame.pack(fill="x", pady=(10, 0))

        view_button = ttk.Button(button_frame, text="View", command=self.view_selected, default="active")
        view_button.pack(side="left")
        ttk.Button(button_frame, text="Close", command=self.window.destroy).pack(side="left", padx=(8, 0))

        # Bind Return only on the Treeview. The View button already handles Return when it has focus.
        self.tree.bind("<Return>", self._on_return_view)
        self.tree.bind("<Double-1>", self._on_return_view)
        self.window.bind("<Configure>", self._queue_column_layout, add="+")
        self.window.bind("<Destroy>", self._on_destroy, add="+")
        view_button.focus_set()
        self.app.register_csv_result_window(self)
        self.window.after_idle(self.apply_column_layout)

    def _on_destroy(self, event: tk.Event) -> None:
        if event.widget is self.window:
            self.app.unregister_csv_result_window(self)
            if self._resize_after_id is not None:
                try:
                    self.window.after_cancel(self._resize_after_id)
                except tk.TclError:
                    pass
                self._resize_after_id = None

    def _queue_column_layout(self, event: tk.Event) -> None:
        if event.widget is not self.window:
            return
        if self._resize_after_id is not None:
            try:
                self.window.after_cancel(self._resize_after_id)
            except tk.TclError:
                pass
        self._resize_after_id = self.window.after(60, self.apply_column_layout)

    def apply_column_layout(self) -> None:
        self._resize_after_id = None
        if self.tree is None:
            return
        try:
            if not self.window.winfo_exists():
                return
            self.window.update_idletasks()
        except tk.TclError:
            return

        available_width = max(self.tree.winfo_width(), self.window.winfo_width() - 60, 900)
        show_width = max(300, int(available_width * 0.55))
        volume_path_width = max(240, available_width - show_width)

        self.tree.column("Show", width=show_width, minwidth=220, anchor="w", stretch=True)
        self.tree.column("Volume/Path", width=volume_path_width, minwidth=200, anchor="w", stretch=True)

    def _on_return_view(self, event: tk.Event) -> str:
        self.view_selected()
        return "break"

    def _finish_view_action(self) -> None:
        self._view_in_progress = False
        try:
            if self.window.winfo_exists():
                self.window.focus_set()
        except tk.TclError:
            pass

    def view_selected(self) -> None:
        if self._view_in_progress:
            return

        if self.tree is None:
            return

        selected = self.tree.selection()
        if not selected:
            messagebox.showinfo("No selection", "No files are selected.", parent=self.window)
            return

        selected_indices = []
        for item_id in selected:
            if item_id.startswith("master:"):
                selected_indices.extend(getattr(self, "_master_children", {}).get(item_id, []))
            else:
                selected_indices.append(int(item_id))
        selected_indices = list(dict.fromkeys(selected_indices))
        if not enforce_open_limit(self.window, len(selected_indices)):
            return

        file_paths: List[Path] = []
        missing_paths: List[str] = []
        ambiguous_rows: List[str] = []
        seen_paths: set[str] = set()

        for row_index in selected_indices:
            if row_index < 0 or row_index >= len(self.rows):
                continue

            row = self.rows[row_index]
            file_path = resolve_setlist_path_for_row(self.paths, row)
            if file_path.name == "__TLO_AMBIGUOUS_SETLIST_IDENTITY__.txt":
                ambiguous_rows.append(f"{row.show} ({row.volume_path})")
                continue
            if not file_path.is_file():
                missing_paths.append(str(file_path))
                continue

            normalized_path = os.path.normcase(os.path.abspath(str(file_path)))
            if normalized_path not in seen_paths:
                seen_paths.add(normalized_path)
                file_paths.append(file_path)

        if ambiguous_rows:
            show_nonblocking_notice(
                self.window, "Setlist identity not available",
                "Multiple shows share the same name, but this inventory has no exact "
                "setlist mapping. Re-inventory the affected volume to rebuild "
                "setlist-index.json. No setlist was guessed.\n\n" + "\n".join(ambiguous_rows[:10]),
            )
        if missing_paths:
            show_missing_setlists_notice(self.window, missing_paths)

        if not file_paths:
            return

        self._view_in_progress = True
        reset_setlist_viewer_cascade()
        try:
            for file_path in file_paths:
                open_file_viewer_window(self.window, file_path)
        finally:
            self._finish_view_action()


class DeepSearchResultsWindow:
    def __init__(self, parent: tk.Misc, paths: AppPaths, file_paths: Sequence[Path]) -> None:
        self.paths = paths
        self.file_paths = list(file_paths)
        self.window = tk.Toplevel(parent)
        self.window.title(f"Deep Search Results ({len(self.file_paths)})")
        self.window.geometry("900x500")
        self.tree: ttk.Treeview | None = None
        self._view_in_progress = False
        self._build_window()

    def _build_window(self) -> None:
        outer = ttk.Frame(self.window, padding=12)
        outer.pack(fill="both", expand=True)

        tree_frame = ttk.Frame(outer)
        tree_frame.pack(fill="both", expand=True)

        self.tree = ttk.Treeview(tree_frame, columns=DEEP_RESULTS_COLUMN, show="headings", selectmode="extended")
        self.tree.heading("File", text="File")
        self.tree.column("File", width=860, anchor="w", stretch=True)

        vscroll = ttk.Scrollbar(tree_frame, orient="vertical", command=self.tree.yview)
        hscroll = ttk.Scrollbar(tree_frame, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=vscroll.set, xscrollcommand=hscroll.set)

        self.tree.grid(row=0, column=0, sticky="nsew")
        vscroll.grid(row=0, column=1, sticky="ns")
        hscroll.grid(row=1, column=0, sticky="ew")

        tree_frame.rowconfigure(0, weight=1)
        tree_frame.columnconfigure(0, weight=1)

        for idx, file_path in enumerate(self.file_paths):
            self.tree.insert("", "end", iid=str(idx), values=(get_display_file_name(self.paths, file_path),))

        button_frame = ttk.Frame(outer)
        button_frame.pack(fill="x", pady=(10, 0))

        view_button = ttk.Button(button_frame, text="View", command=self.view_selected, default="active")
        view_button.pack(side="left")
        ttk.Button(button_frame, text="Close", command=self.window.destroy).pack(side="left", padx=(8, 0))

        self.tree.bind("<Return>", self._on_return_view)
        self.tree.bind("<Double-1>", self._on_return_view)
        view_button.focus_set()

    def _on_return_view(self, event: tk.Event) -> str:
        self.view_selected()
        return "break"

    def _finish_view_action(self) -> None:
        self._view_in_progress = False
        try:
            if self.window.winfo_exists():
                self.window.focus_set()
        except tk.TclError:
            pass

    def view_selected(self) -> None:
        if self._view_in_progress:
            return
        if self.tree is None:
            return

        selected = self.tree.selection()
        if not selected:
            messagebox.showinfo("No selection", "No files are selected.", parent=self.window)
            return

        selected_indices = [int(item_id) for item_id in selected]
        self._view_in_progress = True
        try:
            self.window.after_idle(lambda: self._process_selected_files(selected_indices))
        except tk.TclError:
            self._view_in_progress = False

    def _process_selected_files(self, selected_indices: Sequence[int]) -> None:
        try:
            file_paths = [self.file_paths[index] for index in selected_indices if 0 <= index < len(self.file_paths)]
            if not file_paths:
                return
            if not enforce_open_limit(self.window, len(file_paths)):
                self._finish_view_action()
                return
            reset_setlist_viewer_cascade()
            self._open_file_paths_one_at_a_time(file_paths, 0)
            return
        finally:
            if 'file_paths' not in locals() or not file_paths:
                self._finish_view_action()

    def _open_file_paths_one_at_a_time(self, file_paths: Sequence[Path], index: int) -> None:
        try:
            if index >= len(file_paths) or not self.window.winfo_exists():
                self._finish_view_action()
                return
            open_file_viewer_window(self.window, file_paths[index])
            self.window.after(25, lambda: self._open_file_paths_one_at_a_time(file_paths, index + 1))
        except tk.TclError:
            self._view_in_progress = False
        except Exception as exc:
            show_nonblocking_notice(self.window, "View error", f"Unable to open selected file:\n{exc}")
            self._finish_view_action()


class SetlistViewerWindow:
    def __init__(self, parent: tk.Misc, file_path: Path, content: str) -> None:
        self.window = tk.Toplevel(parent)
        self.window.title(file_path.name)
        self.window.geometry(next_setlist_viewer_geometry(parent))

        outer = ttk.Frame(self.window, padding=12)
        outer.pack(fill="both", expand=True)

        ttk.Label(outer, text=file_path.name).pack(anchor="w", pady=(0, 8))

        text_frame = ttk.Frame(outer)
        text_frame.pack(fill="both", expand=True)

        text_widget = tk.Text(text_frame, wrap="word", font="TkTextFont")
        text_widget.insert("1.0", content)
        text_widget.configure(state="disabled")

        vscroll = ttk.Scrollbar(text_frame, orient="vertical", command=text_widget.yview)
        hscroll = ttk.Scrollbar(text_frame, orient="horizontal", command=text_widget.xview)
        text_widget.configure(yscrollcommand=vscroll.set, xscrollcommand=hscroll.set)

        text_widget.grid(row=0, column=0, sticky="nsew")
        vscroll.grid(row=0, column=1, sticky="ns")
        hscroll.grid(row=1, column=0, sticky="ew")

        text_frame.rowconfigure(0, weight=1)
        text_frame.columnconfigure(0, weight=1)

        ttk.Button(outer, text="Close", command=self.window.destroy).pack(anchor="w", pady=(10, 0))

        try:
            self.window.lift()
        except tk.TclError:
            pass


def reset_setlist_viewer_cascade() -> None:
    global _setlist_viewer_cascade_index
    _setlist_viewer_cascade_index = 0


def next_setlist_viewer_geometry(parent: tk.Misc) -> str:
    global _setlist_viewer_cascade_index

    index = _setlist_viewer_cascade_index
    _setlist_viewer_cascade_index += 1

    width = SETLIST_VIEWER_WIDTH
    height = SETLIST_VIEWER_HEIGHT

    try:
        screen_width = int(parent.winfo_screenwidth())
        screen_height = int(parent.winfo_screenheight())
    except tk.TclError:
        screen_width = 1920
        screen_height = 1080

    max_left = max(SETLIST_VIEWER_CASCADE_LEFT, screen_width - width - SETLIST_VIEWER_CASCADE_LEFT)
    max_top = max(SETLIST_VIEWER_CASCADE_TOP, screen_height - height - SETLIST_VIEWER_CASCADE_TOP)

    x_steps = max(0, (max_left - SETLIST_VIEWER_CASCADE_LEFT) // SETLIST_VIEWER_CASCADE_X_STEP)
    y_steps = max(0, (max_top - SETLIST_VIEWER_CASCADE_TOP) // SETLIST_VIEWER_CASCADE_Y_STEP)
    max_steps = min(x_steps, y_steps)

    effective_index = index
    if max_steps > 0:
        effective_index = index % (max_steps + 1)

    left = SETLIST_VIEWER_CASCADE_LEFT + (effective_index * SETLIST_VIEWER_CASCADE_X_STEP)
    top = SETLIST_VIEWER_CASCADE_TOP + (effective_index * SETLIST_VIEWER_CASCADE_Y_STEP)

    return f"{width}x{height}+{left}+{top}"


def bind_standard_entry_shortcuts(widget: EditableTextWidget) -> None:
    widget.bind("<Control-a>", select_all_entry)
    widget.bind("<Control-A>", select_all_entry)
    widget.bind("<Control-c>", copy_entry_selection)
    widget.bind("<Control-C>", copy_entry_selection)
    widget.bind("<Control-x>", cut_entry_selection)
    widget.bind("<Control-X>", cut_entry_selection)
    widget.bind("<Control-v>", paste_into_entry)
    widget.bind("<Control-V>", paste_into_entry)
    widget.bind("<Shift-Insert>", paste_into_entry)
    widget.bind("<Delete>", delete_entry_selection_or_char)
    widget.bind("<KP_Delete>", delete_entry_selection_or_char)


def is_editable_text_widget(widget: object) -> bool:
    return isinstance(widget, (tk.Entry, ttk.Entry, ttk.Combobox))


def select_all_entry(event: tk.Event) -> str:
    widget = event.widget
    if is_editable_text_widget(widget):
        widget.selection_range(0, tk.END)
        widget.icursor(tk.END)
        return "break"
    return ""


def copy_entry_selection(event: tk.Event) -> str:
    widget = event.widget
    if not is_editable_text_widget(widget):
        return ""

    try:
        selected_text = widget.selection_get()
    except tk.TclError:
        return "break"

    widget.clipboard_clear()
    widget.clipboard_append(selected_text)
    return "break"


def cut_entry_selection(event: tk.Event) -> str:
    widget = event.widget
    if not is_editable_text_widget(widget):
        return ""

    try:
        selected_text = widget.selection_get()
        sel_first = widget.index("sel.first")
        sel_last = widget.index("sel.last")
    except tk.TclError:
        return "break"

    widget.clipboard_clear()
    widget.clipboard_append(selected_text)
    widget.delete(sel_first, sel_last)
    return "break"


def paste_into_entry(event: tk.Event) -> str:
    widget = event.widget
    if not is_editable_text_widget(widget):
        return ""

    try:
        pasted_text = widget.clipboard_get()
    except tk.TclError:
        return "break"

    try:
        sel_first = widget.index("sel.first")
        sel_last = widget.index("sel.last")
        widget.delete(sel_first, sel_last)
        insert_at = sel_first
    except tk.TclError:
        insert_at = widget.index(tk.INSERT)

    widget.insert(insert_at, pasted_text)
    return "break"


def delete_entry_selection_or_char(event: tk.Event) -> str:
    widget = event.widget
    if not is_editable_text_widget(widget):
        return ""

    try:
        sel_first = widget.index("sel.first")
        sel_last = widget.index("sel.last")
        widget.delete(sel_first, sel_last)
        return "break"
    except tk.TclError:
        pass

    cursor = widget.index(tk.INSERT)
    if cursor < len(widget.get()):
        widget.delete(cursor)
    return "break"


def strip_outer_quotes(value: str) -> str:
    stripped = value.strip()
    if len(stripped) >= 2 and stripped[0] == stripped[-1] and stripped[0] in ("'", '"'):
        return stripped[1:-1].strip()
    return stripped


def parse_cli_args(argv: Sequence[str]) -> tuple[Path, str | None]:
    env_value = strip_outer_quotes(os.environ.get(TLOHOME_ENV_VAR, ""))
    tlohome_arg_value: str | None = None
    mytlo_arg_value: str | None = None
    find_value: str | None = None

    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg in ("-h", "--help"):
            print(HELP_TEXT)
            raise SystemExit(0)

        if arg in ("--TLOHome", "--tlo-home", "--myTLO"):
            if i + 1 >= len(argv):
                raise AppConfigError(f"{arg} requires a value.")
            value = strip_outer_quotes(argv[i + 1])
            if arg == "--myTLO":
                mytlo_arg_value = value
            else:
                tlohome_arg_value = value
            i += 2
            continue

        if arg == "--find":
            if i + 1 >= len(argv):
                raise AppConfigError("--find requires a value.")
            find_value = strip_outer_quotes(argv[i + 1])
            i += 2
            continue

        raise AppConfigError(f"Unknown argument: {arg}")

    if mytlo_arg_value and tlohome_arg_value and os.path.normcase(os.path.normpath(mytlo_arg_value)) != os.path.normcase(os.path.normpath(tlohome_arg_value)):
        raise AppConfigError("--TLOHome and --myTLO disagree; specify only one home.")
    tlohome_value = tlohome_arg_value or mytlo_arg_value or env_value
    if not tlohome_value:
        from tlo_msi_install_mode import saved_msi_data_home_for_executable
        tlohome_value = saved_msi_data_home_for_executable()
    if not tlohome_value:
        raise AppConfigError(missing_tlo_home_message("tlo-search"))
    tlohome_path = validate_tlohome(tlohome_value)
    return tlohome_path, find_value

def validate_tlohome(value: str) -> Path:
    cleaned = strip_outer_quotes(value)
    if not cleaned:
        raise AppConfigError("TLOHome must be non-empty.")

    path = Path(cleaned)
    if not path.is_absolute():
        raise AppConfigError(f"TLOHome must be a full path: {cleaned}")
    if not path.exists():
        raise AppConfigError(f"TLOHome does not exist: {path}")
    if not path.is_dir():
        raise AppConfigError(f"TLOHome is not a directory: {path}")
    if not os.access(path, os.R_OK | os.X_OK):
        raise AppConfigError(f"TLOHome is not accessible: {path}")

    return path


def build_paths(tlohome: Path) -> AppPaths:
    return AppPaths(
        tlohome=tlohome,
        bootlist_csv=tlohome / "bootlist.csv",
        setlist_dir=tlohome / "setlists",
    )


from tlo_security import csv_formula_unescape


def format_bootlist_search_error(path: Path, error: Exception) -> str:
    """Name the damaged input and a useful remedy, not an unrelated CSV failure."""
    if isinstance(error, UnicodeError):
        return (f"Cannot read bootlist.csv as UTF-8:\n{path}\n\n"
                "Re-save the file as CSV UTF-8, then retry Search. No changes were made.")
    if isinstance(error, csv.Error):
        return f"Invalid bootlist.csv structure:\n{path}\n\n{error}"
    if isinstance(error, OSError):
        return f"Cannot open bootlist.csv:\n{path}\n\n{error}"
    return f"Unable to search bootlist.csv:\n{path}\n\n{error}"


def load_bootlist_rows(csv_path: Path) -> List[CsvRow]:
    rows: List[CsvRow] = []

    with csv_path.open("r", encoding="utf-8-sig", newline="") as handle:
        first_line = handle.readline()
        delimiter = ","
        stripped_first = first_line.strip()
        if stripped_first.casefold().startswith("sep=") and len(stripped_first) >= 5:
            delimiter = stripped_first[4]
        else:
            handle.seek(0)

        reader = csv.reader(handle, delimiter=delimiter)

        # Always skip the header row. Header text is ignored.
        next(reader, None)

        for raw_row in reader:
            if not raw_row or not any((value or "").strip() for value in raw_row):
                continue

            padded = list(raw_row[:2])
            while len(padded) < 2:
                padded.append("")

            rows.append(
                CsvRow(
                    show=csv_formula_unescape((padded[0] or "").strip()),
                    volume_path=csv_formula_unescape((padded[1] or "").strip()),
                )
            )

    return attach_recording_relationships(csv_path.parent, rows)


def attach_recording_relationships(home: Path, rows: Sequence[CsvRow]) -> List[CsvRow]:
    """Join only exact show/path pairs; ignore missing or stale sidecars."""
    import json
    try:
        with (home / "recording-relationships.json").open("r", encoding="utf-8") as handle:
            entries = json.load(handle)
        lookup = {(entry["show"], entry["volume_path"]): entry for entry in entries
                  if isinstance(entry, dict) and isinstance(entry.get("show"), str)
                  and isinstance(entry.get("volume_path"), str)}
    except (OSError, ValueError, TypeError, KeyError):
        return list(rows)
    output = []
    for row in rows:
        entry = lookup.get((row.show, row.volume_path), {})
        try:
            part = int(entry.get("relationship_part") or 0)
        except (ValueError, TypeError):
            part = 0
        output.append(CsvRow(row.show, row.volume_path,
            str(entry.get("relationship_base") or ""),
            str(entry.get("relationship_family") or ""),
            str(entry.get("relationship_kind") or ""), part))
    return output


def group_search_rows(rows: Sequence[CsvRow]):
    """Preserve exact child identities and order parts by their explicit index."""
    indexed = {}
    for i, row in enumerate(rows):
        key = (row.family, row.master) if row.family and row.master and row.relationship_kind != "uncertain" else ("single", i)
        indexed.setdefault(key, []).append(i)
    result = []
    for key, indices in indexed.items():
        master = rows[indices[0]].master if key[0] != "single" else ""
        if len(indices) == 1 and rows[indices[0]].relationship_kind == "primary":
            master = ""
        indices.sort(key=lambda i: (rows[i].part, rows[i].relationship_kind == "copy", rows[i].show.casefold()))
        result.append((master, indices))
    return result


def tokenize_search_expression(text: str) -> List[str]:
    """Tokenize explicit boolean syntax while preserving literal show qualifiers."""
    text = text.translate(str.maketrans({"\u2018": "'", "\u2019": "'", "\u02bc": "'"}))
    tokens: List[str] = []
    term_buffer: List[str] = []
    quote_char: str | None = None
    parenthesis_types: List[bool] = []
    i = 0

    def flush_term() -> None:
        term = "".join(term_buffer).strip()
        term_buffer.clear()
        if term:
            tokens.append(term)

    def is_actual_quote(index: int, char: str) -> bool:
        # A real closing quote must be a term boundary; the apostrophe in
        # Gilley's is not a close for the leading apostrophe in 'Til Tuesday.
        for j in range(index + 1, len(text)):
            if text[j] != char:
                continue
            if j + 1 == len(text) or text[j + 1].isspace() or text[j + 1] in ")|":
                return True
        return False

    def group_ending(open_at: int) -> int:
        depth = 0
        for j in range(open_at, len(text)):
            if text[j] == "(":
                depth += 1
            elif text[j] == ")":
                depth -= 1
                if depth == 0:
                    return j
        return -1

    while i < len(text):
        ch = text[i]
        if quote_char is not None:
            term_buffer.append(ch)
            if ch == quote_char and (i + 1 == len(text) or text[i + 1].isspace() or text[i + 1] in ")|"):
                quote_char = None
            i += 1
            continue
        if ch in ('"', "'"):
            if not "".join(term_buffer).strip() and is_actual_quote(i, ch):
                quote_char = ch
            term_buffer.append(ch)
            i += 1
            continue
        if ch == "(":
            close = group_ending(i)
            expression = text[i + 1:close].casefold() if close >= 0 else ""
            is_group = bool(close >= 0 and ("|and|" in expression or "|or|" in expression)
                            and not "".join(term_buffer).strip())
            parenthesis_types.append(is_group)
            if is_group:
                flush_term()
                tokens.append(ch)
            else:
                term_buffer.append(ch)
            i += 1
            continue
        if ch == ")":
            if not parenthesis_types:
                raise SearchExpressionError("Unexpected closing parenthesis in search expression.")
            is_group = parenthesis_types.pop()
            if is_group:
                flush_term()
                tokens.append(ch)
            else:
                term_buffer.append(ch)
            i += 1
            continue
        if text[i:i + 5].casefold() == "|and|":
            flush_term()
            tokens.append("|AND|")
            i += 5
            continue
        if text[i:i + 4].casefold() == "|or|":
            flush_term()
            tokens.append("|OR|")
            i += 4
            continue
        term_buffer.append(ch)
        i += 1
    if quote_char is not None:
        raise SearchExpressionError("Missing closing quote in search expression.")
    flush_term()
    return tokens


def build_search_predicate(search_text: str) -> Callable[[str], bool]:
    if not search_text.strip():
        return lambda _haystack: True

    # An ordinary pasted show name is a literal search, including apostrophes
    # and (Early Show) qualifiers. Only explicit |AND| / |OR| selects grammar.
    if "|and|" not in search_text.casefold() and "|or|" not in search_text.casefold():
        literal = normalize_search_text(strip_outer_quotes(search_text.strip()))
        return lambda haystack: literal in normalize_search_text(haystack)
    tokens = tokenize_search_expression(search_text)
    if len(tokens) > 1024 or tokens.count("(") > 64:
        raise SearchExpressionError("Search expression exceeds safe complexity limits.")
    tree = ExpressionParser(tokens).parse()
    return lambda haystack: tree.evaluate(normalize_search_text(haystack))


def search_rows(rows: Sequence[CsvRow], search_text: str) -> List[CsvRow]:
    predicate = build_search_predicate(search_text)
    return [row for row in rows if predicate(row.search_text())]


def search_setlist_files(setlist_dir: Path, search_text: str) -> List[Path]:
    predicate = build_search_predicate(search_text)
    matched_files: List[Path] = []

    for file_path in iter_setlist_files(setlist_dir):
        try:
            content = read_text_file(file_path)
        except Exception:
            continue

        if predicate(content):
            matched_files.append(file_path)

    matched_files.sort(key=lambda path: str(path).casefold())
    return matched_files


def iter_setlist_files(setlist_dir: Path) -> Iterable[Path]:
    for file_path in setlist_dir.rglob("*"):
        if file_path.is_file():
            yield file_path


def enforce_open_limit(parent: tk.Misc, selection_count: int) -> bool:
    if selection_count > MAX_SETLIST_FILES_TO_OPEN:
        messagebox.showerror(
            "Too many files selected",
            f"Cannot open {selection_count} setlist files at once. The hard limit is {MAX_SETLIST_FILES_TO_OPEN}.",
            parent=parent,
        )
        return False

    if selection_count > MAX_FILES_TO_OPEN_WITHOUT_PROMPT:
        return messagebox.askyesno(
            "Confirm open",
            f"You're trying to open {selection_count} files!  Are you sure?",
            default=messagebox.NO,
            parent=parent,
        )

    return True


def show_missing_setlists_notice(parent: tk.Misc, missing_paths: Sequence[str]) -> None:
    missing_text = "\n".join(str(path) for path in missing_paths[:10])
    if len(missing_paths) > 10:
        missing_text += f"\n... and {len(missing_paths) - 10} more"
    show_nonblocking_notice(
        parent,
        "Setlist not found",
        f"Setlist file not found:\n{missing_text}",
    )


def show_nonblocking_notice(parent: tk.Misc, title: str, message: str) -> None:
    """Show a small app-owned notice without grab/wait/modal behavior."""
    try:
        notice = tk.Toplevel(parent)
    except tk.TclError:
        return

    notice.title(title)
    notice.geometry("620x220")

    outer = ttk.Frame(notice, padding=12)
    outer.pack(fill="both", expand=True)

    ttk.Label(outer, text=title, font="TkHeadingFont").pack(anchor="w", pady=(0, 8))

    text = tk.Text(outer, wrap="word", height=7, font="TkTextFont")
    text.insert("1.0", message)
    text.configure(state="disabled")
    text.pack(fill="both", expand=True)

    button_frame = ttk.Frame(outer)
    button_frame.pack(fill="x", pady=(10, 0))

    def close_notice() -> None:
        try:
            notice.destroy()
        except tk.TclError:
            pass

    ok_button = ttk.Button(button_frame, text="OK", command=close_notice)
    ok_button.pack(side="left")
    notice.protocol("WM_DELETE_WINDOW", close_notice)


def open_file_viewer_window(parent: tk.Misc, file_path: Path) -> None:
    if not file_path.is_file():
        show_nonblocking_notice(parent, "Setlist not found", f"Setlist file not found:\n{file_path}")
        return

    try:
        content = read_text_file(file_path)
    except Exception as exc:
        show_nonblocking_notice(parent, "Read error", f"Failed to read:\n{file_path}\n\n{exc}")
        return

    SetlistViewerWindow(parent, file_path, content)


def open_setlist_window(parent: tk.Misc, paths: AppPaths, show_name: str) -> None:
    if not show_name:
        show_nonblocking_notice(parent, "Setlist error", "Selected row does not contain a show name.")
        return

    file_path = resolve_setlist_path_from_show(paths, show_name)
    open_file_viewer_window(parent, file_path)


def make_setlist_filename_from_show(show_name: str) -> str:
    # Use the inventory/postprocess filename creator directly.  Search must not
    # carry an independent normalization rule: full and partial date dashes,
    # punctuation, truncation, and the .txt suffix all come from postprocess.
    return setlist_filename_from_show_name(show_name, fallback="Show")


def resolve_setlist_path_from_show(paths: AppPaths, show_name: str) -> Path:
    return paths.setlist_dir / make_setlist_filename_from_show(show_name)


def resolve_setlist_path_for_row(paths: AppPaths, row: CsvRow) -> Path:
    """Resolve View from the exact bootlist row, not a non-unique show title.

    If two rows share a Show and the index is missing, do not guess a setlist.
    Older single-show inventories keep their legacy filename behavior.
    """
    index_path = paths.tlohome / "setlist-index.json"
    try:
        import json
        if index_path.stat().st_size > 32 * 1024 * 1024:
            raise ValueError("setlist index is too large")
        with index_path.open("r", encoding="utf-8") as handle:
            entries = json.load(handle)
        matches = [entry["setlist"] for entry in entries if isinstance(entry, dict)
                   and entry.get("show") == row.show and entry.get("volume_path") == row.volume_path
                   and isinstance(entry.get("setlist"), str)]
        if len(matches) == 1:
            name = matches[0]
            if name == Path(name).name and name.lower().endswith(".txt"):
                return paths.setlist_dir / name
    except (OSError, ValueError, TypeError, KeyError):
        pass
    try:
        same_show_count = sum(r.show == row.show for r in load_bootlist_rows(paths.bootlist_csv))
    except (OSError, UnicodeError, csv.Error):
        same_show_count = 2  # fail closed on unreadable identity data
    if same_show_count > 1:
        return paths.setlist_dir / "__TLO_AMBIGUOUS_SETLIST_IDENTITY__.txt"
    return resolve_setlist_path_from_show(paths, row.show)


def resolve_setlist_paths_from_show(paths: AppPaths, show_name: str) -> List[Path]:
    file_path = resolve_setlist_path_from_show(paths, show_name)
    if file_path.is_file():
        return [file_path]
    return []


def get_display_file_name(paths: AppPaths, file_path: Path) -> str:
    try:
        return str(file_path.relative_to(paths.setlist_dir))
    except ValueError:
        return file_path.name


def read_text_file(file_path: Path) -> str:
    """Read one setlist through the shared bounded, format-aware text reader."""
    return read_text_file_full(str(file_path))


def show_config_error_dialog(message: str) -> None:
    root = tk.Tk()
    install_window_icon(root, "search")
    root.withdraw()
    try:
        messagebox.showerror("Error", message, parent=root)
    finally:
        root.destroy()


def main(argv: Sequence[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)

    try:
        tlohome, initial_find = parse_cli_args(argv)
    except SystemExit as exc:
        return int(exc.code)
    except AppConfigError as exc:
        if str(exc).startswith(SETUP_HEADING):
            return report_missing_tlo_home("tlo-search")
        try:
            show_config_error_dialog(str(exc))
        except Exception:
            print(f"Error: {exc}", file=sys.stderr)
        return 2

    root = tk.Tk()
    install_window_icon(root, "search")
    paths = build_paths(tlohome)
    BootlistSearchApp(root, paths, initial_find)

    try:
        root.mainloop()
    except KeyboardInterrupt:
        return 130

    return 0


if __name__ == "__main__":
    sys.exit(main())
