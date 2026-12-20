"""ENTRAR_NO_IFOOD: login no Portal do Parceiro feito por uma PESSOA no navegador do robô (notebook da loja).

Abre o Edge com o perfil do robô (pasta robo_local\\ifood_perfil). Você entra normalmente: e-mail, senha,
"clique e segure" e o código do e-mail, se pedirem. Quando a tela do portal aparecer, o robô guarda o
acesso e fecha a janela sozinho. A senha não é gravada pelo robô.
"""
import os
import sys
import time
from pathlib import Path

PASTA = Path(__file__).resolve().parent
sys.path.insert(0, str(PASTA))
GUARDA = Path(os.path.expanduser("~")) / "robo_local"
GUARDA.mkdir(exist_ok=True)


def main():
    import ifood_local as IF
    from playwright.sync_api import sync_playwright
    marca = GUARDA / "ifood_login_em_uso"
    marca.write_text(str(time.time()))
    print("=" * 60)
    print(" Entrada no iFood (Portal do Parceiro) para o robô")
    print(" Vai abrir uma janela do Edge. Entre normalmente: e-mail, senha,")
    print(" 'clique e segure' e o código do e-mail, se o iFood pedir.")
    print(" Quando aparecer o portal, esta janela fecha sozinha.")
    print("=" * 60)
    try:
        with sync_playwright() as pw:
            ctx = IF.abrir(pw, GUARDA, visivel=True)
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto(IF.PORTAL + "/home", wait_until="domcontentloaded", timeout=60000)
            fim = time.time() + 15 * 60
            while time.time() < fim:
                page.wait_for_timeout(2000)
                url = page.url
                if url.startswith(IF.PORTAL) and "/login" not in url and "/sso/" not in url:
                    t = IF._texto(page)
                    if any(k in t for k in ("Escolha a loja", "Pedidos", "Configurações", "Início")):
                        page.wait_for_timeout(3000)
                        print("\nPronto! O iFood aceitou. O robô já pode usar este acesso.")
                        ctx.close()
                        return 0
            print("\nPassaram 15 minutos sem terminar o login. Rode de novo quando puder.")
            ctx.close()
            return 1
    finally:
        marca.unlink(missing_ok=True)


if __name__ == "__main__":
    import traceback
    try:
        cod = main()
    except BaseException:
        erro = traceback.format_exc()
        print("\nERRO:\n" + erro)
        if "Executable doesn't exist" in erro or "msedge" in erro:
            print("Não achei o Microsoft Edge. Avise o Claude.")
        if "is already in use" in erro or "user data directory is already" in erro.lower():
            print("O robô está usando o navegador agora. Espere 1 minuto e rode de novo.")
        cod = 1
    input("\nAperte Enter para fechar...")
    sys.exit(cod)
