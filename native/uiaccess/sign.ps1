# Dev-only: sign the spike with a throwaway self-signed certificate, then DELETE its private key, so the
# certificate (trusted machine-wide by install-elevated.ps1) can never sign anything else.
# A real release uses a code-signing certificate from a certificate authority instead.
param([switch]$KeepKey)  # keep the key while the spike is still changing; delete it with delete-key.ps1 after
$ErrorActionPreference = "Stop"
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$exe = Join-Path $here "out\winsight-uiaccess.exe"
$signtool = Get-ChildItem "C:\Program Files (x86)\Windows Kits\10\bin" -Recurse -Filter signtool.exe |
    Where-Object FullName -match '\\x64\\' | Select-Object -Last 1 -ExpandProperty FullName

$cert = New-SelfSignedCertificate -Type CodeSigningCert -Subject "CN=winsight uiAccess dev (this PC only)" `
    -CertStoreLocation Cert:\CurrentUser\My -KeyExportPolicy NonExportable -NotAfter (Get-Date).AddYears(2)
Export-Certificate -Cert $cert -FilePath (Join-Path $here "winsight-uiaccess-dev.cer") | Out-Null
& $signtool sign /fd sha256 /sha1 $cert.Thumbprint $exe
if ($LASTEXITCODE -ne 0) { throw "signing failed" }

if ($KeepKey) {
    "signed $exe with $($cert.Thumbprint); private key KEPT until delete-key.ps1 runs"
} else {
    # The private key goes now: nothing new can ever be signed with this certificate.
    Remove-Item -Path ("Cert:\CurrentUser\My\" + $cert.Thumbprint) -DeleteKey
    "signed $exe with $($cert.Thumbprint); private key deleted"
}
