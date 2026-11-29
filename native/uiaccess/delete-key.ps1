# Delete the dev certificate's private key once the spike is final: nothing new can be signed with it after this.
$cer = New-Object System.Security.Cryptography.X509Certificates.X509Certificate2 (Join-Path (Split-Path -Parent $MyInvocation.MyCommand.Path) "winsight-uiaccess-dev.cer")
Remove-Item -Path ("Cert:\CurrentUser\My\" + $cer.Thumbprint) -DeleteKey -ErrorAction SilentlyContinue
"private key of $($cer.Thumbprint) deleted"
