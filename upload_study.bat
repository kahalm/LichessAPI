@echo off
if "%~1"=="" (
    echo Bitte eine PGN-Datei auf diese Datei ziehen.
    pause
    exit /b 1
)
python "%~dp0upload_study.py" "%~1"
pause
