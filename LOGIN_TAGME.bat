@echo off
title Login da Tagme para o robo
cd /d "%USERPROFILE%\actions-runner\_work\robo-cb-jundiai\robo-cb-jundiai"
if not exist login_tagme.py (
  echo Nao achei os arquivos do robo. Rode a automacao "Local" no GitHub uma vez e tente de novo.
  pause
  exit /b
)
python login_tagme.py
echo.
pause
