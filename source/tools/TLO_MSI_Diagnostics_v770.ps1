# Read-only diagnostic for TLO MSI destination and rollback error 1926.
# Run in the same Windows account that installed TLO. No registry, files,
# permissions, Windows Installer state, or drive contents are modified.
[CmdletBinding()]
param()
$ErrorActionPreference = 'Continue'
Write-Output '=== TLO installation registry ==='
Get-ItemProperty -LiteralPath 'HKCU:\Software\TradersLittleOrganizer\Installer' -ErrorAction SilentlyContinue |
    Select-Object InstallMethod, InstallPath | Format-List
Write-Output '=== TLO data home settings ==='
Get-ItemProperty -LiteralPath 'HKCU:\Software\TradersLittleOrganizer\UserSettings' -ErrorAction SilentlyContinue |
    Select-Object DataHome | Format-List
foreach ($scope in @('Process','User','Machine')) {
    Write-Output ("{0} TLOHome: {1}" -f $scope, [Environment]::GetEnvironmentVariable('TLOHome', $scope))
}
Write-Output '=== Filesystem and free space ==='
Get-CimInstance Win32_LogicalDisk -Filter "DeviceID='C:' OR DeviceID='F:'" |
    Select-Object DeviceID, DriveType, FileSystem, VolumeName, Size, FreeSpace | Format-Table -AutoSize
foreach ($path in @('C:\.tlo','F:\.tlo','C:\Config.Msi','F:\Config.Msi')) {
    Write-Output "=== $path ==="
    try {
        Get-Item -LiteralPath $path -Force -ErrorAction Stop | Select-Object FullName, Attributes, LastWriteTime | Format-List
        Get-Acl -LiteralPath $path -ErrorAction Stop | Select-Object Owner, AccessToString | Format-List
        if ($path.EndsWith('.tlo')) {
            Get-ChildItem -LiteralPath (Join-Path $path 'TLO_DBs') -File -Force -ErrorAction Stop |
                Select-Object Name, Length, LastWriteTime | Format-Table -AutoSize
        }
    } catch { Write-Output $_.Exception.Message }
}
Write-Output '=== Registered per-user TLO uninstall entry ==='
# Do NOT use Win32_Product: enumerating it may trigger MSI repair.
Get-ItemProperty -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\*' -ErrorAction SilentlyContinue |
    Where-Object { $_.DisplayName -in @('Traders Little Organizer', ('Traders Little Organizer' + [char]0x2122)) } |
    Select-Object DisplayName, DisplayVersion, PSChildName, InstallLocation, InstallSource, UninstallString | Format-List
Write-Output '=== Recent installer events (read-only) ==='
Get-WinEvent -FilterHashtable @{LogName='Application';ProviderName='MsiInstaller';StartTime=(Get-Date).AddDays(-3)} -MaxEvents 60 -ErrorAction SilentlyContinue |
    Where-Object { $_.Message -match 'Traders Little Organizer|Config\.Msi|1926' } |
    Select-Object -First 12 TimeCreated, Id, Message | Format-List
Write-Output 'Do not delete Config.Msi or change its ACLs. Retain the original MSI and protect the intended TLOHome.'
