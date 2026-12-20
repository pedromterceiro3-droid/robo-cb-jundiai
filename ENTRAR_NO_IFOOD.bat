@echo off
title Login do iFood para o robo
cd /d "%USERPROFILE%\actions-runner\_work\robo-cb-jundiai\robo-cb-jundiai"
if not exist login_ifood.py (
  echo Nao achei os arquivos do robo. Rode a automacao "Local" no GitHub uma vez e tente de novo.
  pause
  exit /b
)
python -m pip install -q playwright
python login_ifood.py
