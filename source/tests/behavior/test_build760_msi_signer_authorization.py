"""Exercise authenticated MSI leaf authorization across the entire update handoff."""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import shutil
import subprocess

import pytest

import tlo_github_updates as U
import tlo_msi_install_mode as Mode
import tlo_update_trust as Trust

pytestmark = pytest.mark.behavior
ROOT = Path(__file__).resolve().parents[2]
WORKER = ROOT / 'msi/TLO-MSI-Update-Worker.ps1'
PAYLOAD = bytes.fromhex('d0cf11e0a1b11ae1') + b'Build 760 MSI verification fixture'
THUMB = 'abcdef0123456789' * 2 + 'abcdef01'
TAG = 'v2.0-build9001'
NAME = 'TLO_V2.0Build9001_Windows_x64.msi'
METADATA = {
    'schema': 1, 'key_id': 'build760-fixture', 'algorithm': 'RSA-3072-PKCS1v15-SHA256',
    'release_tag': TAG, 'build': 9001,
    'assets': [{'name': NAME, 'sha256': hashlib.sha256(PAYLOAD).hexdigest(),
                'size': len(PAYLOAD), 'build': 9001, 'kind': 'msi',
                'platform_key': 'windows_msi', 'msi_signer_thumbprint': THUMB}],
}
# Fixed public-only RSA-3072 vector for this exact signed asset record.
N_B64 = '3IxrFFDrjdmpz9VY/R1v5MFElzuBDb+PQFMz2pZSmGGloX0/96mZ4fPzepUm3ye0eLi8IkOEhO3fzAZFmyseq+XURNGYuhPfRxCDJf57wNB0YNvU+KrVqCT3pCwhT10RupCN3DcOLemKrPE8DrW8N01oeYnmOOGdRmm0mBo01fsPZiUgSkTiEZGfJ8wftGUT3uq5/E6xKy8ud65C0i7sbMdv1NiRUkd9TtkXp4YZ/WRRxvgEnXI3NQ1g7TrV/ZuhWmcTUxFPXv7aQ6lvg0h7QlBjy9xj6WP3n3hQaOewdFokL5oY8rVBykCcuTmr8ya1TZwOLEH8Ao4GNLIZDOZImr0LeWpTQBH3ZzbL2aGnF3C/LOZlck5uIIxeZ1SbKVPAKRtuUKBrncRg5EczlodIhk3iaeIvJyFkcvPaxwY56CGpp31AQRNgTeo97wgTX1rkSxX+78QmMInDwXe7vA0vZ8TON4fRg0TTM8FR/aV7jmMrd95cKn09d59xT8nEwABv'
SIG_B64 = 'P9b/zIQHKMo71gDDM2e7/3sA1aviK+GgKDpYjmyFEN8UHICEANtzxfOE85Mpl84tA5TRN2a2zMk1jc1YpF6or7K5qOZz18IxmUyiBHO7XSC5FafK0yqQ5lmYgIPGqtV42wCHQUL5IVhiPm+NP1KEkJkISpFDK3sh2t2o+Fz/HGJ3/VZ1GvA9sWEd49q9f57NMp65Eb15v2zois2P4soqkgn8sywnr+WK/RqNOYHNkyz5CY4PDKsDOYpiQBGGDUvLwlfR7LZJtWCogrAY8mz0kE2K0eo6YITTcY3WpCmzElMFR/b6MC4NXLUcDP1wAy2Ab4/reV6DoWRR3IN/EChYJQmKk7TOtAmWDtrswW79L62S+2rKTMcp7XbdTkCm+1ySZrXKd3UX97d/i13fo6ND/vgJXunR7zm95QKNvW5XysEshXnaijd4R5JfMa0CLLlsRvefoev0+S48OqeE00vtD/WTvPtXgchFpxeKn0wfQ6z8Vpx5oql3t2A/rAmjFsrF'


def _configure(monkeypatch, tmp_path, metadata=None):
    asset = {
        'name': NAME, 'size': len(PAYLOAD),
        'browser_download_url': 'https://github.com/onaracstlo-lab/TradersLittleOrganizer/releases/download/tag/' + NAME,
        # Deliberately hostile unsigned GitHub field: never use this value.
        'msi_signer_thumbprint': 'f' * 40,
    }
    release = {
        'tag_name': TAG, 'name': 'TLO v2.0 Build 9001',
        'prerelease': False, 'draft': False,
        'assets': [asset, {'name': U.SIGNED_METADATA_ASSET_NAME}, {'name': U.SIGNED_METADATA_SIGNATURE_ASSET_NAME}],
    }
    monkeypatch.setattr(Trust, 'PINNED_UPDATE_SIGNING_KEY_ID', METADATA['key_id'])
    monkeypatch.setattr(Trust, 'PINNED_UPDATE_SIGNING_RSA_N_B64', N_B64)
    monkeypatch.setattr(Trust, 'PINNED_UPDATE_SIGNING_RSA_E_B64', 'AQAB')
    monkeypatch.setattr(U, '_fetch_latest_release', lambda *_: release)
    monkeypatch.setattr(U, '_choose_asset', lambda *a: (asset, 'msi', 'windows_msi'))
    monkeypatch.setattr(U, '_fetch_small_release_asset',
                        lambda a, **kw: (json.dumps(METADATA if metadata is None else metadata).encode('utf-8')
                                       if a['name'] == U.SIGNED_METADATA_ASSET_NAME else SIG_B64.encode('ascii')))
    monkeypatch.setattr(U, '_downloads_dir', lambda: tmp_path / 'downloads')
    monkeypatch.setattr(U, '_download_asset', lambda a, p: p.write_bytes(PAYLOAD))
    monkeypatch.setattr(U, '_update_download_settings', lambda *a, **kw: '')
    monkeypatch.setattr(U, '_write_last_check', lambda *a: '')
    return asset


@pytest.mark.parametrize('delayed,reuse', [(False, False), (True, False), (True, True), (False, True)])
def test_signed_pin_survives_check_download_reuse_and_worker_argv(monkeypatch, tmp_path, delayed, reuse):
    _configure(monkeypatch, tmp_path)
    assert Trust.verify_metadata_signature(METADATA, SIG_B64)
    downloads = tmp_path / 'downloads'
    if reuse:
        downloads.mkdir()
        (downloads / NAME).write_bytes(PAYLOAD)
    result = U.check_for_updates(None, download=not delayed)
    assert result.msi_signer_thumbprint == THUMB
    assert result.asset_digest == hashlib.sha256(PAYLOAD).hexdigest()
    if delayed:
        assert result.status == 'available'
        result = U.download_update(result, None)
    assert result.status == ('already_downloaded' if reuse else 'downloaded')
    assert result.msi_signer_thumbprint == THUMB
    install = tmp_path / 'target with spaces'
    install.mkdir()
    (install / WORKER.name).write_text('# fixture', encoding='utf-8')
    monkeypatch.setattr(U, 'is_msi_install', lambda: True)
    monkeypatch.setattr(Mode, 'msi_install_root', lambda *_: install)
    monkeypatch.setattr(Mode, '_trusted_system32_executable', lambda *_: 'powershell.exe')
    commands = []
    monkeypatch.setattr(subprocess, 'Popen', lambda args, **kw: commands.append(args))
    U.install_downloaded_msi(result)
    assert len(commands) == 1
    args = commands[0]
    assert args[args.index('-ExpectedSignerThumbprint') + 1] == THUMB
    assert args[args.index('-ExpectedSha256') + 1] == result.asset_digest
    assert args[args.index('-MsiPath') + 1] == result.path


@pytest.mark.parametrize('remove', [True, False])
def test_tamper_or_remove_signed_pin_breaks_real_signature(monkeypatch, tmp_path, remove):
    altered = copy.deepcopy(METADATA)
    if remove:
        del altered['assets'][0]['msi_signer_thumbprint']
    else:
        altered['assets'][0]['msi_signer_thumbprint'] = '1' * 40
    _configure(monkeypatch, tmp_path, altered)
    result = U.check_for_updates(None)
    assert result.status == 'error' and 'signature does not match' in result.message
    assert not (tmp_path / 'downloads').exists()


@pytest.mark.parametrize('pin', ['', None, 123, 'a' * 39, 'a' * 41, 'z' * 40, 'a' * 40 + '\n', {}])
def test_malformed_signed_pin_never_downgrades_to_legacy(monkeypatch, tmp_path, pin):
    asset = _configure(monkeypatch, tmp_path)
    metadata = copy.deepcopy(METADATA)
    metadata['assets'][0]['msi_signer_thumbprint'] = pin
    # Test the typed signed-record boundary, downstream of RSA verification.
    monkeypatch.setattr(U, '_load_verified_release_metadata', lambda _: metadata)
    result = U.check_for_updates(None)
    assert result.status == 'error' and 'thumbprint is malformed' in result.message
    assert not (tmp_path / 'downloads').exists()
    assert asset['msi_signer_thumbprint'] == 'f' * 40


def test_legacy_signed_record_cannot_inherit_unsigned_pin(monkeypatch, tmp_path):
    asset = _configure(monkeypatch, tmp_path)
    metadata = copy.deepcopy(METADATA)
    del metadata['assets'][0]['msi_signer_thumbprint']
    trusted = U._apply_signed_asset_metadata(asset, metadata, expected_build=9001,
                                            expected_kind='msi', expected_platform_key='windows_msi')
    assert 'msi_signer_thumbprint' not in trusted
    monkeypatch.setattr(U, '_load_verified_release_metadata', lambda _: metadata)
    result = U.check_for_updates(None, download=False)
    assert result.status == 'available' and result.msi_signer_thumbprint == ''
    downloaded = U.download_update(result, None)
    assert downloaded.status == 'downloaded' and downloaded.msi_signer_thumbprint == ''


def test_pin_on_non_msi_record_rejected():
    record = dict(METADATA['assets'][0], kind='update', platform_key='linux', name='test.zip')
    with pytest.raises(ValueError, match='asset type'):
        U._apply_signed_asset_metadata({'name': 'test.zip'}, {'assets': [record]},
            expected_build=9001, expected_kind='update', expected_platform_key='linux')


def test_uppercase_pin_normalized():
    record = dict(METADATA['assets'][0], msi_signer_thumbprint=THUMB.upper())
    trusted = U._apply_signed_asset_metadata({'name': NAME}, {'assets': [record]},
        expected_build=9001, expected_kind='msi', expected_platform_key='windows_msi')
    assert trusted['msi_signer_thumbprint'] == THUMB


def test_worker_gates_and_final_locked_reverification_are_ordered():
    text = WORKER.read_text(encoding='utf-8')
    stages = [
        '$actual -ine $ExpectedSha256',
        "$signature.Status -ne 'Valid'",
        "$installedSignature.Status -ne 'Valid'",
        '$signature.SignerCertificate.Subject -ine $installedSignature.SignerCertificate.Subject',
        'Test-TloSignerContinuity $installedSignature.SignerCertificate $signature.SignerCertificate $ExpectedSignerThumbprint',
        '$msiHandle = [IO.File]::Open',
        'MSI changed while waiting for application exit',
        '$finalSignature = Get-AuthenticodeSignature',
        "$finalSignature.Status -ne 'Valid'",
        '$finalSignature.SignerCertificate.Thumbprint -ine $ExpectedSignerThumbprint',
        '$result = Start-Process',
        '$msiHandle.Dispose()',
    ]
    assert [text.index(stage) for stage in stages] == sorted(text.index(stage) for stage in stages)
    for token in ('ContinuityDecision', 'ContinuityMode', 'InstalledHistoricalIssuerThumbprint',
                  'CandidateHistoricalIssuerThumbprint', 'Add-TloSignatureDiagnostics',
                  'Stage: $($progressState.Status)', 'TLO-MSI-Update-LastError-', 'ExpectedSignerThumbprint'):
        assert token in text


def test_native_worker_authorized_rotation_and_legacy_downgrade_blocked(tmp_path):
    exe = shutil.which('powershell.exe') or shutil.which('pwsh')
    if not exe:
        pytest.skip('PowerShell unavailable; native worker test required')
    probe = tmp_path / 'probe.ps1'
    probe.write_text(r"""
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$tokens = $null; $errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile('__WORKER__', [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw ($errors | Out-String) }
foreach ($name in @('Get-TloArtifactProfileId','Get-TloIssuerAnchor','Test-TloSignerContinuity')) {
    $def = $ast.Find({ param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq $name }, $true)
    if ($null -eq $def) { throw "Missing $name" }
    . ([scriptblock]::Create($def.Extent.Text))
}
$code = '1.3.6.1.5.5.7.3.3'
$public = '1.3.6.1.4.1.311.97.1.0'
$id = '1.3.6.1.4.1.311.97.990309390.766961637.194916062.941502583'
$other = '1.3.6.1.4.1.311.97.990309390.766961637.194916062.941502584'
$a = 'a' * 40; $b = 'b' * 40
function New-Cert($thumb, $subject, $anchor, [string[]]$oids) {
    $collection = [System.Security.Cryptography.OidCollection]::new()
    foreach ($oid in $oids) { [void]$collection.Add([System.Security.Cryptography.Oid]::new($oid)) }
    $ext = [System.Security.Cryptography.X509Certificates.X509EnhancedKeyUsageExtension]::new($collection, $false)
    [pscustomobject]@{Thumbprint=$thumb;Subject=$subject;Anchor=$anchor;Extensions=@($ext)}
}
$script:anchorCalls = 0
function Get-TloIssuerAnchor($Certificate) {
    $script:anchorCalls++
    return [string]$Certificate.Anchor
}
function Expect($label, $old, $new, $pin, [bool]$expected, [string]$decision) {
    $details = [ordered]@{}
    $actual = Test-TloSignerContinuity $old $new $pin $details
    if ($actual -ne $expected -or $details['ContinuityDecision'] -notlike $decision) {
        throw "$label returned $actual; $($details['ContinuityDecision'])"
    }
}
$first = New-Cert $a 'CN=TLO' 'CA1' @($code,$public,$id)
$renewed = New-Cert $b 'CN=TLO' 'CA2' @($code,$public,$id)
$unavailable = New-Cert $b 'CN=TLO' '' @($code,$public,$id)
$changed = New-Cert $b 'CN=TLO' 'CA1' @($code,$public,$other)
$missing = New-Cert $b 'CN=TLO' 'CA1' @($code,$public)
$ambiguous = New-Cert $b 'CN=TLO' 'CA1' @($code,$public,$id,$other)
$publisher = New-Cert $b 'CN=Other' 'CA1' @($code,$public,$id)
Expect 'CA rotated, authenticated pin' $first $renewed $b $true 'Authorized release leaf*'
Expect 'historical chain unavailable, authenticated pin' $first $unavailable $b $true 'Authorized release leaf*'
Expect 'wrong pin no fallback' $first $renewed $a $false 'Authenticated MSI signer thumbprint*'
Expect 'wrong pin same certificate' $first $first $b $false 'Authenticated MSI signer thumbprint*'
Expect 'malformed pin' $first $renewed 'bad' $false 'Authenticated MSI signer thumbprint*'
Expect 'profile changed' $first $changed $b $false 'Artifact Signing profile*'
Expect 'profile missing' $first $missing $b $false 'Artifact Signing profile*'
Expect 'profile ambiguous' $first $ambiguous $b $false 'Artifact Signing profile*'
Expect 'publisher changed' $first $publisher $b $false 'Publisher subject*'
Expect 'same certificate' $first $first $a $true 'Same signer certificate'
if ($script:anchorCalls -ne 0) { throw 'Authenticated pin must not rebuild historical chains' }
Expect 'legacy rejects CA rotation' $first $renewed '' $false 'Historical issuer certificate changed'
Expect 'legacy rejects unavailable chain' $first $unavailable '' $false 'Historical issuer chain unavailable'
Expect 'legacy exact-publisher-profile-CA' $first (New-Cert $b 'CN=TLO' 'CA1' @($code,$public,$id)) '' $true 'Same historical issuing CA*'
Write-Output 'AUTHORIZED SIGNER PROBE PASSED'
""".replace('__WORKER__', str(WORKER).replace("'", "''")), encoding='utf-8-sig')
    result = subprocess.run([exe, '-NoProfile', '-NonInteractive', '-File', str(probe)],
                            capture_output=True, text=True, timeout=45)
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'AUTHORIZED SIGNER PROBE PASSED' in result.stdout
