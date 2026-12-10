@echo off
rem Builds USB_Power_Checker.exe as a single self-contained file (no .NET install needed on the target PC).
rem Requires the .NET 8 SDK on the build machine: https://dotnet.microsoft.com/download/dotnet/8.0
cd /d "%~dp0"
dotnet publish -c Release -r win-x64 -o "%~dp0dist"
if errorlevel 1 (
  echo.
  echo BUILD FAILED
  exit /b 1
)
echo.
echo Done: %~dp0dist\USB_Power_Checker.exe
