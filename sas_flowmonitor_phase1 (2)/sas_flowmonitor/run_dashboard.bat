@echo off
cd /d "%~dp0"
where py >nul 2>nul
if not errorlevel 1 (set "PY=py -3") else (set "PY=python")
%PY% --version || (echo Python not found. Install from python.org and tick "Add Python to PATH". & pause & exit /b 1)
if not exist .venv (%PY% -m venv .venv || (echo venv failed & pause & exit /b 1))
call .venv\Scripts\activate.bat
python -m pip install -r requirements.txt || (echo pip install failed & pause & exit /b 1)
python -m streamlit run app.py
pause
