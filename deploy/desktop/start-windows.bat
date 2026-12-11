@echo off
rem Start the lightweight server on Windows. Settings come from w2s.env in the project folder.
cd /d "%~dp0\..\.."
if exist w2s.env (
  for /f "usebackq eol=# tokens=1,* delims==" %%a in ("w2s.env") do set "%%a=%%b"
)
set "PY=py"
if exist ".venv\Scripts\python.exe" set "PY=.venv\Scripts\python.exe"
"%PY%" -m watchlist2streaming.web %*
