# Launched by updated TLO application AFTER verifying the trusted signed update
# manifest and downloading a Windows MSI via temp file + atomic rename.
# Designed to run outside the PyInstaller/TLO process to avoid locked files.
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string]$MsiPath,
    [Parameter(Mandatory)][ValidatePattern('^[a-fA-F0-9]{64}$')][string]$ExpectedSha256,
    [Parameter(Mandatory)][ValidateRange(1, 2147483647)][int]$WaitForPid,
    [Parameter(Mandatory)][string]$InstallRoot,
    [string]$RestartExe = '',
    [ValidateRange(10, 900)][int]$ShutdownTimeoutSeconds = 300,
    [string]$ExpectedSignerThumbprint = ''
)
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest
# Keep the UI independent of blocking signature, hash, process and MSI calls.
# A synchronized state table is the only communication between runspaces.
$progressState = [hashtable]::Synchronized(@{
    Status = 'Preparing the update...'
    Ready = $false
    DisplayedStatus = ''
    Closing = $false
    Error = ''
})
$progressRunspace = $null
$progressPipeline = $null
$progressInvocation = $null
$installationSucceeded = $false
# Public certificate data only; never log signing keys or authentication tokens.
$signerDiagnostics = [ordered]@{ ExpectedSignerThumbprint = $ExpectedSignerThumbprint }

function Start-TloUpdateProgress {
    try {
    $script:progressRunspace = [runspacefactory]::CreateRunspace()
    $progressRunspace.ApartmentState = 'STA'
    $progressRunspace.ThreadOptions = 'ReuseThread'
    $progressRunspace.Open()
    $progressRunspace.SessionStateProxy.SetVariable('progressState', $progressState)
    $script:progressPipeline = [powershell]::Create()
    $progressPipeline.Runspace = $progressRunspace
    [void]$progressPipeline.AddScript({
        $ErrorActionPreference = 'Stop'
        try {
            Add-Type -AssemblyName System.Windows.Forms
            Add-Type -AssemblyName System.Drawing
            [System.Windows.Forms.Application]::EnableVisualStyles()
            $form = New-Object System.Windows.Forms.Form
            $form.Text = ('Traders Little Organizer' + [char]0x2122 + ' Update')
            $form.ClientSize = [System.Drawing.Size]::new(480, 184)
            $form.AutoScaleMode = [System.Windows.Forms.AutoScaleMode]::Dpi
            $form.StartPosition = 'CenterScreen'
            $form.FormBorderStyle = 'FixedDialog'
            $form.ControlBox = $false
            $form.ShowInTaskbar = $true

            $heading = New-Object System.Windows.Forms.Label
            $heading.Text = ('Updating Traders Little Organizer' + [char]0x2122)
            $heading.Font = [System.Drawing.Font]::new('Segoe UI', 12, [System.Drawing.FontStyle]::Bold)
            $heading.SetBounds(20, 18, 440, 28)
            $status = New-Object System.Windows.Forms.Label
            $status.Text = $progressState.Status
            $status.SetBounds(20, 54, 440, 32)
            $bar = New-Object System.Windows.Forms.ProgressBar
            $bar.SetBounds(20, 91, 440, 19)
            $bar.Style = 'Marquee'
            $bar.MarqueeAnimationSpeed = 30
            $note = New-Object System.Windows.Forms.Label
            $note.Text = 'This may take several minutes. Please leave TLO closed.'
            $note.SetBounds(20, 120, 440, 25)
            $elapsed = New-Object System.Windows.Forms.Label
            $elapsed.SetBounds(20, 151, 440, 22)
            $form.Controls.AddRange(@($heading, $status, $bar, $note, $elapsed))
            $clock = [Diagnostics.Stopwatch]::StartNew()
            $timer = New-Object System.Windows.Forms.Timer
            $timer.Interval = 250
            $timer.Add_Tick({
                if ($progressState.Closing) {
                    $timer.Stop()
                    $form.Close()
                    return
                }
                $status.Text = $progressState.Status
                $progressState.DisplayedStatus = $status.Text
                $elapsed.Text = 'Elapsed: ' + $clock.Elapsed.ToString('hh\:mm\:ss')
            })
            $form.Add_FormClosing({
                param($sender, $eventArgs)
                # No cancel button: interruption during MSI replacement is unsafe.
                if (-not $progressState.Closing -and
                    $eventArgs.CloseReason -eq [System.Windows.Forms.CloseReason]::UserClosing) {
                    $eventArgs.Cancel = $true
                }
            })
            $form.Add_Shown({
                $form.Activate()
                $progressState.Ready = $true
                $timer.Start()
            })
            try { [void]$form.ShowDialog() }
            finally { $timer.Dispose(); $form.Dispose() }
        } catch {
            $progressState.Error = $_.Exception.Message
        }
    })
    $script:progressInvocation = $progressPipeline.BeginInvoke()
    $readyDeadline = (Get-Date).AddSeconds(15)
    while (-not $progressState.Ready) {
        if ($progressInvocation.IsCompleted -or (Get-Date) -gt $readyDeadline) {
            Write-TloProgressWarning "Progress window not ready. The verified update will continue. $($progressState.Error)"
            return
        }
        Start-Sleep -Milliseconds 50
    }
    } catch {
        Write-TloProgressWarning "Could not start the progress window; continuing with the verified update. $($_.Exception.Message)"
    }
}

function Write-TloProgressWarning([string]$Message) {
    # Logging is also best effort; a cosmetic failure must not abort installation.
    try {
        $path = Join-Path ([IO.Path]::GetTempPath()) 'TLO-MSI-Update-Progress.log'
        "$(Get-Date -Format o) $Message" | Out-File -LiteralPath $path -Encoding UTF8 -Append
    } catch { }
}

function Stop-TloUpdateProgress {
    $progressState.Closing = $true
    # Cleanup is best effort; never mask the real installer error.
    try {
        if ($null -ne $progressInvocation -and $progressInvocation.AsyncWaitHandle.WaitOne(3000)) {
            [void]$progressPipeline.EndInvoke($progressInvocation)
            $progressPipeline.Dispose()
            $progressRunspace.Dispose()
        }
    } catch { }
}

# Compare a durable Microsoft Artifact Signing Public Trust certificate profile.
# The generic Public Trust marker is not a profile identity. Require exactly
# one profile-specific OID, plus the normal code-signing and Public Trust EKUs.
function Get-TloArtifactProfileId($Certificate) {
    try {
        $extensions = @($Certificate.Extensions | Where-Object { $_.Oid.Value -eq '2.5.29.37' })
        if ($extensions.Count -ne 1) { return '' }
        $eku = [System.Security.Cryptography.X509Certificates.X509EnhancedKeyUsageExtension]::new(
            $extensions[0], $extensions[0].Critical)
        $oids = @($eku.EnhancedKeyUsages | ForEach-Object { $_.Value })
        if ('1.3.6.1.5.5.7.3.3' -notin $oids -or '1.3.6.1.4.1.311.97.1.0' -notin $oids) { return '' }
        $profiles = @($oids | Where-Object { $_ -match '^1\.3\.6\.1\.4\.1\.311\.97\.(?:[0-9]+\.){3}[0-9]+$' })
        if ($profiles.Count -eq 1) { return [string]$profiles[0] }
    } catch { }
    return ''
}

# Authenticode separately validates the signature and timestamp. This historical
# chain lookup is ONLY to bind a profile OID to the same issuing CA certificate,
# not an alternative to Authenticode or a relaxation of its trust checks.
function Get-TloIssuerAnchor($Certificate) {
    $chain = [System.Security.Cryptography.X509Certificates.X509Chain]::new()
    try {
        $chain.ChainPolicy.VerificationTime = $Certificate.NotBefore.AddMinutes(1)
        $chain.ChainPolicy.RevocationMode = [System.Security.Cryptography.X509Certificates.X509RevocationMode]::NoCheck
        $chain.ChainPolicy.UrlRetrievalTimeout = [TimeSpan]::FromSeconds(10)
        if (-not $chain.Build($Certificate) -or $chain.ChainElements.Count -lt 2) { return '' }
        return [string]$chain.ChainElements[1].Certificate.Thumbprint
    } catch { return '' }
    finally { $chain.Dispose() }
}

# The optional exact leaf thumbprint is supplied ONLY by the application after
# authenticating the signed release asset record. It is not an unsigned GitHub
# property, a user preference or an installed-certificate thumbprint.
function Test-TloSignerContinuity($InstalledCertificate, $CandidateCertificate,
                                   [string]$AuthorizedThumbprint = '', $Diagnostics = $null) {
    if ($null -ne $Diagnostics) {
        $Diagnostics['ContinuityDecision'] = 'Missing signer certificate'
        $Diagnostics['ContinuityMode'] = if ($AuthorizedThumbprint) { 'Authenticated release leaf + profile' } else { 'Legacy certificate/profile/issuer continuity' }
    }
    if ($null -eq $InstalledCertificate -or $null -eq $CandidateCertificate) { return $false }
    if ([string]::IsNullOrWhiteSpace($InstalledCertificate.Subject) -or
        $InstalledCertificate.Subject -ine $CandidateCertificate.Subject) {
        if ($null -ne $Diagnostics) { $Diagnostics['ContinuityDecision'] = 'Publisher subject mismatch or missing' }
        return $false
    }
    # A present pin MUST match even if the old certificate or profile matches.
    # Never fall back to legacy continuity on an invalid or mismatched pin.
    if ($AuthorizedThumbprint -ne '' -and
        ($AuthorizedThumbprint -notmatch '^[A-Fa-f0-9]{40}$' -or
        $AuthorizedThumbprint -ine $CandidateCertificate.Thumbprint)) {
        if ($null -ne $Diagnostics) { $Diagnostics['ContinuityDecision'] = 'Authenticated MSI signer thumbprint malformed or mismatched' }
        return $false
    }
    # Preserve the exact-certificate path for all signing providers.
    if (-not [string]::IsNullOrWhiteSpace($InstalledCertificate.Thumbprint) -and
        $InstalledCertificate.Thumbprint -ieq $CandidateCertificate.Thumbprint) {
        if ($null -ne $Diagnostics) { $Diagnostics['ContinuityDecision'] = 'Same signer certificate' }
        return $true
    }
    $oldProfile = Get-TloArtifactProfileId $InstalledCertificate
    $newProfile = Get-TloArtifactProfileId $CandidateCertificate
    if ($null -ne $Diagnostics) {
        $Diagnostics['InstalledProfile'] = $oldProfile
        $Diagnostics['CandidateProfile'] = $newProfile
    }
    if (-not $oldProfile -or $oldProfile -cne $newProfile) {
        if ($null -ne $Diagnostics) { $Diagnostics['ContinuityDecision'] = 'Artifact Signing profile changed, missing or ambiguous' }
        return $false
    }
    # The offline release signer authenticated this exact leaf and MSI bytes.
    # Together with valid Authenticode on both files and the same durable
    # profile, this establishes continuity despite normal issuing CA rotation
    # or an unavailable historical CA chain. Genuine profile changes still fail.
    if ($AuthorizedThumbprint) {
        if ($null -ne $Diagnostics) { $Diagnostics['ContinuityDecision'] = 'Authorized release leaf and unchanged Artifact Signing profile' }
        return $true
    }
    # Older signed metadata lacks the additional leaf authorization. Preserve
    # its stricter historical issuing-CA check without a permissive fallback.
    $oldAnchor = Get-TloIssuerAnchor $InstalledCertificate
    $newAnchor = Get-TloIssuerAnchor $CandidateCertificate
    if ($null -ne $Diagnostics) {
        $Diagnostics['InstalledHistoricalIssuerThumbprint'] = $oldAnchor
        $Diagnostics['CandidateHistoricalIssuerThumbprint'] = $newAnchor
        $Diagnostics['ContinuityDecision'] = if (-not $oldAnchor -or -not $newAnchor) {
            'Historical issuer chain unavailable'
        } elseif ($oldAnchor -ine $newAnchor) { 'Historical issuer certificate changed' } else { 'Same historical issuing CA and Artifact Signing profile' }
    }
    return (-not [string]::IsNullOrWhiteSpace($oldAnchor) -and $oldAnchor -ieq $newAnchor)
}

function Add-TloSignatureDiagnostics([string]$Label, $Signature) {
    # Diagnostics are best effort; never change a verification result.
    try {
        $signerDiagnostics["${Label}AuthenticodeStatus"] = [string]$Signature.Status
        $signerDiagnostics["${Label}AuthenticodeMessage"] = [string]$Signature.StatusMessage
        $cert = $Signature.SignerCertificate
        if ($null -eq $cert) { return }
        $signerDiagnostics["${Label}Subject"] = [string]$cert.Subject
        $signerDiagnostics["${Label}Issuer"] = [string]$cert.Issuer
        $signerDiagnostics["${Label}Thumbprint"] = [string]$cert.Thumbprint
        $signerDiagnostics["${Label}NotBefore"] = $cert.NotBefore.ToUniversalTime().ToString('o')
        $signerDiagnostics["${Label}NotAfter"] = $cert.NotAfter.ToUniversalTime().ToString('o')
        $signerDiagnostics["${Label}ArtifactProfile"] = Get-TloArtifactProfileId $cert
        $signerDiagnostics["${Label}EKUs"] = (@($cert.Extensions | Where-Object { $_.Oid.Value -eq '2.5.29.37' } | ForEach-Object { $_.Format($false) }) -join '; ')
    } catch { $signerDiagnostics["${Label}DiagnosticError"] = $_.Exception.Message }
}

# Read the persisted MSI data home, not the process environment (which can
# be stale or explicitly overridden for a single TLO launch).
function ConvertTo-TloAbsoluteDataHome([string]$Value) {
    if ([string]::IsNullOrWhiteSpace($Value) -or
        $Value -notmatch '^(?:[A-Za-z]:[\\/]|\\\\[^\\]+\\[^\\]+(?:\\|$))' -or
        $Value -match '^\\\\[?.]\\' -or $Value.Contains('"')) {
        throw 'TLOHome is missing or not a fully qualified local/UNC directory. Use the verified MSI folder chooser to select the intended data home.'
    }
    $full = [IO.Path]::GetFullPath($Value)
    if ($full.TrimEnd([char]'\') -ieq ([IO.Path]::GetPathRoot($full)).TrimEnd([char]'\')) {
        throw 'TLOHome must be a data folder, not a drive or share root.'
    }
    return $full.TrimEnd([char]'\')
}

function Get-TloConfiguredDataHome([string]$ProgramRoot) {
    $settings = Get-ItemProperty -LiteralPath 'HKCU:\Software\TradersLittleOrganizer\UserSettings' -ErrorAction Stop
    $userHome = [Environment]::GetEnvironmentVariable('TLOHome', 'User')
    $signerDiagnostics['RegistryDataHome'] = [string]$settings.DataHome
    $signerDiagnostics['UserEnvironmentTLOHome'] = $userHome
    $dataHome = ConvertTo-TloAbsoluteDataHome ([string]$settings.DataHome)
    if (-not [string]::IsNullOrWhiteSpace($userHome)) {
        if ((ConvertTo-TloAbsoluteDataHome $userHome) -ine $dataHome) {
            throw "Saved MSI DataHome and the user TLOHome environment variable disagree. Automatic upgrade is blocked; select the intended full path in the verified MSI."
        }
    }
    if (($dataHome + '\').StartsWith($ProgramRoot, [StringComparison]::OrdinalIgnoreCase)) {
        throw 'TLOHome must be outside the TLO application directory.'
    }
    if (-not (Test-Path -LiteralPath $dataHome -PathType Container)) {
        throw "Configured TLOHome is unavailable: $dataHome. Automatic upgrade will not create or choose a different drive."
    }
    return $dataHome
}

trap {
    if ($installationSucceeded) {
        $message = "TLO update installed, but the post-installation handoff encountered a problem: $($_.Exception.Message)"
    } else {
        $message = "TLO MSI automatic update failed: $($_.Exception.Message)"
    }
    Stop-TloUpdateProgress
    $failureLog = Join-Path ([IO.Path]::GetTempPath()) ('TLO-MSI-Update-LastError-' + [guid]::NewGuid().ToString('N') + '.txt')
    try {
        $lines = @($message, "Stage: $($progressState.Status)", "MSI: $MsiPath", "Installed root: $InstallRoot")
        $lines += @($signerDiagnostics.GetEnumerator() | ForEach-Object { "$($_.Key): $($_.Value)" })
        $lines | Out-File -LiteralPath $failureLog -Encoding UTF8
    } catch { $failureLog = "Could not write failure log: $($_.Exception.Message)" }
    try {
        Add-Type -AssemblyName System.Windows.Forms
        [System.Windows.Forms.MessageBox]::Show(
            "$message`n`nDetails: $failureLog", ('Traders Little Organizer' + [char]0x2122 + ' Update'),
            [System.Windows.Forms.MessageBoxButtons]::OK,
            [System.Windows.Forms.MessageBoxIcon]::Error) | Out-Null
    } catch { [Console]::Error.WriteLine($message) }
    exit 1
}
Start-TloUpdateProgress
$progressState.Status = 'Checking the downloaded installer and its signature...'
$InstallerState = Get-ItemProperty -LiteralPath 'HKCU:\Software\TradersLittleOrganizer\Installer' -ErrorAction Stop
if ($InstallerState.InstallMethod -ne 'msi') { throw 'Not an MSI-owned installation.' }
$registeredRoot = [string]$InstallerState.InstallPath
$root = ([IO.Path]::GetFullPath($InstallRoot)).TrimEnd([char]'\') + '\'
if ($root -ine (([IO.Path]::GetFullPath($registeredRoot)).TrimEnd([char]'\') + '\')) {
    throw 'Installation root no longer matches MSI registry ownership; refusing update.'
}
# Resolve to the native filesystem path. PowerShell's generic .Path can be
# provider-qualified (FileSystem::...), which msiexec does not understand.
# Keep the exact path given by the application, never search for a similar MSI.
if (-not (Test-Path -LiteralPath $MsiPath -PathType Leaf)) {
    throw "Downloaded TLO MSI is missing at '$MsiPath'. Check Downloads or security-software quarantine, then install the official MSI manually."
}
$resolvedMsi = Resolve-Path -LiteralPath $MsiPath -ErrorAction Stop
$msi = [IO.Path]::GetFullPath($resolvedMsi.ProviderPath)
if ([IO.Path]::GetExtension($msi) -ine '.msi') { throw 'A .msi package is required.' }

# Authentication is TWO gates: pinned-signature verified release manifest's hash
# at the app level, plus Authenticode signature on this MSI and local rehash.
$actual = (Get-FileHash -LiteralPath $msi -Algorithm SHA256).Hash
if ($actual -ine $ExpectedSha256) { throw 'Downloaded MSI hash mismatch; refusing to execute.' }
$signature = Get-AuthenticodeSignature -LiteralPath $msi
Add-TloSignatureDiagnostics 'Candidate' $signature
if ($signature.Status -ne 'Valid' -or $null -eq $signature.SignerCertificate) {
    throw "MSI Authenticode signature not valid: $($signature.Status)"
}
# The installed signed EXE establishes the expected publisher. New metadata
# authenticates the candidate leaf; older metadata retains the historical CA
# check. Genuine publisher/profile changes still require manual review.
$existingExe = Join-Path $root 'tlo-main.exe'
if (-not (Test-Path -LiteralPath $existingExe -PathType Leaf)) {
    throw 'Cannot establish installed TLO publisher: tlo-main.exe is missing.'
}
$installedSignature = Get-AuthenticodeSignature -LiteralPath $existingExe
Add-TloSignatureDiagnostics 'Installed' $installedSignature
if ($installedSignature.Status -ne 'Valid' -or $null -eq $installedSignature.SignerCertificate) {
    throw 'Cannot establish installed TLO publisher: installed executable is not signed and valid.'
}
if ($signature.SignerCertificate.Subject -ine $installedSignature.SignerCertificate.Subject) {
    $signerDiagnostics['ContinuityDecision'] = 'Publisher subject mismatch'
    throw 'MSI publisher does not match the verified installed TLO publisher.'
}
if (-not (Test-TloSignerContinuity $installedSignature.SignerCertificate $signature.SignerCertificate $ExpectedSignerThumbprint $signerDiagnostics)) {
    throw "TLO MSI signer identity has changed or could not be verified. $($signerDiagnostics['ContinuityDecision']). Automatic installation is blocked; install the new verified MSI manually."
}

$dataHome = Get-TloConfiguredDataHome $root
$signerDiagnostics['ConfiguredTLOHome'] = $dataHome
$progressState.Status = 'Waiting for TLO to close...'
$deadline = (Get-Date).AddSeconds($ShutdownTimeoutSeconds)
while (Get-Process -Id $WaitForPid -ErrorAction SilentlyContinue) {
    if ((Get-Date) -gt $deadline) { throw 'TLO did not exit; leaving installed version unchanged.' }
    Start-Sleep -Milliseconds 500
}
# A different TLO GUI, CLI, or helper process may still have files locked.
# Enumerate actual executable paths to avoid matching unrelated portable TLOs.
$progressState.Status = 'Waiting for all other installed TLO processes to close...'
while ($true) {
    $otherTlo = @(Get-CimInstance -ClassName Win32_Process | Where-Object {
        $_.ExecutablePath -and $_.ExecutablePath.StartsWith(
            $root, [StringComparison]::OrdinalIgnoreCase)
    })
    if ($otherTlo.Count -eq 0) { break }
    $runningNames = (($otherTlo | ForEach-Object { [IO.Path]::GetFileName($_.ExecutablePath) } | Sort-Object -Unique) -join ', ')
    $progressState.Status = "Close these TLO programs to continue: $runningNames"
    if ((Get-Date) -gt $deadline) {
        throw "These installed TLO programs are still running: $runningNames. Update cancelled; close them and retry."
    }
    Start-Sleep -Seconds 2
}
$progressState.Status = 'Performing the final installer integrity check...'
# Prevent writes and replacement during final verification and installer use.
$msiHandle = [IO.File]::Open($msi, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::Read)
try {
if ((Get-FileHash -LiteralPath $msi -Algorithm SHA256).Hash -ine $ExpectedSha256) {
    throw 'MSI changed while waiting for application exit.'
}
# Recheck the same signature under the same lock that protects the final hash
# and installer use; never execute a file whose signature no longer validates.
$finalSignature = Get-AuthenticodeSignature -LiteralPath $msi
Add-TloSignatureDiagnostics 'Final' $finalSignature
if ($finalSignature.Status -ne 'Valid' -or $null -eq $finalSignature.SignerCertificate -or
    $finalSignature.SignerCertificate.Thumbprint -ine $signature.SignerCertificate.Thumbprint -or
    ($ExpectedSignerThumbprint -and $finalSignature.SignerCertificate.Thumbprint -ine $ExpectedSignerThumbprint)) {
    throw 'MSI signer or Authenticode validation changed before installation; refusing to execute.'
}
$log = Join-Path ([IO.Path]::GetTempPath()) ('TLO-MSI-Update-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.log')
$quoted = '"' + $msi + '"'
# Quote the exact full folder once for each MSI property. The normalized
# non-root path has no trailing backslash or embedded quote.
if ((Get-TloConfiguredDataHome $root) -ine $dataHome) {
    throw 'TLOHome changed while waiting for TLO to close; no installer was launched.'
}
$dataArg = 'TLODATAFOLDER="' + $dataHome + '"'
$expectedDataArg = 'TLOEXPECTEDHOME="' + $dataHome + '"'
$msiArgs = @('/i', $quoted, $dataArg, $expectedDataArg, '/qn', '/norestart', '/L*v', ('"' + $log + '"'))
$progressState.Status = 'Installing the update. Please keep TLO closed...'
$result = Start-Process -FilePath (Join-Path ([Environment]::SystemDirectory) 'msiexec.exe') -ArgumentList $msiArgs -WindowStyle Hidden -Wait -PassThru
} finally { $msiHandle.Dispose() }
if ($result.ExitCode -notin @(0,3010)) {
    $sourceHint = switch ($result.ExitCode) {
        1612 { 'Windows Installer could not locate a previous installation source, not necessarily the newly downloaded MSI. Inspect the MSI log for SOURCEMGMT and ResolveSource messages.' }
        1619 { 'Windows Installer could not open the downloaded MSI. Confirm its exact path and check access controls and security software.' }
        1620 { 'Windows Installer rejected the MSI package. Confirm the package and signature before retrying.' }
        1603 { 'Inspect the verbose MSI log for Return value 3, error 1926, Config.Msi and the resolved TLODATAFOLDER. Do not delete rollback files or disable rollback.' }
        default { 'Inspect the MSI verbose log for the actual failing operation.' }
    }
    throw "MSI upgrade failed (Windows Installer code $($result.ExitCode)); $sourceHint New MSI: $msi. Log: $log. The downloaded MSI was not removed."
}
$installationSucceeded = $true
if ((Get-TloConfiguredDataHome $root) -ine $dataHome) {
    throw "MSI did not preserve the intended TLOHome: $dataHome. Do not move or delete either folder; inspect the verbose MSI log: $log"
}
foreach ($db in @('artists.sqlite','cities.sqlite','venues.sqlite','events.txt')) {
    if (-not (Test-Path -LiteralPath (Join-Path $dataHome ("TLO_DBs\" + $db)) -PathType Leaf)) {
        throw "MSI did not install the managed database at the intended TLOHome: $dataHome\TLO_DBs\$db. Log: $log"
    }
}
if ($result.ExitCode -eq 3010) {
    Stop-TloUpdateProgress
    Add-Type -AssemblyName System.Windows.Forms
    [void][System.Windows.Forms.MessageBox]::Show(
        'The TLO update was installed. Restart Windows before using the updated application.',
        ('Traders Little Organizer' + [char]0x2122 + ' Update'),
        [System.Windows.Forms.MessageBoxButtons]::OK,
        [System.Windows.Forms.MessageBoxIcon]::Information)
} elseif ($RestartExe) {
    $progressState.Status = 'Update installed. Starting TLO...'
    if (-not ($RestartExe.StartsWith($root, [StringComparison]::OrdinalIgnoreCase) -and
            (Test-Path -LiteralPath $RestartExe -PathType Leaf))) {
        throw 'Update installed, but the TLO restart executable is missing or outside the installation root. Start TLO from the Start menu.'
    }
    try {
        $restarted = Start-Process -FilePath $RestartExe -PassThru
    } catch {
        throw "Update installed, but TLO could not restart. Start TLO from the Start menu. $($_.Exception.Message)"
    }
    # Give the GUI a bounded chance to initialize. Some packaged loaders do
    # not expose a message loop; this wait is advisory, not an install gate.
    try { [void]$restarted.WaitForInputIdle(15000) } catch { }
    Stop-TloUpdateProgress
} else {
    Stop-TloUpdateProgress
}
# Deliberately do not delete the MSI immediately after handoff; it is useful
# for diagnostics, recovery, and MSI source repair if the cache is unavailable.
