# Run the installed uiAccess spike against an (elevated) window and show its log.
param([string]$Title = "Task Manager", [switch]$Act)
$exe = Join-Path $env:ProgramFiles "winsight-uiaccess\winsight-uiaccess.exe"
$log = Join-Path ([Environment]::GetFolderPath("MyDocuments")) "winsight-uiaccess.log"
$argsLine = "`"$Title`"" + $(if ($Act) { " --act" } else { "" })
$p = Start-Process $exe -ArgumentList $argsLine -PassThru -Wait -WindowStyle Minimized
"exit code $($p.ExitCode)"
Get-Content $log
