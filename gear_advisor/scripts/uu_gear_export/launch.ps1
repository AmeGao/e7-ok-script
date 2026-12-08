[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$runner = (Get-Command pwsh.exe -ErrorAction SilentlyContinue).Source
if (-not $runner) {
    foreach ($package in (Get-AppxPackage -Name 'OpenAI.CodexPrimaryRuntime*' | Sort-Object Version -Descending)) {
        $candidate = Join-Path $package.InstallLocation 'dependencies\native\powershell\pwsh.exe'
        if (Test-Path -LiteralPath $candidate -PathType Leaf) {
            $runner = $candidate
            break
        }
    }
}
if (-not $runner) {
    [Console]::Error.WriteLine('PowerShell 7.4 or later is required.')
    exit 1
}
& $runner -NoProfile -File (Join-Path $PSScriptRoot 'export.ps1') @args
exit $LASTEXITCODE
