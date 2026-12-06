"""LOGIN_TAGME: entrada na Tagme feita UMA vez por uma pessoa no notebook da loja.

A Tagme passou a pedir o código do aplicativo autenticador. O robô não tem o celular, então:
você roda isto, digita e-mail, senha e o código de 6 dígitos; a Tagme "lembra este dispositivo"
e o robô passa a entrar sozinho (renovando o acesso) até a Tagme pedir o código de novo.
A senha é digitada aqui e NÃO é gravada; fica guardado só o acesso (token) na pasta robo_local.
"""
import getpass
import logging
import os
import sys
import tomllib
from pathlib import Path

logging.basicConfig(level=logging.INFO, format="%(message)s")
PASTA = Path(__file__).resolve().parent
GUARDA = Path(os.path.expanduser("~")) / "robo_local"
GUARDA.mkdir(exist_ok=True)
os.environ.setdefault("ROBO_DIAG", str(Path(os.path.expanduser("~")) / "Downloads" / "robo_diagnostico"))

from tagme import Tagme  # noqa: E402


def main():
    print("=" * 60)
    print(" Entrada na Tagme para o robô (use o MESMO e-mail do segredo TAGME_EMAIL)")
    print("=" * 60)
    email = input("E-mail da Tagme: ").strip()
    senha = getpass.getpass("Senha da Tagme (não aparece ao digitar): ")
    cfg = tomllib.loads((PASTA / "config.toml").read_text(encoding="utf-8-sig")).get("tagme", {}) or {}
    tg = Tagme(email, senha, str(cfg.get("venue_id", "1f1a2df6-d738-6510-844a-461e7b222271")),
               arquivo_sessao=str(GUARDA / "sessao_tagme.json"), pedir_codigo=input)
    tg.falhas, tg.pausa_ate, tg.ultimo_erro, tg.token, tg.refresh = 0, 0.0, "", None, None
    try:
        tg.login()
        fila = tg.fila()
    except Exception as e:
        print(f"\nNão deu certo: {e}")
        print("Se apareceu algo diferente do esperado, avise o Claude: a tela ficou salva em Downloads\\robo_diagnostico.")
        return 1
    print(f"\nPronto! A Tagme aceitou. Fila de espera agora: {len(fila)} grupo(s).")
    print("O robô do notebook já pode usar este acesso. Pode fechar esta janela.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
