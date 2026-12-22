@echo off
rem Offline Battles launcher. Keep this file and the offhangar_launcher folder in the game folder.
rem "start" returns at once, so an update can replace this file while the window is open.
start "" powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -STA -File "%~dp0offhangar_launcher\launcher.ps1"
