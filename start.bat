@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo [1/3] 启动 MongoDB 容器...
docker compose up -d
if errorlevel 1 (
  echo 警告: Docker 未运行或启动失败，请先打开 Docker Desktop 后重试。
)

echo [2/3] 激活 Python 环境...
if not exist ".venv\Scripts\python.exe" (
  echo 未找到 .venv，正在创建并安装依赖...
  python -m venv .venv
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt
)

echo [3/3] 启动后端（监听 0.0.0.0:8000，局域网内可访问）...
echo 本机访问:   http://localhost:8000
for /f "tokens=2 delims=:" %%a in ('ipconfig ^| findstr /c:"IPv4"') do (
  echo 局域网访问: http://%%a:8000
)
".venv\Scripts\python.exe" -m uvicorn backend.app.main:app --host 0.0.0.0 --port 8000
