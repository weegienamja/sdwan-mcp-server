@echo off
setlocal
title WANCairn - Global infrastructure
if not defined DEMARC_FABRICS_FILE (
    echo Set DEMARC_FABRICS_FILE to your private profile. See GLOBAL.md.
    echo For a fictional network, open Preview Global.cmd instead.
    pause
    exit /b 1
)
echo Open http://127.0.0.1:8765 when the server is ready. Press Ctrl+C to stop.
"%~dp0python\python.exe" -B -X utf8 -m cisco_vmanage_mcp.webapp %*
if errorlevel 1 pause
