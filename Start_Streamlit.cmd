@echo off
cd /d "%~dp0"
if defined PANTRY_PYTHON (
    "%PANTRY_PYTHON%" -m streamlit run streamlit_app.py --server.address 127.0.0.1 --server.port 8501 --browser.gatherUsageStats false
    goto done
)
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -m streamlit run streamlit_app.py --server.address 127.0.0.1 --server.port 8501 --browser.gatherUsageStats false
    goto done
)
py -3.12 -m streamlit run streamlit_app.py --server.address 127.0.0.1 --server.port 8501 --browser.gatherUsageStats false
:done
if errorlevel 1 (
    echo Install the project dependencies with: python -m pip install -r requirements.txt
    pause
    exit /b 1
)
