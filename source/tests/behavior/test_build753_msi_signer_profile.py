"""Run actual worker continuity logic; native Authenticode remains a release gate."""
from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]
WORKER = ROOT / "msi/TLO-MSI-Update-Worker.ps1"
pytestmark = pytest.mark.behavior


def test_artifact_profile_rotation_requires_exact_profile_subject_and_issuer(tmp_path):
    exe = shutil.which("powershell.exe") or shutil.which("pwsh")
    if not exe:
        pytest.skip("PowerShell unavailable")
    script = tmp_path / "signer-profile-probe.ps1"
    worker = str(WORKER).replace("'", "''")
    script.write_text(r"""
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
$tokens = $null; $errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile('__WORKER__', [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw 'Worker syntax failure' }
foreach ($name in @('Get-TloArtifactProfileId','Get-TloIssuerAnchor','Test-TloSignerContinuity')) {
    $def = $ast.Find({ param($node) $node -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq $name }, $true)
    if ($null -eq $def) { throw "Missing $name" }
    . ([scriptblock]::Create($def.Extent.Text))
}
# Genuine X509 EKU extension objects; injected CA identities isolate the
# continuity decision from the OS trust store. Authenticode is native-tested.
function New-Cert($thumb, $subject, $anchor, [string[]]$oids) {
    $collection = [System.Security.Cryptography.OidCollection]::new()
    foreach ($oid in $oids) { [void]$collection.Add([System.Security.Cryptography.Oid]::new($oid)) }
    $ext = [System.Security.Cryptography.X509Certificates.X509EnhancedKeyUsageExtension]::new($collection, $false)
    [pscustomobject]@{Thumbprint=$thumb;Subject=$subject;Anchor=$anchor;Extensions=@($ext)}
}
function Get-TloIssuerAnchor($Certificate) { return [string]$Certificate.Anchor }
function Expect($label, $old, $new, [bool]$expected) {
    $actual = Test-TloSignerContinuity $old $new
    if ($actual -ne $expected) { throw "$label returned $actual, expected $expected" }
}
$code = '1.3.6.1.5.5.7.3.3'
$public = '1.3.6.1.4.1.311.97.1.0'
$id = '1.3.6.1.4.1.311.97.11.22.33.44'
$other = '1.3.6.1.4.1.311.97.11.22.33.45'
$first = New-Cert 'AA' 'CN=TLO' 'CA1' @($code,$public,$id)
$renewed = New-Cert 'BB' 'CN=TLO' 'CA1' @($code,$public,$id)
if ((Get-TloArtifactProfileId $first) -cne $id) { throw 'Profile parsing failed' }
Expect 'same certificate' $first $first $true
Expect 'same profile after renewal' $first $renewed $true
Expect 'different subject' $first (New-Cert 'BB' 'CN=other' 'CA1' @($code,$public,$id)) $false
Expect 'different profile' $first (New-Cert 'BB' 'CN=TLO' 'CA1' @($code,$public,$other)) $false
Expect 'different CA' $first (New-Cert 'BB' 'CN=TLO' 'CA2' @($code,$public,$id)) $false
Expect 'unknown CA' $first (New-Cert 'BB' 'CN=TLO' '' @($code,$public,$id)) $false
Expect 'generic public marker only' $first (New-Cert 'BB' 'CN=TLO' 'CA1' @($code,$public)) $false
Expect 'missing public marker' $first (New-Cert 'BB' 'CN=TLO' 'CA1' @($code,$id)) $false
Expect 'ambiguous profile' $first (New-Cert 'BB' 'CN=TLO' 'CA1' @($code,$public,$id,$other)) $false
$legacy = New-Cert 'CC' 'CN=TLO' 'CA1' @($code)
Expect 'legacy exact' $legacy $legacy $true
Expect 'legacy changed' $legacy (New-Cert 'DD' 'CN=TLO' 'CA1' @($code)) $false
Write-Output 'SIGNER PROFILE PROBE PASSED'
""".replace("__WORKER__", worker), encoding="utf-8-sig")
    result = subprocess.run([exe, "-NoProfile", "-NonInteractive", "-File", str(script)],
                            capture_output=True, text=True, timeout=35)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "SIGNER PROFILE PROBE PASSED" in result.stdout


def test_worker_still_requires_valid_signatures_and_signed_asset_hash():
    text = WORKER.read_text(encoding="utf-8-sig")
    assert "$actual -ine $ExpectedSha256" in text
    assert "$signature.Status -ne 'Valid'" in text
    assert "$installedSignature.Status -ne 'Valid'" in text
    assert "Test-TloSignerContinuity $installedSignature.SignerCertificate $signature.SignerCertificate" in text
    assert "install the new verified MSI manually" in text
