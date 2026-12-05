# ============================================================
# 打包翻译工具后端为 PyInstaller 可执行程序（Windows）
# 产物：backend-dist\translator-backend\
#   translator-backend.exe  —— 由 Electron 客户端 spawn（--port 0）
#   data\                   —— 词典数据（含预构建的索引库 data\cache\dict_index.sqlite）
#   frontend\dist\          —— 前端静态资源（后端托管）
#   config.yaml             —— 配置（可在外层同级放置副本覆盖内置）
# 前置：已执行 uv sync；已构建前端（cd frontend; npm run build）
# ============================================================

$ErrorActionPreference = "Stop"
Set-Location -Path (Join-Path $PSScriptRoot "..")

try {
    Write-Host "[1/4] 构建前端..."
    Push-Location -Path "frontend"
    try {
        & npm run build
        if ($LASTEXITCODE -ne 0) { throw "npm run build 失败，退出码: $LASTEXITCODE" }
    } finally {
        Pop-Location
    }

    Write-Host "[2/4] 安装 PyInstaller..."
    & uv pip install pyinstaller
    if ($LASTEXITCODE -ne 0) { throw "uv pip install pyinstaller 失败，退出码: $LASTEXITCODE" }

    Write-Host "[3/4] 预构建词典索引（随包携带，客户端首次启动免构建）..."
    & uv run python backend\scripts\build_dict_index.py --force
    if ($LASTEXITCODE -ne 0) { throw "预构建词典索引失败，退出码: $LASTEXITCODE" }

    Write-Host "[4/4] PyInstaller 打包..."
    & uv run python -m PyInstaller packaging\translator-backend.spec --noconfirm --clean --distpath backend-dist
    if ($LASTEXITCODE -ne 0) { throw "PyInstaller 打包失败，退出码: $LASTEXITCODE" }

    Write-Host ""
    Write-Host "完成：backend-dist\translator-backend\translator-backend.exe"
} catch {
    Write-Error "构建失败：$_"
    exit 1
}