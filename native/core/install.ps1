# Needs admin (one UAC prompt): trust the dev certificate from release.ps1 and install the signed core under
# Program Files, which is what Windows requires before it grants uiAccess.
#   -Replace <thumbprints>  earlier dev certificates to take back out of the trusted stores
#   -RemoveSpike            also remove the old winsight-uiaccess spike install
#   -Uninstall              remove the core and its certificate instead
param([string[]]$Replace = @(), [switch]$RemoveSpike, [switch]$Uninstall)
$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$cerPath = Join-Path $here "winsight-core-dev.cer"
$log = Join-Path $here "install.log"
$target = Join-Path $env:ProgramFiles "winsight-core"
try {
    $thumb = (New-Object System.Security.Cryptography.X509Certificates.X509Certificate2 $cerPath).Thumbprint
    foreach ($t in $Replace + $(if ($Uninstall) { @($thumb) } else { @() })) {
        foreach ($store in "Root", "TrustedPublisher") { Remove-Item "Cert:\LocalMachine\$store\$t" -ErrorAction SilentlyContinue }
    }
    if ($RemoveSpike) { Remove-Item (Join-Path $env:ProgramFiles "winsight-uiaccess") -Recurse -Force -ErrorAction SilentlyContinue }
    Get-Process winsight-core -ErrorAction SilentlyContinue | Stop-Process -Force
    if ($Uninstall) {
        Remove-Item $target -Recurse -Force -ErrorAction SilentlyContinue
        "uninstalled $target; certificate $thumb removed" | Set-Content $log
        return
    }
    Import-Certificate -FilePath $cerPath -CertStoreLocation Cert:\LocalMachine\Root | Out-Null
    Import-Certificate -FilePath $cerPath -CertStoreLocation Cert:\LocalMachine\TrustedPublisher | Out-Null
    Remove-Item $target -Recurse -Force -ErrorAction SilentlyContinue
    New-Item -ItemType Directory -Force $target | Out-Null
    Copy-Item (Join-Path $here "out-uiaccess\*") $target -Recurse -Force
    "installed to $target; certificate $thumb trusted" | Set-Content $log
} catch {
    "FAILED: $_" | Set-Content $log
}
