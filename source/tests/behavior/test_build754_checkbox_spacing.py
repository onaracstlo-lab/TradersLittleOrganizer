"""Main-window checkbox rows stay compact without changing option behavior."""
import ast
from textwrap import dedent
from pathlib import Path

import pytest

from tlo_options import GUI_CHECKBOX_OPTIONS, OPTIONS_BY_FIELD
from tests.behavior.test_gui_behavior import _load_gui_module

ROOT = Path(__file__).resolve().parents[2]
WRAPPED = {"tag_copy_and_delete_enabled", "thorough_setlist_matching", "delete_extra_tags"}
COLUMN = ("compliant", "rename_compliantly", "as_is_artist_name", "proper_grammar", "deep_audio_check")
pytestmark = pytest.mark.behavior


def test_wrapped_checkboxes_span_available_cells_without_changing_registry():
    source = (ROOT / "tlo-main.py").read_text(encoding="utf-8")
    block = source[source.index("checkbox_frame = ttk.Frame(options_frame)"):source.index("self.dry_run_checkbox = ttk.Checkbutton")]
    tree = ast.parse(dedent("        " + block))
    # Validate the condition controlling the row-span assignment, not just a token.
    conditions = [
        node.test for node in ast.walk(tree)
        if isinstance(node, ast.If) and any(
            isinstance(stmt, ast.Assign)
            and any(isinstance(target, ast.Subscript) and isinstance(target.slice, ast.Constant)
                    and target.slice.value == "rowspan" for target in stmt.targets)
            and isinstance(stmt.value, ast.Constant) and stmt.value.value == 2
            for stmt in node.body)
    ]
    assert len(conditions) == 1
    assert ast.literal_eval(conditions[0].comparators[0]) == WRAPPED
    occupied = {(o.gui_row, o.gui_col) for o in GUI_CHECKBOX_OPTIONS} | {(2, 3)}
    for field in WRAPPED:
        opt = OPTIONS_BY_FIELD[field]
        assert (opt.gui_row + 1, opt.gui_col) not in occupied
    assert [(OPTIONS_BY_FIELD[field].gui_row, OPTIONS_BY_FIELD[field].gui_col)
            for field in COLUMN] == [(r, 1) for r in range(5)]
    assert 'uniform="main_checkbox_rows"' in block


@pytest.fixture
def checkbox_root():
    tk = pytest.importorskip("tkinter")
    try:
        root = tk.Tk()
    except tk.TclError:
        pytest.skip("Tk display required for checkbox geometry")
    root.withdraw()
    try:
        yield root
    finally:
        root.destroy()


@pytest.mark.gui
def test_actual_checkbox_geometry_compacts_group_below(checkbox_root, monkeypatch, tmp_path):
    tk_root = checkbox_root
    gui = _load_gui_module()
    monkeypatch.setenv("TLOHome", str(tmp_path))
    app = gui.App(tk_root, gui._parse_gui_command_line([]))
    tk_root.deiconify()
    tk_root.update_idletasks()
    widgets = app.checkbox_widgets
    frame = widgets[COLUMN[0]].master
    y = [widgets[field].winfo_y() for field in COLUMN]
    steps = [b - a for a, b in zip(y, y[1:])]
    assert steps[0] > 0 and max(steps) - min(steps) <= 1
    for field in WRAPPED:
        assert int(widgets[field].grid_info()["rowspan"]) == 2
    corruption = app.corrupt_files_combo.master
    new_y = corruption.winfo_rooty()
    new_deep = widgets["deep_audio_check"].winfo_y()
    assert new_y >= frame.winfo_rooty() + frame.winfo_height()
    # Recreate the old grid in the same window and font/theme. It must place
    # Deep Audio Check and the corruption group lower than the new grid.
    for row in range(5):
        frame.rowconfigure(row, uniform="")
    for field in ("thorough_setlist_matching", "delete_extra_tags"):
        widgets[field].grid_configure(rowspan=1)
    tk_root.update_idletasks()
    assert widgets["deep_audio_check"].winfo_y() > new_deep
    assert corruption.winfo_rooty() > new_y
