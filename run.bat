@echo off
chcp 65001 >nul
cd /d "%~dp0"
set "PYTHONUTF8=1"
set "PY="

if defined QUANT_PY (
    set "PY=%QUANT_PY%"
    goto run
)

rem 1) 用户级 Python 3.12
if exist "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" (
    "%LOCALAPPDATA%\Programs\Python\Python312\python.exe" -c "import PyQt5" >nul 2>&1
    if not errorlevel 1 set "PY=%LOCALAPPDATA%\Programs\Python\Python312\python.exe"
)
if defined PY goto run

rem 2) 当前用户的 Anaconda
if exist "%USERPROFILE%\anaconda3\python.exe" (
    "%USERPROFILE%\anaconda3\python.exe" -c "import PyQt5" >nul 2>&1
    if not errorlevel 1 set "PY=%USERPROFILE%\anaconda3\python.exe"
)
if defined PY goto run

rem 3) PATH 里的 python
for /f "delims=" %%P in ('where python.exe 2^>nul') do (
    if not defined PY (
        "%%~fP" -c "import PyQt5" >nul 2>&1
        if not errorlevel 1 set "PY=%%~fP"
    )
)
if defined PY goto run

echo.
echo  [x] 未找到带 PyQt5 的 Python 解释器
echo      请先安装依赖：pip install -r requirements.txt
echo      或设置环境变量 QUANT_PY 指向你的 python.exe
echo.
pause
exit /b 1

:run
echo  启动 QUANT 个人量化终端 ... (Py: %PY%)
"%PY%" main.py
if errorlevel 1 (
    echo.
    echo  [x] 程序异常退出，详情见 logs\ 目录
    pause
)
