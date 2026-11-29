# Needs admin: undo install-elevated.ps1 (remove the trusted dev certificate and the installed spike).
$here = Split-Path -Parent $MyInvocation.MyCommand.Path
$thumb = (New-Object System.Security.Cryptography.X509Certificates.X509Certificate2 (Join-Path $here "winsight-uiaccess-dev.cer")).Thumbprint
foreach ($store in "Root", "TrustedPublisher") { Remove-Item "Cert:\LocalMachine\$store\$thumb" -ErrorAction SilentlyContinue }
Remove-Item (Join-Path $env:ProgramFiles "winsight-uiaccess") -Recurse -Force -ErrorAction SilentlyContinue
"removed certificate $thumb and $env:ProgramFiles\winsight-uiaccess"
