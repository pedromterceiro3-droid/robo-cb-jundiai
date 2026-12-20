@echo off
title Login do iFood para o robo
echo ============================================================
echo  Entrada no iFood para o robo
echo  Vai abrir o Edge (janela separada, so do robo).
echo  Entre normalmente: e-mail, senha, "clique e segure" e o codigo.
echo  Quando aparecer o portal com as lojas, FECHE a janela do Edge.
echo ============================================================
if not exist "%USERPROFILE%\robo_local\ifood_perfil" mkdir "%USERPROFILE%\robo_local\ifood_perfil"
echo em uso> "%USERPROFILE%\robo_local\ifood_login_em_uso"
start "" /wait msedge --user-data-dir="%USERPROFILE%\robo_local\ifood_perfil" --no-first-run --new-window https://portal.ifood.com.br/home
del "%USERPROFILE%\robo_local\ifood_login_em_uso" 2>nul
echo.
echo Pronto! Se voce entrou no portal, o robo ja pode usar o acesso.
pause
