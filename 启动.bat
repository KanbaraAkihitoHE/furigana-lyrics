@echo off
chcp 65001 >nul
cd /d "%~dp0"
set "PYW=C:\Users\Admin\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\pythonw.exe"
set "PY=C:\Users\Admin\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\python\python.exe"
if not exist "%PY%" set "PY=python"
if not exist "%PYW%" set "PYW="

rem ---- 拖入 txt 或文件夹：直接转换（AI 开着） ----
if not "%~1"=="" (
    "%PY%" "%~dp0furigana_lyrics.py" -i "%~1" --pdf --ai
    echo.
    pause
    exit /b
)

rem ---- 无参数：打开图形界面 ----
if defined PYW (
    start "" "%PYW%" "%~dp0launcher.pyw"
) else (
    "%PY%" "%~dp0launcher.pyw"
)