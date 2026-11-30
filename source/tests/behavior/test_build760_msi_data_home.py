"""Verify absolute data-home targets independent of Windows Installer ROOTDRIVE."""
from pathlib import Path
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET

import pytest

from msi.generate_wix import generate, MANAGED_DATABASES, NS
from tlo_version import BUNDLE_BUILD

pytestmark = pytest.mark.behavior
ROOT = Path(__file__).resolve().parents[2]
WORKER = ROOT / 'msi/TLO-MSI-Update-Worker.ps1'
W = {'w': NS}


def test_fresh_default_and_explicit_upgrade_destination_are_bound(tmp_path):
    stage = tmp_path / 'payload'
    (stage / 'TLO_DBs').mkdir(parents=True)
    (stage / 'tlo-main.exe').write_bytes(b'fixture')
    for name in MANAGED_DATABASES:
        (stage / 'TLO_DBs' / name).write_bytes(b'fixture')
    wxs = tmp_path / 'source.wxs'
    generate(stage, wxs, f'2.0.{BUNDLE_BUILD}')
    root = ET.parse(wxs).getroot()
    assert root.find(".//w:Property[@Id='ROOTDRIVE']", W).get('Value') == 'C:\\'
    for prop in ('TLODATAFOLDER', 'TLOEXPECTEDHOME', 'TLOEXISTINGHOME', 'TLOLEGACYHOME'):
        assert root.find(f".//w:Property[@Id='{prop}']", W).get('Secure') == 'yes'
    default = root.find(".//w:SetDirectory[@Action='SetTLODataDefault']", W)
    assert default.get('Value') == r'C:\.tlo'
    assert default.get('Sequence') == 'both'
    for action in ('Existing', 'Legacy', 'Default'):
        assert 'NOT TLODATAFOLDER' in root.find(f".//w:SetDirectory[@Action='SetTLOData{action}']", W).get('Condition')
    check = root.find(".//w:InstallExecuteSequence/w:Custom[@Action='RejectTLOHomeDrift']", W)
    assert check.get('After') == 'CostFinalize'
    assert 'TLODATAFOLDER ~<> TLOEXPECTEDHOME' in check.get('Condition')
    assert 'TLODATAFOLDER ~<> TloExpectedHomeWithSlash' in check.get('Condition')
    assert root.find(".//w:Property[@Id='DISABLEROLLBACK']", W) is None
    assert root.find(".//w:RemoveFolder[@Directory='TLODATAFOLDER']", W) is None


def test_worker_preserves_recorded_home_and_checks_it_before_and_after_install():
    source = WORKER.read_text(encoding='utf-8')
    stages = [
        '$dataHome = Get-TloConfiguredDataHome $root',
        'Waiting for TLO to close',
        'TLOHome changed while waiting for TLO to close',
        "$dataArg = 'TLODATAFOLDER=\"'",
        "$expectedDataArg = 'TLOEXPECTEDHOME=\"'",
        "$msiArgs = @('/i', $quoted, $dataArg, $expectedDataArg",
        '$result = Start-Process',
        '$installationSucceeded = $true',
        'MSI did not preserve the intended TLOHome',
        'MSI did not install the managed database',
        '$restarted = Start-Process',
    ]
    assert [source.index(stage, source.index('Start-TloUpdateProgress\n$progressState.Status')) for stage in stages] == sorted(source.index(stage, source.index('Start-TloUpdateProgress\n$progressState.Status')) for stage in stages)
    assert "GetEnvironmentVariable('TLOHome', 'User')" in source
    assert 'environment variable disagree' in source
    assert 'Configured TLOHome is unavailable' in source
    assert 'DISABLEROLLBACK' not in source


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows native path normalization')
def test_native_worker_full_data_home_path_preserves_drive(tmp_path):
    exe = shutil.which('powershell.exe') or shutil.which('pwsh')
    assert exe, 'Windows acceptance requires PowerShell'
    probe = tmp_path / 'path-probe.ps1'
    probe.write_text(r"""
$ErrorActionPreference = 'Stop'
$tokens = $null; $errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile('__WORKER__',[ref]$tokens,[ref]$errors)
if ($errors.Count) { throw ($errors | Out-String) }
$def = $ast.Find({param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq 'ConvertTo-TloAbsoluteDataHome'},$true)
. ([scriptblock]::Create($def.Extent.Text))
foreach ($path in @('C:\.tlo','F:\Music storage\.tlo','D:\Another home','\\server\share\tlo')) {
    if ((ConvertTo-TloAbsoluteDataHome ($path + '\')) -cne $path) { throw "Path or drive changed: $path" }
}
foreach ($bad in @('', 'C:.tlo','\relative','relative','C:\','\\server\share\','\\?\C:\.tlo','C:\bad"quote')) {
    $failed = $false
    try { $null = ConvertTo-TloAbsoluteDataHome $bad } catch { $failed = $true }
    if (-not $failed) { throw "Unsafe path accepted: $bad" }
}
Write-Output 'DATA HOME PROBE PASSED'
""".replace('__WORKER__', str(WORKER).replace("'", "''")), encoding='utf-8-sig')
    result = subprocess.run([exe, '-NoProfile', '-NonInteractive', '-File', str(probe)],
                            capture_output=True, text=True, timeout=35)
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'DATA HOME PROBE PASSED' in result.stdout


def test_native_release_gate_exercises_default_and_conflicting_paths():
    script = (ROOT / 'msi/Build-TLO-MSI.ps1').read_text(encoding='utf-8')
    assert "$env:RUNNER_ENVIRONMENT -eq 'github-hosted'" in script
    assert "$defaultDataHome = 'C:\\.tlo'" in script
    assert "@('/i', $msiArg, '/qn', '/norestart', '/L*V'" in script
    assert 'Native MSI fresh default C:\\.tlo gate passed.' in script
    assert 'Native MSI did not fail closed on conflicting destination paths.' in script
    assert 'Rejected MSI modified a managed file' in script
    assert 'Native default uninstall retained owned database' in script
