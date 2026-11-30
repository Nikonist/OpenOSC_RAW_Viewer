@echo off
rem OpenOSC RAW Viewer v1.0 - made by Nikonist - 2026-11-30
rem Run the viewer from source (needs Python + numpy + matplotlib). Drag a .RAW onto this file, or double-click.
cd /d "%~dp0"
if "%~1"=="" (pythonw osc_raw_viewer.py) else (pythonw osc_raw_viewer.py "%~1")
