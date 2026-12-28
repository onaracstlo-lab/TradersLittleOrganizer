from tlo_version import VERSION as _TLO_CANONICAL_VERSION
__version__ = _TLO_CANONICAL_VERSION

import argparse
from dataclasses import dataclass
from typing import Any, Callable, Optional, Sequence

from tlo_setlistfm_lookup import ENV_API_KEY, ENV_UPGRADE_API_KEY, ENV_UPGRADE_API_KEY_ALIASES, upgrade_api_key_available


LOOKUP_DEPENDENCY_ERROR = "--setlistfm-lookup requires --etree-lookup on the command line."
COMPLIANT_RENAME_CONFLICT_ERROR = "--compliant and --rename-compliantly are mutually exclusive."
SETLISTFM_UPGRADE_KEY_ERROR = (
    f"--setlistfm-upgrade requires a valid {ENV_API_KEY}. If legacy {ENV_UPGRADE_API_KEY} "
    f"or {ENV_UPGRADE_API_KEY_ALIASES[0]} is configured, it must contain the same setlist.fm API key; otherwise remove it."
)


def parse_bool(value):
    val = str(value).strip().lower()
    true_values = {"true", "t", "yes", "y", "1"}
    false_values = {"false", "f", "no", "n", "0"}
    if val in true_values:
        return True
    if val in false_values:
        return False
    raise argparse.ArgumentTypeError(
        f"Invalid boolean value '{value}' (use true/false, yes/no, y/n, 1/0)."
    )


def parse_percent_0_100(value):
    try:
        num = int(str(value).strip())
    except Exception:
        raise argparse.ArgumentTypeError("percentage must be an integer from 0 through 100")
    if num < 0 or num > 100:
        raise argparse.ArgumentTypeError("percentage must be an integer from 0 through 100")
    return num


def parse_corrupt_file_policy(value):
    val = str(value or "keep").strip().lower()
    if val not in {"keep", "delete"}:
        raise argparse.ArgumentTypeError("corrupt-files must be keep or delete")
    return val


def parse_corrupt_folder_policy(value):
    val = str(value or "never").strip().lower()
    if val not in {"never", "all", "threshold"}:
        raise argparse.ArgumentTypeError("corrupt-folders must be never, all, or threshold")
    return val


def parse_max_workers(value):
    try:
        num = int(str(value).strip())
    except Exception:
        raise argparse.ArgumentTypeError("max-workers must be an integer >= 0")
    if num < 0:
        raise argparse.ArgumentTypeError("max-workers must be an integer >= 0")
    return num


def parse_compliant_artist_mode(value):
    val = str(value or "").strip().lower().replace("_", "-")
    aliases = {
        "master": "master",
        "m": "master",
        "db": "master",
        "artist-db": "master",
        "artistdb": "master",
        "as-is": "as-is",
        "asis": "as-is",
        "as is": "as-is",
        "raw": "as-is",
        "a": "as-is",
    }
    if val in aliases:
        return aliases[val]
    raise argparse.ArgumentTypeError("compliant-artist-mode must be master or as-is")


def parse_performance_mode(value):
    val = str(value or "balanced").strip().lower()
    choices = {"gentle", "balanced", "fast", "extreme"}
    if val not in choices:
        raise argparse.ArgumentTypeError("performance-mode must be gentle, balanced, fast, or extreme")
    return val


@dataclass(frozen=True)
class Option:
    config_field: str
    flag: str
    kind: str
    default: Any = False
    choices: Sequence[str] = ()
    help: str = ""
    gui: Optional[str] = None
    gui_label: str = ""
    gui_row: int = 0
    gui_col: int = 0
    metavar: str = ""
    type_func: Optional[Callable[[Any], Any]] = None
    suppress_absent: bool = False


OPTIONS = [
    Option(
        "silent", "--silent", "flag",
        help="Suppress all console output.",
    ),
    Option(
        "compliant", "--compliant", "flag",
        gui="checkbox", gui_label="Compliant", gui_row=0, gui_col=1,
        help="Read Artist YYYY-MM-DD Venue Location or Artist - Album with spaces around the separator. Mutually exclusive with --rename-compliantly.",
    ),
    Option(
        "compliant_artist_mode", "--compliant-artist-mode", "choice",
        default="", choices=("master", "as-is"), metavar="MODE",
        type_func=parse_compliant_artist_mode, suppress_absent=True,
        help=argparse.SUPPRESS,
    ),
    Option(
        "as_is_artist_name", "--as-is-artist-name", "flag",
        gui="checkbox", gui_label="As-Is Artist Name", gui_row=2, gui_col=1,
        help="Preserve the artist name as found in show metadata instead of replacing a matched alias with the Artist DB master name.",
    ),
    Option(
        "proper_grammar", "--proper-grammar", "flag",
        gui="checkbox", gui_label="Proper Grammar", gui_row=3, gui_col=1,
        help="Prefer a DB-backed last-name-first or article-suffix alias for output naming when available. As-Is Artist Name overrides this preference.",
    ),
    Option(
        "deep_audio_check", "--deep-audio-check", "flag",
        gui="checkbox", gui_label="Deep Audio Check", gui_row=4, gui_col=1,
        help="Decode each complete audio stream with TLO's bundled ffmpeg during corruption validation. Slower; default off.",
    ),
    Option(
        "tag_during_inventory", "--tag-during-inventory", "flag",
        gui="checkbox", gui_label="Tag In Place", gui_row=0, gui_col=2,
        help="Tag audio files in place during Full Inventory and supported Add Shows processing, writing success results to tagsN.txt and errors to tageN.txt under TLOHome/logs.",
    ),
    Option(
        "tag_copy_during_inventory", "--tag-copy-during-inventory", "flag",
        gui="checkbox", gui_label="Tag Copy", gui_row=1, gui_col=2,
        help="During Full Inventory, copy each identified music folder to --tag-copy-destination, verify its recursive paths, folder structure, and file sizes, and tag the copy instead of the original.",
    ),
    Option(
        "rename_compliantly", "--rename-compliantly", "flag",
        gui="checkbox", gui_label="Rename Compliantly", gui_row=1, gui_col=1,
        help="Rename a folder using the resolved Show Name. Mutually exclusive with --compliant. In Full Inventory with no tagging/copy mode, rename the original folder in place without writing audio tags.",
    ),
    Option(
        "add_identified_events", "--add-identified-events", "flag",
        gui="checkbox", gui_label="Add Identified Events", gui_row=4, gui_col=2,
        help="Opt in to adding supported events to new show identities; existing inventory is protected. Default: evidence only.",
    ),
    Option(
        "convert_shn", "--convert-shn", "flag",
        gui="checkbox", gui_label="Convert shn", gui_row=1, gui_col=3,
        help="Convert .shn/.shnf files to .flac during Tag, Full Inventory, or Add Shows; place originals in Trash or same-volume recoverable holding after verified conversion; never hard-delete them.",
    ),
    Option(
        "artist_in_album", "--no-artist-in-album", "store_false",
        default=True, gui="checkbox", gui_label="Artist In Album Tag", gui_row=0, gui_col=3,
        help="Omit the artist-name prefix from Album tags outside Compliant mode. By default, dated performance Album tags begin with the artist name. Compliant dated albums always include the artist and dash albums use only the title.",
    ),
    Option(
        "tag_copy_destination", "--tag-copy-destination", "text",
        default="", metavar="DIR",
        help="Destination parent directory used with --tag-copy-during-inventory.",
    ),
    Option(
        "tag_copy_and_delete_enabled", "--tag-copy-delete-original", "flag",
        gui="checkbox", gui_label="Tag Copy/Delete Original", gui_row=2, gui_col=2,
        help="Select Tag Copy/Delete Original mode. Same-partition transfers are directory moves with no size comparison; cross-partition transfers require matching relative paths, folder structure, file sizes, and SHA-256 contents before source deletion.",
    ),
    Option(
        "tag_copy_and_delete_path", "--tag-copy-and-delete", "text",
        default="", metavar="DIR",
        help="Inventory-time destination parent directory. Same-partition transfers use a directory move without size checks. Cross-partition transfers verify the copied relative paths, folder structure, file sizes, and SHA-256 contents before deleting the original and inventorying the destination.",
    ),
    Option(
        "etree_lookup", "--etree-lookup", "flag",
        gui="checkbox", gui_label="etreeDB", gui_row=0, gui_col=0,
        help="Look up venue/location from eTreeDB after artist and yyyy-mm-dd date are identified.",
    ),
    Option(
        "setlistfm_lookup", "--setlistfm-lookup", "flag",
        gui="checkbox", gui_label="setlist.fm", gui_row=1, gui_col=0,
        help="If eTreeDB returns no usable result, look up venue/location from setlist.fm. Requires --etree-lookup on the command line.",
    ),
    Option(
        "setlistfm_upgrade", "--setlistfm-upgrade", "flag",
        gui="checkbox", gui_label="setlist.fm Upgrade", gui_row=2, gui_col=0,
        help="When setlist.fm lookup is enabled, use upgraded access limits of 14 requests/second and 48,000 requests/day. Select only if your setlist.fm access has been approved for upgraded limits. Requires SETLISTFM_API_KEY; no duplicate secret is needed.",
    ),
    Option(
        "thorough_setlist_matching", "--thorough-setlist-matching", "flag",
        gui="checkbox", gui_label="Thorough Setlist Matching", gui_row=3, gui_col=0,
        help=(
            "Collect and compare additional local and enabled online setlist candidates for better track-title accuracy. "
            "In non-compliant mode, also try a bounded date/venue reverse lookup for an unresolved artist. Only online sources explicitly enabled by their own lookup options are used. This can substantially increase "
            "processing time and online lookups. When setlist.fm "
            "is enabled without setlist.fm upgrade, thorough coverage remains constrained by the normal setlist.fm "
            "rate/call limits; enable setlist.fm upgrade for broader/faster setlist.fm evidence collection."
        ),
    ),
    Option(
        "delete_extra_tags", "--delete-extra-tags", "flag",
        gui="checkbox", gui_label="Delete Extra Tags", gui_row=3, gui_col=3,
        help="When tagging, remove all metadata except Artist, Album, Track Number, and Track Title. Default off.",
    ),
    Option(
        "corrupt_files", "--corrupt-files", "choice",
        default="keep", choices=("keep", "delete"), metavar="ACTION",
        type_func=parse_corrupt_file_policy,
        help="Individual corrupt-file handling when the containing folder is retained: keep reports the corrupt files without moving them; delete moves the corrupt files to the OS Trash/Recycle Bin. Default keep and report.",
    ),
    Option(
        "corrupt_folders", "--corrupt-folders", "choice",
        default="never", choices=("never", "all", "threshold"), metavar="POLICY",
        type_func=parse_corrupt_folder_policy,
        help="Folder-removal policy for proven corruption: never means never remove a folder because of corruption; all removes a folder only when 100%% of its directly inventoried audio is corrupt; threshold removes a folder when its proven corruption percentage is at or above --corrupt-folder-threshold. Default never.",
    ),
    Option(
        "corrupt_folder_threshold", "--corrupt-folder-threshold", "int",
        default=100, metavar="PERCENT", type_func=parse_percent_0_100, suppress_absent=True,
        help="Folder corruption percentage, 0-100 inclusive, used only with --corrupt-folders threshold. All music files count toward the total and formats without a tag writer count as good. The option is required in threshold mode and rejected for the other folder policies.",
    ),
    Option(
        "performance_mode", "--performance-mode", "choice",
        default="balanced", choices=("gentle", "balanced", "fast", "extreme"),
        metavar="MODE", type_func=parse_performance_mode, gui="combo", gui_label="Performance Mode",
        help="Inventory load mode: gentle, balanced, fast, or extreme.",
    ),
    Option(
        "max_workers", "--max-workers", "int",
        default=0, metavar="N", type_func=parse_max_workers, gui="entry", gui_label="Max Workers",
        suppress_absent=True,
        help="Maximum search-path worker processes. Use 0 for the performance-mode default.",
    ),
    Option(
        "search_path_override", "--search-path", "text",
        default="", metavar="STRING", gui="entry", gui_label="Path(s)",
        help=(
            "Required inventory input. Accepts one or more semicolon-separated path entries using the same "
            "optional [Volume], --/slam, --/copy, and --/copy-delete grammar as an inventory-control text file. "
            "An entry ending in .txt is read as an inventory-control text file using the former toBeInventoried.txt format."
        ),
    ),
    Option(
        "current_storage_volume", "--current-storage-volume", "text",
        default=None, metavar="STRING",
        help="Prepopulate Add to Inventory storage/volume. Overrides TLOCurrentStorage.",
    ),
]

OPTIONS_BY_FIELD = {option.config_field: option for option in OPTIONS}


def iter_options(fields: Optional[Sequence[str]] = None):
    if fields is None:
        yield from OPTIONS
        return
    field_set = set(fields)
    for option in OPTIONS:
        if option.config_field in field_set:
            yield option


def add_option_to_parser(parser: argparse.ArgumentParser, option: Option) -> None:
    kwargs = {"dest": option.config_field, "help": option.help}
    if option.metavar:
        kwargs["metavar"] = option.metavar
    if option.kind == "flag":
        parser.add_argument(option.flag, action="store_true", **kwargs)
        return
    if option.kind == "store_false":
        kwargs["default"] = option.default
        parser.add_argument(option.flag, action="store_false", **kwargs)
        return
    if option.kind == "choice":
        kwargs["choices"] = tuple(option.choices)
        kwargs["type"] = option.type_func or str
    elif option.kind == "int":
        kwargs["type"] = option.type_func or int
    elif option.kind == "text":
        kwargs["type"] = option.type_func or str
    else:
        raise ValueError(f"Unsupported option kind: {option.kind}")
    if option.suppress_absent:
        kwargs["default"] = argparse.SUPPRESS
    else:
        kwargs["default"] = option.default
    if option.config_field == 'tag_copy_and_delete_path':
        parser.add_argument(option.flag, '--tag-move-to', **kwargs)
    else:
        parser.add_argument(option.flag, **kwargs)


def add_options_to_parser(parser: argparse.ArgumentParser, fields: Optional[Sequence[str]] = None) -> None:
    for option in iter_options(fields):
        add_option_to_parser(parser, option)


def option_defaults(fields: Optional[Sequence[str]] = None) -> dict:
    return {option.config_field: option.default for option in iter_options(fields)}



def defensive_corruption_policy_values(source) -> tuple[str, str, int]:
    """Return fail-closed corruption values when a malformed caller omits fields.

    Normal configured values are preserved. Missing/invalid values fail toward
    keep/never/100 so an incomplete configuration cannot become more destructive.
    """
    def read(name, default=None):
        if isinstance(source, dict):
            return source.get(name, default)
        return getattr(source, name, default)

    raw_files = str(read("corrupt_files", "") or "").strip().casefold()
    raw_folders = str(read("corrupt_folders", "") or "").strip().casefold()
    files = raw_files if raw_files in {"keep", "delete"} else "keep"
    folders = raw_folders if raw_folders in {"never", "all", "threshold"} else "never"
    raw_threshold = read("corrupt_folder_threshold", 100)
    try:
        threshold = 100 if raw_threshold is None else int(raw_threshold)
    except (TypeError, ValueError):
        threshold = 100
    threshold = max(0, min(100, threshold))
    return files, folders, threshold

def namespace_values(namespace: argparse.Namespace, fields: Optional[Sequence[str]] = None) -> dict:
    return {
        option.config_field: getattr(namespace, option.config_field, option.default)
        for option in iter_options(fields)
    }


def validate_corruption_policy(values: dict, *, require_explicit_threshold: bool = False) -> None:
    """Validate the independent corrupt-file and corrupt-folder policy fields."""
    file_policy = parse_corrupt_file_policy(values.get("corrupt_files", "keep"))
    folder_policy = parse_corrupt_folder_policy(values.get("corrupt_folders", "never"))
    threshold_present = "corrupt_folder_threshold" in values and values.get("corrupt_folder_threshold") is not None

    if folder_policy == "threshold":
        if require_explicit_threshold and not threshold_present:
            raise ValueError("--corrupt-folders threshold requires --corrupt-folder-threshold PERCENT.")
        if threshold_present:
            values["corrupt_folder_threshold"] = parse_percent_0_100(values.get("corrupt_folder_threshold"))
    elif threshold_present and require_explicit_threshold:
        raise ValueError("--corrupt-folder-threshold is only valid with --corrupt-folders threshold.")

    values["corrupt_files"] = file_policy
    values["corrupt_folders"] = folder_policy


def validate_compliant_rename_exclusivity(values: dict) -> None:
    """Reject simultaneous compliant parsing and compliant renaming.

    Compliant mode treats the existing folder name as authoritative input, while
    Rename Compliantly is a non-compliant workflow that constructs a new folder
    name from resolved metadata. They cannot be enabled for the same operation.
    """
    if bool(values.get("compliant", False)) and bool(values.get("rename_compliantly", False)):
        raise ValueError(COMPLIANT_RENAME_CONFLICT_ERROR)



def validate_setlistfm_upgrade_environment(values: dict) -> None:
    """Validate the normal key and optional legacy upgrade key when explicit lookup/upgrade is active."""
    if not bool(values.get("setlistfm_upgrade", False)) or not bool(values.get("setlistfm_lookup", False)):
        return
    if not upgrade_api_key_available():
        raise ValueError(SETLISTFM_UPGRADE_KEY_ERROR)

def apply_lookup_dependency(values: dict, *, mode: str) -> bool:
    """Apply the setlist.fm -> eTreeDB dependency in one canonical place.

    ``mode='strict'`` is used for command-line/startup validation and raises
    when setlist.fm is enabled without eTreeDB. ``mode='auto'`` is used for GUI
    checkbox state and turns on eTreeDB when setlist.fm is selected.
    """
    if mode not in {"strict", "auto"}:
        raise ValueError("mode must be strict or auto")
    changed = False
    if bool(values.get("setlistfm_lookup", False)) and not bool(values.get("etree_lookup", False)):
        if mode == "strict":
            raise ValueError(LOOKUP_DEPENDENCY_ERROR)
        values["etree_lookup"] = True
        changed = True
    return changed


GUI_CHECKBOX_OPTIONS = tuple(
    sorted((option for option in OPTIONS if option.gui == "checkbox"), key=lambda o: (o.gui_row, o.gui_col))
)
