@echo off
REM ============================================================
REM 打包翻译工具后端为 PyInstaller 可执行程序（Windows）
REM 产物：backend-dist\translator-backend\
REM   translator-backend.exe  —— 由 Electron 客户端 spawn（--port 0）
REM   data\                   —— 词典数据（含预构建的索引库 data\cache\dict_index.sqlite）
REM   frontend\dist\          —— 前端静态资源（后端托管）
REM   config.yaml             —— 配置（可在外层同级放置副本覆盖内置）
REM 前置：已执行 uv sync；已构建前端（cd frontend ^&^& npm run build）
REM ============================================================
setlocal
cd /d %~dp0\..

echo [1/4] 构建前端...
pushd frontend
call npm run build || goto :err
popd

echo [2/4] 安装 PyInstaller...
uv pip install pyinstaller || goto :err

echo [3/4] 预构建词典索引（随包携带，客户端首次启动免构建）...
uv run python backend\scripts\build_dict_index.py --force || goto :err

echo [4/4] PyInstaller 打包...
uv run python -m PyInstaller packaging\translator-backend.spec --noconfirm --clean ^
  --distpath backend-dist --workpath build\pyinstaller || goto :err

echo.
echo 完成：backend-dist\translator-backend\translator-backend.exe
exit /b 0

:err
echo 构建失败。
exit /b 1
