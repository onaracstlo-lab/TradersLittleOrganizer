"""Build 600: source Windows icon preflight and PyInstaller runtime-data wiring."""
from pathlib import Path

import pytest

pytestmark = pytest.mark.behavior
ROOT = Path(__file__).resolve().parents[2]


def test_source_windows_icons_fail_closed_and_wired_to_onefile_executables():
    windows = (ROOT / 'createWindowsDist.ps1').read_text(encoding='utf-8')
    for app in ('main', 'search'):
        assert (ROOT / 'icons' / f'tlo-{app}-icon.png').is_file()
        assert (ROOT / 'icons' / f'tlo-{app}-icon.ico').is_file()
    assert "$MainIconPng = Join-Path $IconRoot 'tlo-main-icon.png'" in windows
    assert "$SearchIconPng = Join-Path $IconRoot 'tlo-search-icon.png'" in windows
    assert 'foreach ($RequiredIcon in @($MainIcon, $SearchIcon, $TagIcon, $AuxDbIcon, $MainIconPng, $SearchIconPng))' in windows
    assert "'--add-data', ($MainIconPng + ';icons')" in windows
    assert "'--add-data', ($MainIcon + ';icons')" in windows
    assert "'--add-data', ($SearchIconPng + ';icons')" in windows
    assert "'--add-data', ($SearchIcon + ';icons')" in windows
    assert '$SearchArgs = @(\'--windowed\', "--icon=$SearchIcon") + $SearchRuntimeIcons' in windows
    assert '$GuiArgs = @(\'--windowed\', \'--collect-all\', \'mutagen\', \'--add-binary\', $FfmpegAddBinary, \'--collect-all\', \'tkinterdnd2\', "--icon=$MainIcon") + $MainRuntimeIcons' in windows


def test_aux_db_windows_ico_and_local_build_wiring():
    import struct

    data = (ROOT / 'icons' / 'tlo-aux-dbs-icon.ico').read_bytes()
    assert struct.unpack_from('<HHH', data) == (0, 1, 7)
    sizes = set()
    for i in range(7):
        width, height, _, _, _, bits, size, offset = struct.unpack_from('<BBBBHHII', data, 6 + 16 * i)
        width, height = width or 256, height or 256
        assert width == height and bits == 32
        assert offset >= 6 + 7 * 16 and offset + size <= len(data)
        assert struct.unpack_from('<IiiHH', data, offset) == (40, width, 2 * height, 1, 32)
        alpha = data[offset + 43:offset + 40 + width * height * 4:4]
        assert min(alpha) == 0 and max(alpha) == 255
        sizes.add(width)
    assert sizes == {16, 24, 32, 48, 64, 128, 256}
    windows = (ROOT / 'createWindowsDist.ps1').read_text(encoding='utf-8')
    assert "$AuxDbIcon = Join-Path $IconRoot 'tlo-aux-dbs-icon.ico'" in windows
    assert "Assert-WindowsIcoIsDibBased -IconPath $AuxDbIcon" in windows
    assert '$ArtistArgs = @(\'--windowed\', "--icon=$AuxDbIcon")' in windows
    assert "Build-OneFile -PythonRunner $PythonRunner -ScriptPath (Find-SourceScript 'searchAuxDBs.py') -AdditionalArgs $ArtistArgs" in windows
    assert "Assert-WindowsExeMatchesSourceIcon -ExePath (Join-Path $TargetDir 'searchAuxDBs.exe') -IconPath $AuxDbIcon" in windows
