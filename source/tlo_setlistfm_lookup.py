#!/usr/bin/env python3
"""
tlo_setlistfm_lookup.py

setlist.fm venue/location lookup helper for TLO Inventory.

The lookup is intentionally small and dependency-free. It is based on the
standalone setlistFM.py utility supplied earlier, but returns structured
results for the inventory engine and enforces a cross-process minimum interval
between API requests.
"""

from __future__ import annotations

from tlo_diagnostics import debug_suppressed_exception

import hmac
import json
import os
import re
import stat
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

from tlo_network_io import MAX_ERROR_RESPONSE_BYTES, MAX_METADATA_RESPONSE_BYTES, ResponseTooLargeError, read_bounded_text
from tlo_locking import acquire_owned_lock, release_owned_lock

from tlo_version import VERSION as _TLO_CANONICAL_VERSION
__version__ = _TLO_CANONICAL_VERSION
API_BASE = "https://api.setlist.fm/rest/1.0"
ENV_API_KEY = "SETLISTFM_API_KEY"
ENV_UPGRADE_API_KEY = "SETLISTFMUPGRADE_API_KEY"
ENV_UPGRADE_API_KEY_ALIASES = ("SETLISTFM_UPGRADE_API_KEY",)
MIN_REQUEST_INTERVAL_SECONDS = 0.600
MAX_REQUESTS_PER_RUN = 1400
UPGRADE_REQUESTS_PER_SECOND = 14
UPGRADE_MAX_REQUESTS_PER_DAY = 48000
RATE_LIMIT_LOCK_TIMEOUT_SECONDS = 20.0
RATE_LIMIT_STALE_AFTER_SECONDS = 10.0
RATE_LIMIT_STATE_SUBDIR = os.path.join("logs", "setlistfm-state")
USER_AGENT = "tlo-setlistfm-venue-lookup/1.1"


class SetlistFMError(RuntimeError):
    pass


@dataclass(frozen=True)
class SetlistFMResult:
    artist: str
    event_date: str
    venue: str
    location: str
    city: str
    state: str
    state_code: str
    country: str
    country_code: str
    setlist_url: str
    venue_url: str
    setlists: Tuple[str, ...] = ()

    @property
    def setlists_in_order(self) -> List[str]:
        return [text for text in self.setlists if str(text or "").strip()]


_US_COUNTRY_NAMES = {
    "us",
    "u s",
    "u s a",
    "usa",
    "u.s.",
    "u.s.a.",
    "united states",
    "united states of america",
    "america",
}


def _compact_ws(value: str) -> str:
    return re.sub(r"\s+", " ", value or "").strip()


def _norm_country(value: str) -> str:
    text = (value or "").casefold().strip()
    text = text.replace(".", " ")
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return _compact_ws(text)


def is_us_country(country: str, country_code: str = "") -> bool:
    if (country_code or "").strip().upper() == "US":
        return True
    return _norm_country(country) in _US_COUNTRY_NAMES


def normalize_name(value: str) -> str:
    value = (value or "").casefold().strip()
    value = value.replace("&", " and ")
    value = re.sub(r"^the\s+", "", value)
    value = re.sub(r"[^a-z0-9]+", " ", value)
    return _compact_ws(value)


def convert_date_for_api(date_text: str) -> str:
    try:
        parsed = datetime.strptime((date_text or "").strip(), "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError(f"date must be yyyy-mm-dd, got: {date_text!r}") from exc
    return parsed.strftime("%d-%m-%Y")


def _persistent_windows_environment_value(name: str) -> str:
    """Read a persisted Windows environment value when the process snapshot is stale.

    Windows shells and desktop processes keep a copy of their environment. A
    variable added through System Properties or ``setx`` can therefore exist in
    the current User/System environment but be absent from a child launched by
    an older parent process. This helper checks those persistent locations
    without logging or exposing the value.
    """
    if os.name != "nt":
        return ""
    try:
        import winreg
    except ImportError:
        return ""

    locations = (
        (winreg.HKEY_CURRENT_USER, r"Environment"),
        (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
    )
    for hive, subkey in locations:
        try:
            with winreg.OpenKey(hive, subkey) as key:
                value, kind = winreg.QueryValueEx(key, name)
        except (FileNotFoundError, OSError):
            continue
        text = str(value or "").strip()
        if text and kind == getattr(winreg, "REG_EXPAND_SZ", object()):
            try:
                text = str(winreg.ExpandEnvironmentStrings(text)).strip()
            except (AttributeError, OSError):
                text = os.path.expandvars(text).strip()
        if text:
            return text
    return ""


def _first_process_value(names: Iterable[str]) -> tuple[str, str]:
    for candidate in names:
        value = os.environ.get(candidate, "").strip()
        if value:
            return value, f"process:{candidate}"
    return "", ""


def _first_persistent_value(names: Iterable[str]) -> tuple[str, str]:
    for candidate in names:
        value = _persistent_windows_environment_value(candidate)
        if value:
            return value, f"persistent:{candidate}"
    return "", ""


def _resolve_api_key_pair() -> tuple[str, str, str, str]:
    """Resolve normal/upgrade keys with process-first tier semantics.

    Explicit process values remain authoritative. A persisted Windows value may
    fill only a variable that is absent from the process environment. Source
    names are returned for non-secret diagnostics/tests, never the key values.
    """
    normal, normal_source = _first_process_value((ENV_API_KEY,))
    upgrade_names = (ENV_UPGRADE_API_KEY, *tuple(ENV_UPGRADE_API_KEY_ALIASES))
    upgrade, upgrade_source = _first_process_value(upgrade_names)
    if not normal:
        normal, normal_source = _first_persistent_value((ENV_API_KEY,))
    if not upgrade:
        upgrade, upgrade_source = _first_persistent_value(upgrade_names)
    return normal, upgrade, normal_source, upgrade_source


def api_key_available() -> bool:
    """Return whether a usable setlist.fm API key is available."""
    normal, _upgrade, _normal_source, _upgrade_source = _resolve_api_key_pair()
    return bool(normal) and not _key_has_invalid_characters(normal)


def _key_has_invalid_characters(value: str) -> bool:
    """Return True unless a key is printable ASCII with no whitespace."""
    text = str(value or "")
    return any(ord(ch) < 33 or ord(ch) > 126 or ch.isspace() for ch in text)


def upgrade_api_key_status() -> str:
    """Return a non-secret status describing the setlist.fm upgrade gate."""
    normal, upgrade, _normal_source, _upgrade_source = _resolve_api_key_pair()
    if not normal:
        return "missing-normal"
    if _key_has_invalid_characters(normal) or _key_has_invalid_characters(upgrade):
        return "invalid-characters"
    if upgrade and not hmac.compare_digest(normal.encode("utf-8"), upgrade.encode("utf-8")):
        return "mismatch"
    return "available"


def upgrade_api_key_available() -> bool:
    """Return True with a valid normal key; any configured legacy upgrade key must match."""
    return upgrade_api_key_status() == "available"


def get_api_key() -> str:
    api_key, _upgrade, _normal_source, _upgrade_source = _resolve_api_key_pair()
    if not api_key:
        raise SetlistFMError(f"Missing API key. Set {ENV_API_KEY} before enabling setlist.fm lookup.")
    return api_key


def _resolved_tlo_home(tlo_home: str = "") -> str:
    raw = str(tlo_home or os.environ.get("TLOHome", "") or "").strip()
    if not raw:
        raise SetlistFMError("TLOHome is required for setlist.fm rate-limit state.")
    resolved = os.path.abspath(raw)
    if not os.path.isdir(resolved):
        raise SetlistFMError(f"TLOHome does not exist for setlist.fm rate-limit state: {resolved}")
    return resolved


def _ensure_private_state_dir(tlo_home: str = "") -> str:
    home = _resolved_tlo_home(tlo_home)
    logs_dir = os.path.join(home, "logs")
    if os.path.lexists(logs_dir) and os.path.islink(logs_dir):
        raise SetlistFMError(f"Refusing symlinked TLO logs directory: {logs_dir}")
    os.makedirs(logs_dir, exist_ok=True)
    root = os.path.join(home, RATE_LIMIT_STATE_SUBDIR)
    if os.path.lexists(root) and os.path.islink(root):
        raise SetlistFMError(f"Refusing symlinked setlist.fm state directory: {root}")
    os.makedirs(root, mode=0o700, exist_ok=True)
    try:
        mode = os.lstat(root).st_mode
    except OSError as exc:
        raise SetlistFMError(f"Cannot inspect setlist.fm state directory: {root}: {exc}") from exc
    if not stat.S_ISDIR(mode):
        raise SetlistFMError(f"setlist.fm state path is not a directory: {root}")
    try:
        os.chmod(root, 0o700)
    except OSError:
        # Windows does not implement POSIX directory modes; ownership still
        # follows the user-owned TLOHome directory.
        pass
    return root


def _rate_limit_state_file(tlo_home: str = "") -> str:
    return os.path.join(_ensure_private_state_dir(tlo_home), "state.json")


def _rate_limit_lock_dir(tlo_home: str = "") -> str:
    return os.path.join(_ensure_private_state_dir(tlo_home), "reservation.lock")


def _safe_run_id(run_id: str = "") -> str:
    text = str(run_id or "default").strip() or "default"
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", text)[:80] or "default"


def _read_rate_state(state_file: str) -> Dict[str, Any]:
    if not os.path.exists(state_file):
        return {"last_request": 0.0, "counts": {}, "daily": {}}
    if os.path.islink(state_file):
        raise SetlistFMError(f"Refusing symlinked setlist.fm state file: {state_file}")
    try:
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(state_file, flags)
        with os.fdopen(fd, "r", encoding="utf-8") as fh:
            raw = fh.read().strip()
    except FileNotFoundError:
        return {"last_request": 0.0, "counts": {}, "daily": {}}
    except OSError as exc:
        raise SetlistFMError(f"Cannot read setlist.fm rate-limit state: {state_file}: {exc}") from exc

    if not raw:
        return {"last_request": 0.0, "counts": {}, "daily": {}}

    # Backward compatibility with older rate-limit files, which contained only a
    # timestamp as plain text.
    try:
        return {"last_request": float(raw), "counts": {}, "daily": {}}
    except Exception as exc:  # noqa: BLE001 - best-effort boundary
        debug_suppressed_exception(__name__, exc)

    try:
        data = json.loads(raw)
    except Exception:
        return {"last_request": 0.0, "counts": {}, "daily": {}}

    if not isinstance(data, dict):
        return {"last_request": 0.0, "counts": {}, "daily": {}}
    counts = data.get("counts")
    if not isinstance(counts, dict):
        counts = {}
    try:
        last_request = float(data.get("last_request", 0.0) or 0.0)
    except Exception:
        last_request = 0.0
    daily = data.get("daily")
    if not isinstance(daily, dict):
        daily = {}
    return {"last_request": last_request, "counts": counts, "daily": daily}


def _write_rate_state(state_file: str, state: Dict[str, Any]) -> None:
    if os.path.lexists(state_file) and os.path.islink(state_file):
        raise SetlistFMError(f"Refusing symlinked setlist.fm state file: {state_file}")
    state_dir = os.path.dirname(state_file)
    temp_name = ""
    try:
        fd, temp_name = tempfile.mkstemp(prefix="state-", suffix=".tmp", dir=state_dir, text=True)
        try:
            os.chmod(temp_name, 0o600)
        except OSError:
            pass
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(state, fh, sort_keys=True)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(temp_name, state_file)
        temp_name = ""
    except OSError as exc:
        raise SetlistFMError(f"Cannot write setlist.fm rate-limit state: {state_file}: {exc}") from exc
    finally:
        if temp_name:
            try:
                os.remove(temp_name)
            except OSError:
                pass


def _acquire_rate_limit_lock(lock_path: str, *, stale_after: float, timeout_seconds: float) -> None:
    """Acquire the shared OS-held setlist.fm reservation lock.

    ``stale_after`` is retained in the call signature for compatibility with
    older tests/callers, but stale-file removal is intentionally no longer
    used. A crashed process releases the OS advisory lock automatically.
    """
    del stale_after
    if os.path.lexists(lock_path) and os.path.islink(lock_path):
        raise SetlistFMError(f"Refusing symlinked setlist.fm lock path: {lock_path}")
    deadline = time.monotonic() + max(0.0, float(timeout_seconds))
    payload = {
        "pid": os.getpid(),
        "hostname": os.environ.get("COMPUTERNAME") or os.environ.get("HOSTNAME") or "unknown",
        "purpose": "setlist.fm rate-limit reservation",
        "acquired_utc": datetime.now(timezone.utc).isoformat(),
    }
    while True:
        try:
            if acquire_owned_lock(lock_path, payload):
                return
        except OSError as exc:
            raise SetlistFMError(f"Cannot acquire setlist.fm rate-limit lock: {lock_path}: {exc}") from exc
        if time.monotonic() >= deadline:
            raise SetlistFMError(
                f"Timed out after {float(timeout_seconds):.1f} seconds waiting for the setlist.fm rate-limit lock."
            )
        time.sleep(0.05)


def _bounded_rate_limit_wait(last_request: float, now: float, min_interval_seconds: float) -> tuple[float, bool]:
    """Return a bounded wait and whether persisted state was implausibly future-dated."""
    interval = max(0.0, float(min_interval_seconds or 0.0))
    try:
        last_value = float(last_request or 0.0)
    except (TypeError, ValueError):
        last_value = 0.0
    if last_value > float(now) + interval:
        return 0.0, True
    wait_time = interval - (float(now) - last_value)
    return min(interval, max(0.0, wait_time)), False


def wait_for_rate_limit(
    min_interval_seconds: float = MIN_REQUEST_INTERVAL_SECONDS,
    *,
    max_calls: int = MAX_REQUESTS_PER_RUN,
    max_calls_per_day: int = 0,
    run_id: str = "",
    tlo_home: str = "",
    lock_timeout_seconds: float = RATE_LIMIT_LOCK_TIMEOUT_SECONDS,
) -> int:
    """Reserve one setlist.fm API request slot.

    The reservation enforces both requirements across local worker processes:
    one request every ``min_interval_seconds`` and no more than ``max_calls``
    requests for the current inventory run. The shared OS advisory-lock helper
    is used so crashed processes cannot leave a stale-file remove/recreate race.
    When a wait is required, the lock is released before sleeping so other
    workers do not spin behind a sleeper.
    """
    state_file = _rate_limit_state_file(tlo_home)
    lock_dir = _rate_limit_lock_dir(tlo_home)
    stale_after = RATE_LIMIT_STALE_AFTER_SECONDS
    safe_run_id = _safe_run_id(run_id)
    max_calls = int(max_calls or 0)
    max_calls_per_day = int(max_calls_per_day or 0)

    while True:
        _acquire_rate_limit_lock(
            lock_dir,
            stale_after=stale_after,
            timeout_seconds=lock_timeout_seconds,
        )
        held_lock = True
        try:
            state = _read_rate_state(state_file)
            counts = state.setdefault("counts", {})
            try:
                current_count = int(counts.get(safe_run_id, 0) or 0)
            except Exception:
                current_count = 0

            if max_calls > 0 and current_count >= max_calls:
                raise SetlistFMError(
                    f"setlist.fm call limit reached for this inventory run: {current_count}/{max_calls}"
                )

            day_key = datetime.now(timezone.utc).strftime("%Y-%m-%d")
            daily = state.setdefault("daily", {})
            try:
                daily_count = int(daily.get(day_key, 0) or 0)
            except Exception:
                daily_count = 0
            if max_calls_per_day > 0 and daily_count >= max_calls_per_day:
                raise SetlistFMError(
                    f"setlist.fm daily call limit reached: {daily_count}/{max_calls_per_day}"
                )

            try:
                last_request = float(state.get("last_request", 0.0) or 0.0)
            except (TypeError, ValueError):
                last_request = 0.0
            now = time.time()
            wait_time, future_corrupt = _bounded_rate_limit_wait(
                last_request, now, min_interval_seconds
            )
            if future_corrupt:
                # A persisted timestamp beyond one interval in the future cannot
                # legitimately represent the previous reservation. Treat it as
                # corrupt state instead of allowing an unbounded sleep.
                state["last_request"] = 0.0
                wait_time = 0.0
            if wait_time > 0:
                # Release it, wait, and retry so other workers do not busy-spin
                # behind a lock holder that is only sleeping.
                try:
                    release_owned_lock(lock_dir)
                    held_lock = False
                except Exception as exc:  # noqa: BLE001 - best-effort boundary
                    debug_suppressed_exception(__name__, exc)
                time.sleep(wait_time)
                continue

            call_number = current_count + 1
            counts[safe_run_id] = call_number
            if max_calls_per_day > 0:
                daily[day_key] = daily_count + 1
                # Retain only the current UTC day; prior-day quota state is no longer relevant.
                state["daily"] = {day_key: daily[day_key]}
            state["last_request"] = time.time()

            # Keep the file from growing forever if several test/manual runs use
            # unique run ids. The active run id and most recent known ids are kept.
            if len(counts) > 32:
                keep = list(counts.keys())[-31:]
                if safe_run_id not in keep:
                    keep.append(safe_run_id)
                state["counts"] = {key: counts[key] for key in keep if key in counts}

            _write_rate_state(state_file, state)
            return call_number
        finally:
            if held_lock:
                try:
                    release_owned_lock(lock_dir)
                except Exception as exc:  # noqa: BLE001 - best-effort boundary
                    debug_suppressed_exception(__name__, exc)

def api_get(
    path: str,
    params: Dict[str, str],
    api_key: str,
    timeout_seconds: int = 30,
    *,
    min_interval_seconds: float = MIN_REQUEST_INTERVAL_SECONDS,
    max_calls: int = MAX_REQUESTS_PER_RUN,
    max_calls_per_day: int = 0,
    run_id: str = "",
    tlo_home: str = "",
    lock_timeout_seconds: float = RATE_LIMIT_LOCK_TIMEOUT_SECONDS,
) -> Dict[str, Any]:
    if not api_key or _key_has_invalid_characters(api_key):
        raise SetlistFMError("setlist.fm key contains invalid characters.")
    wait_for_rate_limit(
        min_interval_seconds,
        max_calls=max_calls,
        max_calls_per_day=max_calls_per_day,
        run_id=run_id,
        tlo_home=tlo_home,
        lock_timeout_seconds=lock_timeout_seconds,
    )
    query = urllib.parse.urlencode(params)
    url = f"{API_BASE}{path}?{query}"

    try:
        request = urllib.request.Request(
            url,
            headers={
                "Accept": "application/json",
                "Accept-Language": "en",
                "User-Agent": USER_AGENT,
            },
            method="GET",
        )
        # urllib copies ordinary headers to redirect targets. Keep the API key
        # attached only to the original api.setlist.fm request.
        request.add_unredirected_header("x-api-key", api_key)
        with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
            body = read_bounded_text(response, MAX_METADATA_RESPONSE_BYTES, label="setlist.fm response")
    except urllib.error.HTTPError as exc:
        # The exact-date search endpoint reports an empty search as HTTP 404.
        # Authentication, rate-limit, server and other endpoint errors remain
        # failures, not evidence that a candidate performance does not exist.
        if path == "/search/setlists" and str(params.get("p", "1")) == "1" and exc.code == 404:
            return {"setlist": [], "total": 0}
        try:
            detail = read_bounded_text(exc, MAX_ERROR_RESPONSE_BYTES, label="setlist.fm HTTP error response")
        except (ResponseTooLargeError, UnicodeError, OSError, ValueError):
            detail = ""
        suffix = f": {detail[:500]}" if detail else ""
        raise SetlistFMError(f"setlist.fm API request failed: HTTP {exc.code} {exc.reason}{suffix}") from exc
    except ResponseTooLargeError as exc:
        raise SetlistFMError(str(exc)) from exc
    except urllib.error.URLError as exc:
        raise SetlistFMError(f"setlist.fm API request failed: {exc.reason}") from exc
    except (UnicodeError, ValueError) as exc:
        raise SetlistFMError("setlist.fm request could not be constructed from the configured key or parameters.") from exc

    try:
        return json.loads(body)
    except json.JSONDecodeError as exc:
        raise SetlistFMError(f"setlist.fm returned non-JSON response: {body[:500]}") from exc


def ensure_list(value: Any) -> List[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def compact_join(parts: Iterable[str], separator: str = ", ") -> str:
    return separator.join(part for part in (_compact_ws(p) for p in parts) if part)


def _setlistfm_song_name(song: Dict[str, Any]) -> str:
    name = str((song or {}).get("name") or "").strip()
    if not name:
        return ""
    # setlist.fm can include empty placeholders or section labels.  Keep real
    # song names only; comments/info are intentionally not folded into titles.
    if re.fullmatch(r"(?i)encore\s*\d*", name):
        return ""
    return _compact_ws(name)


def extract_normalized_setlists(setlist: Dict[str, Any]) -> Tuple[str, ...]:
    """Return numbered setlist text already present in one setlist.fm payload.

    This function does not make another API request.  It only uses the ``sets``
    object returned by the existing ``/search/setlists`` venue/location lookup.
    Each setlist.fm performance is kept as its own candidate, while song rows
    inside all sets/encores for that performance are combined in order.
    """
    sets = (setlist or {}).get("sets") or {}
    if not isinstance(sets, dict):
        return ()
    set_blocks = ensure_list(sets.get("set"))
    next_number = 1
    lines: List[str] = []
    for set_block in set_blocks:
        if not isinstance(set_block, dict):
            continue
        for song in ensure_list(set_block.get("song")):
            if not isinstance(song, dict):
                continue
            title = _setlistfm_song_name(song)
            if not title:
                continue
            lines.append(f"{next_number:02d} {title}")
            next_number += 1
    if not lines:
        return ()
    return ("\n".join(lines),)


def parse_result(setlist: Dict[str, Any]) -> SetlistFMResult:
    artist = setlist.get("artist") or {}
    venue = setlist.get("venue") or {}
    city = venue.get("city") or {}
    country = city.get("country") or {}

    city_name = str(city.get("name") or "").strip()
    state = str(city.get("state") or "").strip()
    state_code = str(city.get("stateCode") or "").strip()
    country_name = str(country.get("name") or "").strip()
    country_code = str(country.get("code") or "").strip()

    if is_us_country(country_name, country_code):
        location = compact_join([city_name, state_code or state], " ")
    else:
        location = compact_join([city_name, country_name], " ")

    return SetlistFMResult(
        artist=str(artist.get("name") or "").strip(),
        event_date=str(setlist.get("eventDate") or "").strip(),
        venue=str(venue.get("name") or "").strip(),
        location=location,
        city=city_name,
        state=state,
        state_code=state_code,
        country=country_name,
        country_code=country_code,
        setlist_url=str(setlist.get("url") or "").strip(),
        venue_url=str(venue.get("url") or "").strip(),
        setlists=extract_normalized_setlists(setlist),
    )


def search_setlists(
    artist: str,
    date_yyyy_mm_dd: str,
    api_key: Optional[str] = None,
    *,
    min_interval_seconds: float = MIN_REQUEST_INTERVAL_SECONDS,
    max_calls: int = MAX_REQUESTS_PER_RUN,
    max_calls_per_day: int = 0,
    run_id: str = "",
    tlo_home: str = "",
    lock_timeout_seconds: float = RATE_LIMIT_LOCK_TIMEOUT_SECONDS,
    thorough: bool = False,
    max_pages: int = 25,
) -> List[SetlistFMResult]:
    """Search exact-date setlists, optionally following additional result pages.

    Normal mode preserves the historical single-page request. Thorough mode is
    intentionally broader: it follows additional pages so competing same-date
    performances can participate in deconfliction. The same rate/call limiter
    applies, so normal setlist.fm access can still make thorough mode slow or
    stop it before every page is collected.
    """
    api_key = api_key or get_api_key()
    api_date = convert_date_for_api(date_yyyy_mm_dd)
    results: List[SetlistFMResult] = []
    page = 1
    total = None
    while True:
        payload = api_get(
            "/search/setlists",
            {
                "artistName": artist,
                "date": api_date,
                "p": str(page),
            },
            api_key,
            min_interval_seconds=min_interval_seconds,
            max_calls=max_calls,
            max_calls_per_day=max_calls_per_day,
            run_id=run_id,
            tlo_home=tlo_home,
            lock_timeout_seconds=lock_timeout_seconds,
        )
        if not isinstance(payload, dict) or ("setlist" not in payload and "total" not in payload):
            raise SetlistFMError("setlist.fm response lacks search results.")
        raw_setlists = ensure_list(payload.get("setlist"))
        results.extend(parse_result(item) for item in raw_setlists if isinstance(item, dict))
        if not thorough:
            break
        try:
            total = int(payload.get("total", 0) or 0)
        except Exception:
            total = 0
        try:
            items_per_page = int(payload.get("itemsPerPage", 0) or 0)
        except Exception:
            items_per_page = 0
        if not raw_setlists:
            if total and len(results) < total:
                raise SetlistFMError("setlist.fm pagination incomplete; cannot establish absence.")
            break
        if total and len(results) >= total:
            break
        if items_per_page and len(raw_setlists) < items_per_page:
            if total and len(results) < total:
                raise SetlistFMError("setlist.fm pagination incomplete; cannot establish absence.")
            break
        page += 1
        if page > max(1, int(max_pages or 25)):
            raise SetlistFMError("setlist.fm pagination limit reached; cannot establish absence.")

    wanted = normalize_name(artist)
    exact_artist_results = [result for result in results if normalize_name(result.artist) == wanted]
    # setlist.fm artistName search is fuzzy.  A same-date result for a different
    # artist must never supply TLO venue/location metadata.  Alias-equivalent
    # names can be admitted later only when they are independently confirmed by
    # the Artist DB; the lookup layer itself returns exact normalized matches.
    return exact_artist_results



def lookup_artists_by_date_venue(
    date_yyyy_mm_dd: str, venue: str, city: str = "", api_key: Optional[str] = None, **rate_kwargs
) -> List[SetlistFMResult]:
    """Isolated, bounded search without an artist; never interpret a partial page as unique."""
    if not venue.strip():
        return []
    api_key = api_key or get_api_key()
    params = {"date": convert_date_for_api(date_yyyy_mm_dd), "venueName": venue}
    if city:
        params["cityName"] = city
    results: List[SetlistFMResult] = []
    expected_total = None
    seen_ids = set()
    for page in range(1, 3):
        payload = api_get("/search/setlists", {**params, "p": str(page)}, api_key,
                          timeout_seconds=15, **rate_kwargs)
        if not isinstance(payload, dict):
            raise SetlistFMError("Reverse lookup invalid response.")
        total = payload.get("total")
        raw = payload.get("setlist", [])
        if (not isinstance(total, int) or total < 0 or not isinstance(raw, list)
                or (expected_total is not None and total != expected_total)):
            raise SetlistFMError("Reverse lookup invalid result count.")
        expected_total = total
        if raw and payload.get("page") != page:
            raise SetlistFMError("Reverse lookup invalid page.")
        for item in raw:
            if not isinstance(item, dict) or not item.get("id") or item["id"] in seen_ids:
                raise SetlistFMError("Reverse lookup duplicate or invalid performance.")
            seen_ids.add(item["id"])
            result = parse_result(item)
            if not result.artist or result.event_date != params["date"]:
                raise SetlistFMError("Reverse lookup invalid artist or date.")
            results.append(result)
        if len(results) == total:
            return results
        if not raw or len(results) > total:
            break
    raise SetlistFMError("Reverse lookup incomplete or exceeds two pages.")


def lookup_venue_and_location(
    artist: str,
    date_yyyy_mm_dd: str,
    debug: bool = False,
    *,
    min_interval_seconds: float = MIN_REQUEST_INTERVAL_SECONDS,
    max_calls: int = MAX_REQUESTS_PER_RUN,
    max_calls_per_day: int = 0,
    run_id: str = "",
    tlo_home: str = "",
    lock_timeout_seconds: float = RATE_LIMIT_LOCK_TIMEOUT_SECONDS,
    thorough: bool = False,
) -> List[SetlistFMResult]:
    if not artist or not date_yyyy_mm_dd:
        return []
    return search_setlists(
        artist,
        date_yyyy_mm_dd,
        min_interval_seconds=min_interval_seconds,
        max_calls=max_calls,
        max_calls_per_day=max_calls_per_day,
        run_id=run_id,
        tlo_home=tlo_home,
        lock_timeout_seconds=lock_timeout_seconds,
        thorough=thorough,
    )


def collect_setlists_by_performance(results: List[SetlistFMResult]) -> List[Tuple[SetlistFMResult, List[str]]]:
    """Return cached setlist.fm setlist candidates from already-fetched results.

    The caller is responsible for obtaining ``results`` via the normal
    venue/location lookup.  This helper intentionally performs no API access.
    """
    candidates: List[Tuple[SetlistFMResult, List[str]]] = []
    for result in results or []:
        setlists = result.setlists_in_order
        if setlists:
            candidates.append((result, setlists))
    return candidates
