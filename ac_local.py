"""Ar-condicionado (central LG AC Smart 5) pelo notebook da loja.

A central só existe na rede da loja, e o robô principal roda na nuvem. Então:
  • NOTEBOOK (automação "Local", a cada ~1 min): lê os pedidos de ligar/desligar que o robô deixou
    no ramo "pedidos", executa na central, lê como estão os aparelhos e põe tudo no retrato local.enc.
  • NUVEM (robô): mostra a imagem, avisa erros, agenda desligamentos e grava os pedidos.
Os pedidos vão cifrados. Pedido com mais de 10 minutos NÃO é executado (o notebook pode ter ficado
desligado; não faz sentido ligar/desligar algo horas depois do que foi pedido).
"""
from __future__ import annotations

import base64
import json
import os
import secrets
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import httpx

RAMO_PED = "pedidos"
ARQ_PED = "pedidos.enc"
VALIDADE_PEDIDO_MIN = 15


def _repo() -> str:
    return os.getenv("GITHUB_REPOSITORY") or "pedromterceiro3-droid/robo-cb-jundiai"


def _api(metodo: str, caminho: str, **kw):
    tok = os.getenv("GITHUB_TOKEN") or os.getenv("GH_TOKEN")
    if not tok:
        raise RuntimeError("sem GITHUB_TOKEN para falar com o GitHub")
    h = {"Authorization": f"Bearer {tok}", "Accept": "application/vnd.github+json"}
    h.update(kw.pop("headers", {}))
    return httpx.request(metodo, f"https://api.github.com/repos/{_repo()}{caminho}", headers=h, timeout=30, **kw)


def cifrar_pedidos(d: dict) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from tagme_local import _chave
    n = secrets.token_bytes(12)
    return b"PED1" + n + AESGCM(_chave()).encrypt(n, json.dumps(d, ensure_ascii=False).encode(), b"ped1")


def decifrar_pedidos(b: bytes) -> dict:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from tagme_local import _chave
    if not b.startswith(b"PED1"):
        raise RuntimeError("arquivo de pedidos inválido")
    return json.loads(AESGCM(_chave()).decrypt(b[4:16], b[16:], b"ped1").decode("utf-8"))


def _url_git(tok):
    return f"https://x-access-token:{tok}@github.com/{_repo()}.git"


def _pedidos_via_git() -> list[dict]:
    """Notebook: lê o arquivo de pedidos com o próprio git (a API do GitHub às vezes devolveu o arquivo
    estragado no notebook da loja)."""
    import subprocess
    import tempfile
    tok = os.getenv("GITHUB_TOKEN") or os.getenv("GH_TOKEN")
    if not tok:
        raise RuntimeError("sem GITHUB_TOKEN")
    pasta = Path(tempfile.gettempdir()) / "robo_pedidos_git"
    if not (pasta / "HEAD").exists():
        pasta.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", "-q", "--bare", str(pasta)], check=True, capture_output=True)
    import time as _t
    for trava in list(pasta.glob("*.lock")) + list(pasta.glob("refs/**/*.lock")):  # 21/12: trava velha de um
        try:                                                                      # processo interrompido
            if _t.time() - trava.stat().st_mtime > 180:
                trava.unlink()
        except Exception:
            pass
    url = _url_git(tok)
    r = subprocess.run(["git", "-C", str(pasta), "fetch", "-q", "--depth", "1", url, RAMO_PED],
                       capture_output=True, timeout=60)
    if r.returncode != 0:
        erro = r.stderr.decode("utf-8", "replace")
        if "couldn't find remote ref" in erro:
            return []
        erro = erro.replace(tok, "***")
        raise RuntimeError(f"git fetch falhou: {erro[:200]}")
    r = subprocess.run(["git", "-C", str(pasta), "show", f"FETCH_HEAD:{ARQ_PED}"], capture_output=True, timeout=30)
    if r.returncode != 0:
        return []
    return decifrar_pedidos(r.stdout).get("pedidos", [])


def ler_pedidos_notebook() -> list[dict]:
    try:
        return _pedidos_via_git()
    except Exception as e:
        _diario(f"git: {str(e)[:150]} — tentando pela API")
        return baixar_pedidos()[0]


def baixar_pedidos() -> tuple[list[dict], str | None]:
    """(pedidos, sha do arquivo). Ramo/arquivo ainda não existe = nenhum pedido."""
    r = _api("GET", f"/contents/{ARQ_PED}", params={"ref": RAMO_PED})
    if r.status_code == 404:
        return [], None
    r.raise_for_status()
    j = r.json()
    sha = j.get("sha")
    bruto = base64.b64decode(j.get("content") or "")
    if not bruto.startswith(b"PED1"):
        # às vezes a API não manda o conteúdo junto: pede o arquivo "cru"
        r2 = _api("GET", f"/contents/{ARQ_PED}", params={"ref": RAMO_PED},
                  headers={"Accept": "application/vnd.github.raw"})
        if r2.status_code == 200:
            bruto = r2.content
    if not bruto.startswith(b"PED1"):
        raise RuntimeError(f"arquivo de pedidos inválido (tamanho {len(bruto)}, "
                           f"encoding {j.get('encoding')}, início {bruto[:6]!r})")
    return decifrar_pedidos(bruto).get("pedidos", []), sha


def _sha_pedidos() -> str | None:
    r = _api("GET", f"/contents/{ARQ_PED}", params={"ref": RAMO_PED})
    return r.json().get("sha") if r.status_code == 200 else None


def _garantir_ramo():
    r = _api("GET", f"/git/ref/heads/{RAMO_PED}")
    if r.status_code == 200:
        return
    base = _api("GET", "/git/ref/heads/main")
    base.raise_for_status()
    _api("POST", "/git/refs", json={"ref": f"refs/heads/{RAMO_PED}",
                                     "sha": base.json()["object"]["sha"]}).raise_for_status()


def novo_pedido(ligar: bool, unidades: list[dict], origem: str, temp: float | None = None,
                vent: str | None = None) -> dict:
    """Grava um pedido (nuvem). unidades: [{"id","nome","lp_oper","lp_alvo"}]. temp = mudar o ajuste
    (aí "ligar" é ignorado). vent = velocidade do ventilador ("MAX" ou o nome da central); pode ir junto
    com temp. Devolve o pedido."""
    p = {"id": uuid.uuid4().hex[:12], "ts": datetime.now(timezone.utc).isoformat(), "ligar": bool(ligar),
         "alvos": [{"id": u["id"], "nome": u["nome"], "lp": u.get("lp_oper"), "lp_alvo": u.get("lp_alvo"),
                    "lp_vent": u.get("lp_vent")}
                   for u in unidades],
         "origem": origem}
    if temp is not None:
        p["temp"] = float(temp)
    if vent:
        p["vent"] = str(vent).upper()
    return gravar_pedido(p)


def novo_pedido_tipo(tipo: str, dados: dict, origem: str) -> dict:
    """Pedido de outro módulo do notebook (ex.: tipo "ifood"). O ar ignora pedidos com "tipo"."""
    p = {"id": uuid.uuid4().hex[:12], "ts": datetime.now(timezone.utc).isoformat(), "tipo": tipo,
         "origem": origem, **dados}
    return gravar_pedido(p)


def gravar_pedido(p: dict) -> dict:
    """Acrescenta o pedido ao arquivo cifrado do ramo "pedidos" (com novas tentativas se o GitHub falhar)."""
    for tentativa in range(6):
        if tentativa:
            time.sleep(min(2 * tentativa, 8))
        try:
            _garantir_ramo()
        except Exception as e:  # GitHub instável (500/502/503): tenta de novo
            print(f"AC: GitHub instável ao preparar o pedido ({e}); tentando de novo")
            continue
        try:
            lista, sha = baixar_pedidos()
        except Exception as e:
            # arquivo estragado/ilegível: os pedidos antigos já passaram da validade; começa um arquivo novo
            print(f"AC: pedidos ilegíveis ({e}); recomeçando o arquivo")
            lista, sha = [], _sha_pedidos()
        agora = time.time()
        lista = [x for x in lista if agora - datetime.fromisoformat(x["ts"]).timestamp() < 3600][-30:]
        lista.append(p)
        corpo = {"message": "pedido ar", "branch": RAMO_PED,
                 "content": base64.b64encode(cifrar_pedidos({"pedidos": lista})).decode()}
        if sha:
            corpo["sha"] = sha
        try:
            r = _api("PUT", f"/contents/{ARQ_PED}", json=corpo)
        except Exception as e:
            print(f"AC: falha de conexão com o GitHub ({e}); tentando de novo")
            continue
        if r.status_code in (200, 201):
            return p
        if r.status_code in (409, 422) or r.status_code >= 500:
            # 409/422: outro pedido gravou ao mesmo tempo · 5xx: instabilidade do GitHub → tenta de novo
            print(f"AC: GitHub respondeu {r.status_code} ao gravar o pedido; tentativa {tentativa + 1}")
            continue
        r.raise_for_status()
    raise RuntimeError("o GitHub está instável agora (não aceitou gravar o pedido depois de 6 tentativas)")


# ------------------------------------------------------------------ notebook
def _diario(txt: str):
    """Últimas ~300 linhas do que o ar fez, em Downloads\\robo_diagnostico\\ar_diario.txt (sem senhas)."""
    try:
        d = Path(os.path.expanduser("~")) / "Downloads" / "robo_diagnostico"
        d.mkdir(parents=True, exist_ok=True)
        f = d / "ar_diario.txt"
        linhas = f.read_text(encoding="utf-8").splitlines()[-300:] if f.exists() else []
        linhas.append(f"{datetime.now().strftime('%d/%m %H:%M:%S')}  {txt}")
        f.write_text("\n".join(linhas) + "\n", encoding="utf-8")
    except Exception:
        pass


def _rede() -> dict:
    """Nome e IP deste notebook no caminho até a central (mostra se ele está em outra rede)."""
    import platform
    import socket
    d = {"nome": platform.node(), "ip": ""}
    try:
        import acsmart
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as x:  # UDP: não envia nada, só escolhe a placa
            x.connect((acsmart.ip(), 443))
            d["ip"] = x.getsockname()[0]
    except Exception:
        pass
    return d


def _velocidades(c, guarda: Path, unid: list[dict]) -> list[str]:
    """Velocidades que dá para usar: as da tela da central (relidas 1x por semana) + as que os aparelhos mostram."""
    import acsmart
    arq = guarda / "ac_ventilador.json"
    try:
        g = json.loads(arq.read_text(encoding="utf-8"))
    except Exception:
        g = {}
    if time.time() - g.get("em", 0) > (7 * 86400 if g.get("tela") else 6 * 3600):
        try:
            g["tela"] = c.velocidades()
        except Exception as e:
            print(f"AC: não li as velocidades na tela da central: {type(e).__name__}")
        g["em"] = time.time()
        novo = True
    else:
        novo = False
    vistos = {str(u.get("vent") or "").upper() for u in unid} & set(acsmart.VELOCIDADES)
    juntos = set(g.get("vistos") or []) | vistos
    if novo or juntos != set(g.get("vistos") or []):
        g["vistos"] = sorted(juntos)
        arq.write_text(json.dumps(g), encoding="utf-8")
        print(f"AC: velocidades do ventilador: tela {g.get('tela')}, aparelhos {g['vistos']}")
    # HIGH e AUTO existem em todo aparelho; as outras só se a central ou algum aparelho mostrar
    ok = set(g.get("tela") or []) | juntos | {"HIGH", "AUTO"}
    return [v for v in acsmart.VELOCIDADES if v in ok]


def _ventilador(c, p, unid, vels) -> tuple[list[dict], str]:
    """Muda a velocidade e confere. "MAX": tenta a mais forte e, em quem não aceitar, a seguinte (até HIGH)."""
    ids = {a["id"] for a in p["alvos"]}
    tentar = [v for v in vels if v in ("POWER", "SUPER_HIGH", "SUPERHIGH", "HIGH")] if p["vent"] == "MAX" else [p["vent"]]
    falta, ficou = set(ids), {}
    for v in tentar:
        por_id = {u["id"]: u for u in unid}
        lps = [por_id[i].get("lp_vent") for i in falta if i in por_id and str(por_id[i].get("vent")).upper() != v]
        lps = [x for x in lps if x is not None]
        if lps:
            try:
                c.definir(lps, v)
            except Exception as e:
                print(f"AC: ventilador {v} recusado: {type(e).__name__}")
                continue
            time.sleep(6)
            unid = c.unidades()
            por_id = {u["id"]: u for u in unid}
        for i in list(falta):
            if str((por_id.get(i) or {}).get("vent")).upper() == v:
                falta.discard(i)
                ficou[v] = ficou.get(v, 0) + 1
        if not falta:
            break
    print(f"AC: ventilador {p['vent']}: {ficou}, sem mudar {len(falta)}")
    nomes = [a["nome"] for a in p["alvos"] if a["id"] in falta]
    return unid, ("" if not falta else "o ventilador não mudou em: " + ", ".join(nomes[:8]))


def rodada_notebook(guarda: Path) -> dict:
    """Executa os pedidos novos e lê a central. Devolve a parte "ac" do retrato."""
    import acsmart
    arq_feitos = guarda / "ac_feitos.json"
    try:
        feitos = json.loads(arq_feitos.read_text(encoding="utf-8"))
    except Exception:
        feitos = {}
    out = {"gerado": datetime.now(timezone.utc).isoformat(), "unidades": [], "erro": None}
    if not (os.getenv("ACSMART_USUARIO") and os.getenv("ACSMART_SENHA")):
        out["erro"] = "faltam os segredos ACSMART_USUARIO e ACSMART_SENHA no GitHub"
        out["feitos"] = feitos
        return out
    try:
        pedidos = ler_pedidos_notebook()
    except Exception as e:
        pedidos = []
        print(f"AC: não li os pedidos: {e}")
        _diario(f"não li os pedidos: {str(e)[:200]}")
    novos = [p["id"] for p in pedidos if p["id"] not in feitos and not p.get("tipo")]
    if novos:
        _diario(f"pedidos novos: {', '.join(novos)}")
    # login recusado: espera 30 min antes de tentar de novo (tentar a cada minuto pode BLOQUEAR o usuário
    # na central). Se os segredos mudarem, tenta na hora.
    import hashlib
    arq_bloq = guarda / "ac_login_recusado.json"
    marca = hashlib.sha256((os.getenv("ACSMART_USUARIO", "").strip() + "\n"
                            + os.getenv("ACSMART_SENHA", "").strip("\r\n")).encode()).hexdigest()[:16]
    try:
        bloq = json.loads(arq_bloq.read_text(encoding="utf-8"))
    except Exception:
        bloq = {}
    if bloq.get("marca") == marca and time.time() - bloq.get("em", 0) < 30 * 60:
        out["erro"] = (bloq.get("msg", "a central recusou o login") +
                       " (nova tentativa em até 30 min, ou na hora se você trocar os segredos)")
        out["feitos"] = feitos
        return out
    c = acsmart.Central()
    try:
        try:
            c.entrar()
        except RuntimeError as e:
            _diario(f"login falhou: {str(e)[:200]}")
            if "recusou o login" in str(e):
                arq_bloq.write_text(json.dumps({"marca": marca, "em": time.time(), "msg": str(e)}), encoding="utf-8")
            raise
        arq_bloq.unlink(missing_ok=True)
        unid = c.unidades()
        por_id = {u["id"]: u for u in unid}
        mexeu = False
        respostas = {}
        for p in pedidos:
            if p["id"] in feitos or p.get("tipo"):  # pedidos de outros módulos (iFood…) não são do ar
                continue
            idade = (datetime.now(timezone.utc) - datetime.fromisoformat(p["ts"])).total_seconds() / 60
            if idade > VALIDADE_PEDIDO_MIN:
                feitos[p["id"]] = {"ok": False, "msg": "pedido expirou (o notebook demorou a ver)", "em": out["gerado"]}
                continue
            try:
                if p.get("temp") is not None:
                    lps = [(por_id.get(a["id"]) or {}).get("lp_alvo") or a.get("lp_alvo") for a in p["alvos"]]
                    resp = c.definir(lps, f"{p['temp']:g}")
                    respostas[p["id"]] = str(resp)[:200]
                    acao = f"ajuste {p['temp']:g}°"
                elif p.get("vent"):
                    lps, acao = p["alvos"], f"ventilador {p['vent']}"  # enviado mais abaixo
                else:
                    lps = [(por_id.get(a["id"]) or {}).get("lp_oper") or a.get("lp") for a in p["alvos"]]
                    c.ligar_desligar(lps, p["ligar"])
                    acao = "ligar" if p["ligar"] else "desligar"
                feitos[p["id"]] = {"ok": True, "msg": "enviado à central", "em": out["gerado"]}
                mexeu = True
                print(f"AC: pedido {p['id']} ({acao} {len(lps)}) enviado")
            except Exception as e:
                feitos[p["id"]] = {"ok": False, "msg": f"a central recusou: {str(e)[:150]}", "em": out["gerado"]}
        vels = _velocidades(c, guarda, unid)
        if mexeu:
            time.sleep(6)  # dá tempo da central atualizar o estado
            unid = c.unidades()
            por_id = {u["id"]: u for u in unid}
            for p in pedidos:  # confere se ficou como pedido
                if p.get("tipo"):
                    continue
                f = feitos.get(p["id"])
                if f and f.get("ok") and f.get("msg") == "enviado à central":
                    aviso_v = ""
                    if p.get("vent"):
                        try:
                            unid, aviso_v = _ventilador(c, p, unid, vels)
                            por_id = {u["id"]: u for u in unid}
                        except Exception as e:
                            aviso_v = f"o ventilador não mudou ({str(e)[:80]})"
                        if aviso_v:
                            _diario(f"pedido {p['id']}: {aviso_v}")
                    if p.get("vent") and p.get("temp") is None:
                        f["msg"] = "confirmado na central" if not aviso_v else "enviado, mas " + aviso_v
                        continue
                    if p.get("temp") is not None:
                        errados = [a["nome"] for a in p["alvos"]
                                   if abs(((por_id.get(a["id"]) or {}).get("alvo") or -99) - p["temp"]) > 0.3]
                    else:
                        errados = [a["nome"] for a in p["alvos"]
                                   if (por_id.get(a["id"]) or {}).get("ligado") != p["ligar"]]
                    if errados and p.get("temp") is not None:  # 23/12: guarda o motivo no diário
                        det = [f"{a['nome']}={(por_id.get(a['id']) or {}).get('alvo')} {(por_id.get(a['id']) or {}).get('travas') or ''}"
                               for a in p["alvos"] if a["nome"] in errados][:3]
                        _diario(f"ajuste {p['temp']:g} não pegou ({p.get('origem')}): {'; '.join(det)} | resposta: "
                                f"{respostas.get(p['id'], '?')}")
                    f["msg"] = "confirmado na central" if not errados else \
                        "enviado, mas a central ainda não mostra a mudança em: " + ", ".join(errados[:8])
                    if aviso_v:
                        f["msg"] += "; " + aviso_v
        out["unidades"] = unid
        out["velocidades"] = vels
    except Exception as e:
        out["erro"] = f"não consegui ler a central: {str(e)[:200]}"
        out["rede"] = _rede()  # vai só nos dados criptografados e no diário (não no registro público)
        _diario(f"ERRO {out['erro']} | rede deste notebook: {out['rede'].get('ip')}")
        for p in pedidos:  # 23/12: com a central fora, pedido velho também expira (não fica "novo" para sempre)
            if p["id"] not in feitos and not p.get("tipo") and (datetime.now(timezone.utc) - datetime.fromisoformat(
                    p["ts"])).total_seconds() / 60 > VALIDADE_PEDIDO_MIN:
                feitos[p["id"]] = {"ok": False, "msg": "não foi feito: a central do ar não respondeu", "em": out["gerado"]}
    finally:
        c.sair()
    for k, v in feitos.items():
        if v.get("em") == out["gerado"]:
            _diario(f"pedido {k}: {v.get('msg')}")
    # guarda só os últimos 2 dias de pedidos feitos
    corte = time.time() - 2 * 86400
    feitos = {k: v for k, v in feitos.items() if datetime.fromisoformat(v["em"]).timestamp() > corte}
    arq_feitos.write_text(json.dumps(feitos, ensure_ascii=False), encoding="utf-8")
    out["feitos"] = feitos
    print(f"AC: {sum(u['ligado'] for u in out['unidades'])} ligados de {len(out['unidades'])}"
          + (f" | {out['erro']}" if out["erro"] else ""))
    return out
