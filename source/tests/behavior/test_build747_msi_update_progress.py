"""Regression coverage for the independent updater status window."""
from pathlib import Path
import subprocess
import sys

import pytest

import tlo_msi_install_mode as mode

pytestmark = pytest.mark.behavior
ROOT = Path(__file__).resolve().parents[2]
WORKER = ROOT / 'msi' / 'TLO-MSI-Update-Worker.ps1'


def test_installed_msi_handoff_hides_blank_console_and_keeps_exact_arguments(tmp_path, monkeypatch):
    installed = tmp_path / 'Installed TLO'
    installed.mkdir()
    worker = installed / WORKER.name
    worker.write_text('# fixture', encoding="utf-8")
    msi = tmp_path / 'verified update.msi'
    msi.write_bytes(b'fixture')
    calls = []
    monkeypatch.setattr(mode, 'msi_install_root', lambda _: installed)
    monkeypatch.setattr(mode, '_trusted_system32_executable', lambda _: 'trusted powershell.exe')
    monkeypatch.setattr(subprocess, 'CREATE_NO_WINDOW', 0x08000000, raising=False)
    monkeypatch.setattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0x200, raising=False)
    monkeypatch.setattr(subprocess, 'Popen', lambda args, **kwargs: calls.append((args, kwargs)))
    exe = installed / 'tlo-search.exe'
    assert mode.launch_verified_msi_upgrade(msi, 'a' * 64, executable=exe)
    args, kwargs = calls[0]
    assert kwargs['creationflags'] == 0x08000200
    assert kwargs['close_fds']
    assert args[0] == 'trusted powershell.exe'
    assert args[args.index('-MsiPath') + 1] == str(msi.resolve())
    assert args[args.index('-ExpectedSha256') + 1] == 'a' * 64
    assert args[args.index('-RestartExe') + 1] == str(exe.resolve())


def test_progress_updates_surround_existing_verification_wait_install_and_restart():
    source = WORKER.read_text(encoding="utf-8")
    stages = [
        'Start-TloUpdateProgress\n$progressState.Status',
        'Checking the downloaded installer and its signature',
        '$signature = Get-AuthenticodeSignature',
        'Waiting for TLO to close',
        'while (Get-Process -Id $WaitForPid',
        'Waiting for all other installed TLO processes',
        'Get-CimInstance -ClassName Win32_Process',
        'Performing the final installer integrity check',
        '$msiHandle = [IO.File]::Open',
        'Installing the update',
        '$result = Start-Process',
        '$msiHandle.Dispose()',
        '$result.ExitCode -notin @(0,3010)',
        'Update installed. Starting TLO',
        '$restarted = Start-Process',
        '$restarted.WaitForInputIdle(15000)',
    ]
    assert [source.index(stage) for stage in stages] == sorted(source.index(stage) for stage in stages)
    assert 'Test-TloSignerContinuity $installedSignature.SignerCertificate $signature.SignerCertificate' in source
    assert "'/qn', '/norestart', '/L*v'" in source
    assert 'finally { $msiHandle.Dispose() }' in source


def test_progress_is_independent_indeterminate_and_reports_failure_or_restart_required():
    source = WORKER.read_text(encoding="utf-8")
    for token in ('[hashtable]::Synchronized', 'CreateRunspace()', "ApartmentState = 'STA'",
                  'BeginInvoke()', 'Ready = $true', '$readyDeadline', 'ShowDialog()',
                  "$bar.Style = 'Marquee'", '$timer.Add_Tick', "'Elapsed: '",
                  '$eventArgs.Cancel = $true', '$progressState.Closing = $true',
                  'Stop-TloUpdateProgress', 'MessageBoxIcon]::Error',
                  'Restart Windows before using', 'Start TLO from the Start menu'):
        assert token in source
    for gui in ('tlo-main.py', 'tlo-search.py'):
        assert 'an update progress window normally remains visible' in (ROOT / gui).read_text(encoding="utf-8")


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows PowerShell syntax acceptance')
def test_worker_parses_in_native_windows_powershell():
    # Never execute an installer or modify the registry in this parser test.
    quoted = str(WORKER).replace("'", "''")
    command = ("$tokens=$null; $errors=$null; "
               f"[void][System.Management.Automation.Language.Parser]::ParseFile('{quoted}',"
               "[ref]$tokens,[ref]$errors); "
               "if ($errors.Count) { $errors | Out-String | Write-Error; exit 1 }; exit 0")
    result = subprocess.run([mode._trusted_system32_executable('powershell.exe'),
                             '-NoProfile', '-NonInteractive', '-Command', command],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr


def _progress_bootstrap(source):
    """Extract UI state and only its helper functions, never worker parameters.

    The full worker also has signer/data-home diagnostics and install logic.
    Those depend on the worker's param block and must not execute in a UI probe.
    """
    state = source[source.index('$progressState = '):source.index('$installationSucceeded = ')]
    helpers = source[source.index('function Start-TloUpdateProgress {'):
                     source.index('function Get-TloArtifactProfileId(')]
    return state + helpers


def test_progress_bootstrap_is_independent_of_non_ui_worker_state():
    bootstrap = _progress_bootstrap(WORKER.read_text(encoding="utf-8"))
    for required in ('$progressState = ', '$progressRunspace = $null',
                     '$progressPipeline = $null', '$progressInvocation = $null',
                     'function Start-TloUpdateProgress {', 'function Write-TloProgressWarning(',
                     'function Stop-TloUpdateProgress {'):
        assert required in bootstrap
    for forbidden in ('$ExpectedSignerThumbprint', '$signerDiagnostics',
                      '$installationSucceeded', 'Test-TloSignerContinuity',
                      'Get-TloArtifactProfileId(', 'Get-TloConfiguredDataHome',
                      'Get-ItemProperty', 'Get-AuthenticodeSignature',
                      'Start-Process', 'msiexec', 'trap {'):
        assert forbidden not in bootstrap


@pytest.mark.skipif(sys.platform != 'win32', reason='Windows Forms smoke acceptance')
def test_native_progress_window_opens_animates_and_closes_without_installing(tmp_path):
    # Extract only the UI bootstrap, never the registry/installer code.
    # Exercise the actual shipped WinForms runspace and its close handshake.
    source = WORKER.read_text(encoding="utf-8")
    bootstrap = _progress_bootstrap(source)
    script = tmp_path / 'progress-smoke.ps1'
    script.write_text(
        "$ErrorActionPreference = 'Stop'\nSet-StrictMode -Version Latest\n"
        "if (-not [Environment]::UserInteractive) { exit 77 }\n"
        + bootstrap
        + "\ntry {\n"
          "  Start-TloUpdateProgress\n"
          "  if (-not $progressState.Ready) { throw 'UI did not open' }\n"
          "  $progressState.Status = 'Testing installer progress (no installation)'\n"
          "  $deadline=(Get-Date).AddSeconds(5)\n"
          "  while ($progressState.DisplayedStatus -ne $progressState.Status -and (Get-Date) -lt $deadline) { Start-Sleep -Milliseconds 100 }\n"
          "  if ($progressState.DisplayedStatus -ne $progressState.Status) { throw 'UI did not display the changed status' }\n"
          "  if ($progressInvocation.IsCompleted) { throw 'UI closed prematurely' }\n"
          "  if ($progressState.Error) { throw $progressState.Error }\n"
          "} finally { Stop-TloUpdateProgress }\n"
          "if (-not $progressInvocation.IsCompleted) { throw 'UI did not close' }\n",
        encoding='utf-8')
    result = subprocess.run([mode._trusted_system32_executable('powershell.exe'),
                             '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
                             '-File', str(script)], capture_output=True, text=True, timeout=30,
                            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if result.returncode == 77:
        pytest.skip('Windows session is not interactive')
    assert result.returncode == 0, result.stdout + result.stderr
