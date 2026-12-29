@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo ============================================================
echo   AutoForm Web Dashboard
echo   Mo trinh duyet tai: http://127.0.0.1:8000
echo   Giu cua so nay mo trong khi su dung. Nhan Ctrl+C de tat.
echo ============================================================
echo.

python -c "import fastapi, uvicorn" >nul 2>&1
if errorlevel 1 (
  echo [Thong bao] Chua cai thu vien web. Dang cai dat fastapi, uvicorn, python-multipart...
  python -m pip install -r requirements_web.txt
  if errorlevel 1 (
    echo [Loi] Cai dat that bai. Kiem tra ket noi mang hoac moi truong Python.
    pause
    exit /b 1
  )
)

python web_app.py
pause
