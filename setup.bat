@echo off
setlocal
cd /d "%~dp0"
set "PYTHON=.venv\Scripts\python.exe"
if not exist "%PYTHON%" (
    py -3.12 -m venv .venv
    if errorlevel 1 exit /b 1
)

"%PYTHON%" -m pip --version >nul 2>&1
if errorlevel 1 (
    "%PYTHON%" -m ensurepip --upgrade
    if errorlevel 1 exit /b 1
)
"%PYTHON%" -m pip install -r requirements.txt
if errorlevel 1 exit /b %errorlevel%

rem OpenCV headless is shared by ok-script and the OCR engine.
"%PYTHON%" -m pip install --no-deps rapidocr-onnxruntime==1.4.4
exit /b %errorlevel%
