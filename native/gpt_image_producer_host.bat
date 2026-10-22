@echo off
rem Chrome Native Messaging entry: forwards stdio to src\native_host.py (opens the window only).
"%USERPROFILE%\venvs\GPT image auto producer\Scripts\python.exe" "%~dp0..\src\native_host.py" %*
