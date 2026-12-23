@echo off
REM Robo da loja: liga o executor do GitHub. Se ja houver um aberto, nao abre outro.
if not "%~1"=="min" start "Robo da loja" /min "%~f0" min & exit /b
title Robo da loja - NAO FECHE esta janela (pode deixar minimizada)
cd /d "%USERPROFILE%\actions-runner"
:inicio
tasklist | find /i "Runner.Listener.exe" >nul && (
  echo O robo ja esta aberto em outra janela. Esta vai fechar.
  timeout /t 8 /nobreak >nul
  exit
)
echo %date% %time% - ligando o robo da loja...
call run.cmd
echo O robo parou. Religando em 30 segundos...
timeout /t 30 /nobreak >nul
goto inicio
