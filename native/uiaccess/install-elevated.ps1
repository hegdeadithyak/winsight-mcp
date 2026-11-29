# Needs admin (run through a UAC prompt): trust the dev certificate and install the signed spike in a protected
# folder, which is what Windows requires before it grants uiAccess. Undo with uninstall-elevated.ps1.
param([string]$RemoveThumb = "")  # an earlier dev certificate to take back out of the trusted stores
$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$cer = Join-Path $here "winsight-uiaccess-dev.cer"
$log = Join-Path $here "install.log"
try {
    if ($RemoveThumb) {
        foreach ($store in "Root", "TrustedPublisher") { Remove-Item "Cert:\LocalMachine\$store\$RemoveThumb" -ErrorAction SilentlyContinue }
    }
    Import-Certificate -FilePath $cer -CertStoreLocation Cert:\LocalMachine\Root | Out-Null
    Import-Certificate -FilePath $cer -CertStoreLocation Cert:\LocalMachine\TrustedPublisher | Out-Null
    $target = Join-Path $env:ProgramFiles "winsight-uiaccess"
    New-Item -ItemType Directory -Force $target | Out-Null
    Copy-Item (Join-Path $here "out\*") $target -Recurse -Force
    "installed to $target; certificate trusted" | Set-Content $log
} catch {
    "FAILED: $_" | Set-Content $log
}
