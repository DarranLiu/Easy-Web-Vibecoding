$ErrorActionPreference = "Stop"
$exe = (Resolve-Path "target/release/easy-vibe-desktop.exe").Path
$process = Start-Process -FilePath $exe -WindowStyle Normal -PassThru
try {
    $deadline = (Get-Date).AddSeconds(45)
    do {
        Start-Sleep -Milliseconds 400
        $process.Refresh()
        if ($process.HasExited) { throw "Desktop exited early ($($process.ExitCode))" }
        if ($process.MainWindowHandle -ne 0 -and $process.MainWindowTitle -eq "Easy Vibe Desktop") { return }
    } while ((Get-Date) -lt $deadline)
    throw "Desktop did not create its main window"
} finally {
    if (!$process.HasExited) { Stop-Process -Id $process.Id }
}
