param([string]$Python = 'python')
$ErrorActionPreference = 'Stop'
Push-Location -LiteralPath $PSScriptRoot
try {
    $version = & $Python -c "from recall import __version__; print(__version__)"
    if ($LASTEXITCODE -ne 0) { throw '无法读取版本号' }
    $releaseDirectory = Join-Path $PSScriptRoot "dist-v$version"
    & $Python -m PyInstaller --noconfirm --distpath $releaseDirectory '好友召回助手.spec'
    if ($LASTEXITCODE -ne 0) { throw '打包失败' }
    Copy-Item -LiteralPath '使用说明.md','简明使用说明.txt' -Destination (Join-Path $releaseDirectory '好友召回助手')
} finally {
    Pop-Location
}
