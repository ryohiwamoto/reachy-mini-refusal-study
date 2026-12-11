@echo off
setlocal DisableDelayedExpansion
rem Keep both Windows launcher generations from installing a runtime.
set "PYTHON_MANAGER_AUTOMATIC_INSTALL=false"
set "PYLAUNCHER_ALLOW_INSTALL="
set "PYLAUNCHER_ALWAYS_INSTALL="
set "PYLAUNCHER_DRYRUN="
cd /d "%~dp0"
if errorlevel 1 goto directory_error

py -3 -X utf8 -c "import sys, sqlite3; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>&1
if not errorlevel 1 goto run_py

python -X utf8 -c "import sys, sqlite3; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>&1
if not errorlevel 1 goto run_python

if not defined LOCALAPPDATA goto missing_python
if not exist "%LOCALAPPDATA%\Reachy Mini Control\.venv\Scripts\python.exe" goto missing_python
"%LOCALAPPDATA%\Reachy Mini Control\.venv\Scripts\python.exe" -X utf8 -c "import sys, sqlite3; sys.exit(0 if sys.version_info >= (3, 11) else 1)" >nul 2>&1
if not errorlevel 1 goto run_control
goto missing_python

:run_py
py -3 -X utf8 main.py survey desktop %*
set "SURVEY_EXIT=%ERRORLEVEL%"
goto finished

:run_python
python -X utf8 main.py survey desktop %*
set "SURVEY_EXIT=%ERRORLEVEL%"
goto finished

:run_control
"%LOCALAPPDATA%\Reachy Mini Control\.venv\Scripts\python.exe" -X utf8 main.py survey desktop %*
set "SURVEY_EXIT=%ERRORLEVEL%"
goto finished

:missing_python
echo Python 3.11 or newer with sqlite3 is required to start the survey.
echo Please install Python from https://www.python.org/downloads/windows/
echo Then run Start-Survey.cmd again. This launcher does not install anything.
set "SURVEY_EXIT=1"
goto finished

:directory_error
echo Could not open the survey folder. Keep this launcher beside main.py.
set "SURVEY_EXIT=1"

:finished
if "%SURVEY_EXIT%"=="0" exit /b 0
echo.
echo Survey startup or execution failed. Exit code: %SURVEY_EXIT%
pause
exit /b %SURVEY_EXIT%
