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
    [ValidateRange(10, 900)][int]$ShutdownTimeoutSeconds = 300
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
            $form.Text = 'Traders Little Organizer Update'
            $form.ClientSize = [System.Drawing.Size]::new(480, 184)
            $form.AutoScaleMode = [System.Windows.Forms.AutoScaleMode]::Dpi
            $form.StartPosition = 'CenterScreen'
            $form.FormBorderStyle = 'FixedDialog'
            $form.ControlBox = $false
            $form.ShowInTaskbar = $true

            $heading = New-Object System.Windows.Forms.Label
            $heading.Text = 'Updating Traders Little Organizer'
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

function Test-TloSignerContinuity($InstalledCertificate, $CandidateCertificate) {
    if ($null -eq $InstalledCertificate -or $null -eq $CandidateCertificate) { return $false }
    if ([string]::IsNullOrWhiteSpace($InstalledCertificate.Subject) -or
        $InstalledCertificate.Subject -ine $CandidateCertificate.Subject) { return $false }
    # Preserve the exact-certificate path for all other signing providers.
    if (-not [string]::IsNullOrWhiteSpace($InstalledCertificate.Thumbprint) -and
        $InstalledCertificate.Thumbprint -ieq $CandidateCertificate.Thumbprint) { return $true }
    $oldProfile = Get-TloArtifactProfileId $InstalledCertificate
    $newProfile = Get-TloArtifactProfileId $CandidateCertificate
    if (-not $oldProfile -or $oldProfile -cne $newProfile) { return $false }
    $oldAnchor = Get-TloIssuerAnchor $InstalledCertificate
    $newAnchor = Get-TloIssuerAnchor $CandidateCertificate
    return (-not [string]::IsNullOrWhiteSpace($oldAnchor) -and $oldAnchor -ieq $newAnchor)
}

trap {
    if ($installationSucceeded) {
        $message = "TLO update installed, but the post-installation handoff encountered a problem: $($_.Exception.Message)"
    } else {
        $message = "TLO MSI automatic update failed: $($_.Exception.Message)"
    }
    Stop-TloUpdateProgress
    $failureLog = Join-Path ([IO.Path]::GetTempPath()) ('TLO-MSI-Update-LastError-' + [guid]::NewGuid().ToString('N') + '.txt')
    try { $message | Out-File -LiteralPath $failureLog -Encoding UTF8 } catch { $failureLog = "Could not write failure log: $($_.Exception.Message)" }
    try {
        Add-Type -AssemblyName System.Windows.Forms
        [System.Windows.Forms.MessageBox]::Show(
            "$message`n`nDetails: $failureLog", 'Traders Little Organizer Update',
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
if ($signature.Status -ne 'Valid' -or $null -eq $signature.SignerCertificate) {
    throw "MSI Authenticode signature not valid: $($signature.Status)"
}
# The installed signed EXE establishes the expected publisher. Exact cert
# continuity OR the same validated Artifact Signing profile and issuing CA is
# required. A genuine publisher/profile/CA change still requires manual review.
$existingExe = Join-Path $root 'tlo-main.exe'
if (-not (Test-Path -LiteralPath $existingExe -PathType Leaf)) {
    throw 'Cannot establish installed TLO publisher: tlo-main.exe is missing.'
}
$installedSignature = Get-AuthenticodeSignature -LiteralPath $existingExe
if ($installedSignature.Status -ne 'Valid' -or $null -eq $installedSignature.SignerCertificate) {
    throw 'Cannot establish installed TLO publisher: installed executable is not signed and valid.'
}
if ($signature.SignerCertificate.Subject -ine $installedSignature.SignerCertificate.Subject) {
    throw 'MSI publisher does not match the verified installed TLO publisher.'
}
if (-not (Test-TloSignerContinuity $installedSignature.SignerCertificate $signature.SignerCertificate)) {
    throw 'TLO MSI signer identity has changed or could not be verified. Automatic installation is blocked; install the new verified MSI manually.'
}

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
$log = Join-Path ([IO.Path]::GetTempPath()) ('TLO-MSI-Update-' + (Get-Date -Format 'yyyyMMdd-HHmmss') + '.log')
$quoted = '"' + $msi + '"'
$msiArgs = @('/i', $quoted, '/qn', '/norestart', '/L*v', ('"' + $log + '"'))
$progressState.Status = 'Installing the update. Please keep TLO closed...'
$result = Start-Process -FilePath (Join-Path ([Environment]::SystemDirectory) 'msiexec.exe') -ArgumentList $msiArgs -WindowStyle Hidden -Wait -PassThru
} finally { $msiHandle.Dispose() }
if ($result.ExitCode -notin @(0,3010)) {
    $sourceHint = switch ($result.ExitCode) {
        1612 { 'Windows Installer could not locate a previous installation source, not necessarily the newly downloaded MSI. Inspect the MSI log for SOURCEMGMT and ResolveSource messages.' }
        1619 { 'Windows Installer could not open the downloaded MSI. Confirm its exact path and check access controls and security software.' }
        1620 { 'Windows Installer rejected the MSI package. Confirm the package and signature before retrying.' }
        default { 'Inspect the MSI verbose log for the actual failing operation.' }
    }
    throw "MSI upgrade failed (Windows Installer code $($result.ExitCode)); $sourceHint New MSI: $msi. Log: $log. The downloaded MSI was not removed."
}
$installationSucceeded = $true
if ($result.ExitCode -eq 3010) {
    Stop-TloUpdateProgress
    Add-Type -AssemblyName System.Windows.Forms
    [void][System.Windows.Forms.MessageBox]::Show(
        'The TLO update was installed. Restart Windows before using the updated application.',
        'Traders Little Organizer Update',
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
