@echo off
rem Start Hermes with its settings and secrets kept inside this folder (hermes\home).
set "HERMES_HOME=%~dp0home"
"%~dp0.venv\Scripts\hermes.exe" %*
