#Requires -Version 7.4
[CmdletBinding()]
param(
    [string] $GamePath = $env:E7_GAME_EXE,
    [string] $ScapyRoot = $env:E7_SCAPY_ROOT,
    [string] $PythonPath,
    [ValidateRange(1, 65535)]
    [int] $LocalPort = 1111,
    [ValidateRange(5, 900)]
    [int] $WaitSeconds = 180,
    [string] $OutputDirectory = (Join-Path $PSScriptRoot '..\..\data'),
    [string] $ControlFile,
    [switch] $JsonResult,
    [switch] $Check
)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [Text.UTF8Encoding]::new($false)
$env:PYTHONIOENCODING = 'utf-8'
$vendor = Join-Path $PSScriptRoot 'vendor'
try {
    if (-not $PythonPath) { $PythonPath = (Get-Command python.exe -ErrorAction Stop).Source }
    if (-not $GamePath -or -not (Test-Path -LiteralPath $GamePath -PathType Leaf)) {
        throw "找不到第七史诗 Windows 原生版。请设置 E7_GAME_EXE 或用 -GamePath 指定 EpicSeven.exe。"
    }
    if (-not $ScapyRoot -or -not (Test-Path -LiteralPath (Join-Path $ScapyRoot 'scapy\__init__.py') -PathType Leaf)) {
        throw "找不到 Fribbels 自带的 Scapy。请设置 E7_SCAPY_ROOT 或用 -ScapyRoot 指定其 data\py 目录。"
    }
    $sources = (Get-ChildItem -LiteralPath $vendor -Filter '*.cs' -File).FullName
    Add-Type -Path $sources -CompilerOptions '/nullable:enable'
    $parser = [TiezhuToolbox.Modules.GearScan.EpicSevenLocalGearParser]::new((Join-Path $vendor 'assets'))

    $captureScript = Join-Path $PSScriptRoot 'capture.py'
    if ($Check) {
        $null = & $PythonPath $captureScript $ScapyRoot $GamePath $LocalPort $WaitSeconds --check
        if ($LASTEXITCODE -ne 0) { throw 'Npcap 或 Scapy 环境检查失败。' }
        $empty = [TiezhuToolbox.Modules.GearScan.FribbelsGearExporter]::ConvertParserResponse('{"data":[],"units":[]}', 0)
        if ($empty.ItemCount -ne 0 -or $empty.HeroCount -ne 0) { throw '离线解析器检查失败。' }
        Write-Host '检查通过。Python、Npcap 回环接口及离线解析器可以使用。'
        exit 0
    }

    $arguments = @($ScapyRoot, $GamePath, $LocalPort, $WaitSeconds)
    if ($ControlFile) { $arguments += @('--control-file', $ControlFile) }
    $document = & $PythonPath $captureScript @arguments
    if ($LASTEXITCODE -eq 2) { exit 2 }
    if ($LASTEXITCODE -ne 0) { throw '回环扫描失败，请核对电脑端 UU 和 Npcap。' }
    $result = $document | ConvertFrom-Json
    if ($result.count -eq 0) {
        throw "本轮没有收到 Windows 原生版通过 UU 本机端口 $LocalPort 返回的数据。请保持电脑端 UU 加速，等脚本提示就绪后完全退出并重开原生版。"
    }
    $rawCapture = [Convert]::FromBase64String($result.capture)
    $stream = [IO.MemoryStream]::new($rawCapture)
    try {
        $parsed = $parser.Parse($stream, 0, [TiezhuToolbox.Modules.GearScan.GearScanHeroFilter]::All, [uint16] $LocalPort)
    } finally {
        $stream.Dispose()
    }
    $directory = (New-Item -ItemType Directory -Path $OutputDirectory -Force).FullName
    $destination = Join-Path $directory ("fribbels-uu-" + (Get-Date -Format 'yyyyMMdd-HHmmss-fff') + '.txt')
    $temporary = $destination + '.tmp'
    try {
        [IO.File]::WriteAllText($temporary, $parsed.GearText)
        [IO.File]::Move($temporary, $destination)
    } finally {
        if ([IO.File]::Exists($temporary)) { [IO.File]::Delete($temporary) }
    }
    if ($JsonResult) {
        @{ path = $destination; items = $parsed.ItemCount; heroes = $parsed.HeroCount } | ConvertTo-Json -Compress
        exit 0
    }
    Write-Host "导出完成。装备 $($parsed.ItemCount) 件，英雄 $($parsed.HeroCount) 条。"
    if ($parsed.InferredLevelItemCount -gt 0 -or $parsed.LevelZeroItemCount -gt 0) {
        Write-Host "推断等级 $($parsed.InferredLevelItemCount) 件，等级仍未知 $($parsed.LevelZeroItemCount) 件。"
    }
    Write-Host $destination
} catch {
    [Console]::Error.WriteLine($_.Exception.GetBaseException().Message)
    exit 1
}
