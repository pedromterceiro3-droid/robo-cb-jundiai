@echo off
title Instalar o vigia do robo
set "GUARDA=%USERPROFILE%\robo_local"
set "ORIGEM=https://raw.githubusercontent.com/pedromterceiro3-droid/robo-cb-jundiai/main"
if not exist "%USERPROFILE%\actions-runner\run.cmd" (
  echo Este notebook nao tem o robo instalado em %USERPROFILE%\actions-runner
  pause
  exit /b 1
)
if not exist "%GUARDA%" mkdir "%GUARDA%"
echo 1/5 Baixando os arquivos do vigia...
curl -fsSL -o "%GUARDA%\vigia_notebook.py" "%ORIGEM%/vigia_notebook.py" || goto erro
curl -fsSL -o "%GUARDA%\ROBO_LOJA.bat" "%ORIGEM%/ROBO_LOJA.bat" || goto erro
echo 2/5 Instalando o que falta no Python...
python -m pip install -q --disable-pip-version-check psutil || goto erro
set "PYW="
for /f "delims=" %%P in ('python -c "import sys,os;print(os.path.join(os.path.dirname(sys.executable),'pythonw.exe'))"') do set "PYW=%%P"
if not exist "%PYW%" goto erro
echo 3/5 Protegendo a janela contra clique (clique nao congela mais o robo)...
reg add "HKCU\Console" /v QuickEdit /t REG_DWORD /d 0 /f >nul
echo 4/5 Agendando a conferencia a cada 5 minutos...
schtasks /create /tn "Vigia do robo da loja" /sc minute /mo 5 /tr "\"%PYW%\" \"%GUARDA%\vigia_notebook.py\"" /f || goto erro
echo 5/5 Conferindo...
echo.
python "%GUARDA%\vigia_notebook.py" --teste || goto erro
echo.
echo PRONTO! O vigia esta ligado neste notebook.
echo Se o robo estiver parado, ele reabre sozinho em ate 5 minutos.
echo.
pause
exit /b 0
:erro
echo.
echo NAO TERMINOU. Tire uma foto desta janela e mande para o Claude.
pause
exit /b 1
