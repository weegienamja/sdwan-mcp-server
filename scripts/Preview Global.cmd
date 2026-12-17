@echo off
setlocal
title WANCairn - Offline preview
echo Fictional data only. Open http://127.0.0.1:8765 when the server is ready. Press Ctrl+C to stop.
"%~dp0python\python.exe" -B -X utf8 -m cisco_vmanage_mcp.webapp --demo %*
if errorlevel 1 pause
