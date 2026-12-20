@echo off
chcp 65001 >nul
cd /d "%~dp0"
".\mediahub.exe" download
pause
