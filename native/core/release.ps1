# Build the uiAccess core and sign it with a throwaway, this-PC-only certificate.
# Then run install.ps1 elevated (one UAC prompt) to trust that certificate and install under Program Files.
# A real release signs with a code-signing certificate from a certificate authority instead.
#   -KeepKey  keep the private key while the core is still changing (delete it later with -DeleteKey)
#   -DeleteKey  delete the private key of the current dev certificate: nothing more can be signed with it
param([switch]$KeepKey, [switch]$DeleteKey)
$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$cerPath = Join-Path $here "winsight-core-dev.cer"

if ($DeleteKey) {
    $cer = New-Object System.Security.Cryptography.X509Certificates.X509Certificate2 $cerPath
    Remove-Item -Path ("Cert:\CurrentUser\My\" + $cer.Thumbprint) -DeleteKey -ErrorAction SilentlyContinue
    "private key of $($cer.Thumbprint) deleted"
    return
}

$out = Join-Path $here "out-uiaccess"
dotnet publish (Join-Path $here "winsight-core.csproj") -c Release -p:UiAccess=true -p:IntermediateOutputPath=obj\uiaccess\ -o $out --nologo -v q
if ($LASTEXITCODE -ne 0) { throw "build failed" }

$signtool = Get-ChildItem "C:\Program Files (x86)\Windows Kits\10\bin" -Recurse -Filter signtool.exe |
    Where-Object FullName -match '\\x64\\' | Select-Object -Last 1 -ExpandProperty FullName
$cert = $null
if (Test-Path $cerPath) {  # reuse the current dev certificate while its key is kept: no new trust needed
    $old = New-Object System.Security.Cryptography.X509Certificates.X509Certificate2 $cerPath
    $cert = Get-Item ("Cert:\CurrentUser\My\" + $old.Thumbprint) -ErrorAction SilentlyContinue
    if ($cert -and -not $cert.HasPrivateKey) { $cert = $null }
}
if (-not $cert) { $cert = New-SelfSignedCertificate -Type CodeSigningCert -Subject "CN=winsight-core dev (this PC only)" `
    -CertStoreLocation Cert:\CurrentUser\My -KeyExportPolicy NonExportable -NotAfter (Get-Date).AddYears(2)
    Export-Certificate -Cert $cert -FilePath $cerPath | Out-Null }
& $signtool sign /q /fd sha256 /sha1 $cert.Thumbprint (Join-Path $out "winsight-core.exe") (Join-Path $out "winsight-core.dll")
if ($LASTEXITCODE -ne 0) { throw "signing failed" }
if (-not $KeepKey) { Remove-Item -Path ("Cert:\CurrentUser\My\" + $cert.Thumbprint) -DeleteKey }
"signed with $($cert.Thumbprint); private key " + $(if ($KeepKey) { "KEPT (run -DeleteKey when done)" } else { "deleted" })
