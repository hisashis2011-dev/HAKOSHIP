@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo === Mitsumori (estimate) - local app ===
python -m pip install -q -r requirements.txt || goto :err
REM first time only: add "--demo" to create a sample project  (start.bat --demo)
echo.
echo Open http://127.0.0.1:8765 in your browser.  Close this window to stop.
start "" http://127.0.0.1:8765
python -m mitsumori %*
echo.
echo *** The server stopped. Read the error above. ***
pause
exit /b
:err
echo.
echo *** An error occurred. Copy the message above and send it. ***
pause
