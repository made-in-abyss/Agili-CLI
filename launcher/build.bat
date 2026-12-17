@echo off
setlocal
cd /d "%~dp0"
if not exist "..\dist" mkdir "..\dist"
g++ -O2 -s -std=c++17 -municode -static -static-libgcc -static-libstdc++ agili_launcher.cpp -o ..\dist\agili-cli.exe -lwinhttp -lshell32
if %ERRORLEVEL% neq 0 (
    echo Build failed!
    exit /b %ERRORLEVEL%
)
echo Built ..\dist\agili-cli.exe successfully.
