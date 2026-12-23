"""Rodada do NOTEBOOK da loja (automação "Local", runner próprio).

Só faz o que a nuvem não alcança: lê a Tagme (bloqueada para a nuvem) e grava o retrato
criptografado local.enc, que a automação sobe para o ramo "local". Não responde o Telegram
(quem responde é o robô principal na nuvem), então não briga com ele.
"""
from __future__ import annotations

import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

PASTA = Path(__file__).resolve().parent
GUARDA = Path(os.path.expanduser("~")) / "robo_local"   # fica no notebook entre uma rodada e outra
GUARDA.mkdir(exist_ok=True)
os.environ.setdefault("ROBO_DIAG", str(Path(os.path.expanduser("~")) / "Downloads" / "robo_diagnostico"))


def carregar_env():
    """Lê o segredo ROBO_ENV direto para a memória (não grava as senhas em disco)."""
    for linha in (os.getenv("ROBO_ENV") or "").replace("\r", "").splitlines():
        linha = linha.strip()
        if not linha or linha.startswith("#") or "=" not in linha:
            continue
        k, v = linha.split("=", 1)
        v = v.strip().strip('"').strip("'")
        if not os.environ.get(k.strip()):  # segredo separado no GitHub (se houver) tem prioridade
            os.environ[k.strip()] = v


def copiar_vigia():
    """23/12: mantém atualizada a cópia do vigia (o Agendador de Tarefas do Windows roda a de robo_local)."""
    try:
        import shutil
        o, d = PASTA / "vigia_notebook.py", GUARDA / "vigia_notebook.py"
        if o.exists() and (not d.exists() or o.read_bytes() != d.read_bytes()):
            shutil.copyfile(o, d)
    except Exception as e:
        print(f"vigia não copiado: {e}")


def main():
    copiar_vigia()
    carregar_env()
    import tomllib

    import tagme_local as TL
    from tagme import Tagme

    saida = Path(sys.argv[1]) if len(sys.argv) > 1 else PASTA / TL.ARQ
    cfg = tomllib.loads((PASTA / "config.toml").read_text(encoding="utf-8-sig")).get("tagme", {}) or {}
    hoje = (datetime.now(timezone.utc) - timedelta(hours=3)).date()
    anterior = None
    copia = GUARDA / TL.ARQ
    if copia.exists():
        try:
            anterior = TL.decifrar(copia.read_bytes())
        except Exception:
            anterior = None
    if not (os.getenv("TAGME_EMAIL") and os.getenv("TAGME_SENHA")):
        ret = {"gerado": datetime.now(timezone.utc).isoformat(), "erro": "faltam TAGME_EMAIL/TAGME_SENHA"}
    else:
        tg = Tagme(os.environ["TAGME_EMAIL"].strip(), os.environ["TAGME_SENHA"],
                   str(cfg.get("venue_id", "1f1a2df6-d738-6510-844a-461e7b222271")),
                   arquivo_sessao=str(GUARDA / "sessao_tagme.json"))
        try:
            ret = TL.montar_retrato(tg, anterior, hoje)
            print(f"Tagme ok: fila {len(ret['fila'])}, dias {sorted(ret['reservas'])}")
        except Exception as e:
            print(f"Tagme falhou: {e}")
            ret = {"gerado": datetime.now(timezone.utc).isoformat(), "erro": str(e)[:300]}
    try:  # ar-condicionado: nunca atrapalha a Tagme
        import ac_local
        ret["ac"] = ac_local.rodada_notebook(GUARDA)
    except Exception as e:
        print(f"AC falhou: {e}")
        ret["ac"] = {"gerado": datetime.now(timezone.utc).isoformat(), "unidades": [], "erro": str(e)[:200]}
    try:  # iFood (portal do parceiro): nunca atrapalha a Tagme nem o ar
        import ifood_local
        ret["ifood"] = ifood_local.rodada_notebook(GUARDA)
    except Exception as e:
        print(f"iFood falhou: {e}")
        ret["ifood"] = {"gerado": datetime.now(timezone.utc).isoformat(), "lojas": {}, "erro": str(e)[:200]}
    b = TL.cifrar(ret)
    saida.write_bytes(b)
    copia.write_bytes(b)


if __name__ == "__main__":
    main()
