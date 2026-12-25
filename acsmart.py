"""LG AC Smart 5 (central dos ar-condicionados, rede da loja).

Só funciona quando o robô roda num computador DENTRO da rede da loja
(runner do GitHub instalado no notebook). Primeiro passo: /ac_teste.
"""
from __future__ import annotations

import os
import re

import httpx
from telegram import Update
from telegram.ext import CommandHandler, ContextTypes

B = None


def setup(modulo_bot):
    global B
    B = modulo_bot


def ip() -> str:
    if B is None:  # rodando sozinho no notebook (AC_DADOS.bat)
        return os.getenv("ACSMART_IP", "192.168.19.71")
    return (B.CFG.get("ac_smart", {}) or {}).get("ip", "192.168.19.71")


def testar() -> str:
    linhas = [f"🌬️ Teste da central AC Smart ({ip()})", ""]
    try:
        with httpx.Client(verify=False, timeout=8, follow_redirects=True) as c:  # certificado da central é próprio
            r = c.get(f"https://{ip()}/")
            titulo = re.search(r"<title>(.*?)</title>", r.text, re.I | re.S)
            linhas.append(f"Conectou: resposta {r.status_code} ✅")
            if titulo:
                linhas.append(f"Página: {titulo.group(1).strip()[:80]}")
            linhas.append(f"Tamanho: {len(r.content)} bytes")
    except Exception as e:
        linhas.append(f"Não alcancei a central ⚠️ {type(e).__name__}: {str(e)[:150]}")
        linhas.append("Se o robô está rodando no GitHub (nuvem) isso é esperado; precisa rodar no notebook da loja.")
    return "\n".join(linhas)


async def cmd_ac_teste(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if str(update.effective_user.id) != str(B.CFG.get("gestor_chat_id")):
        return
    import asyncio
    import os
    import platform
    onde = "notebook (runner próprio)" if os.getenv("RUNNER_ENVIRONMENT") == "self-hosted" else \
        ("GitHub (nuvem)" if os.getenv("GITHUB_ACTIONS") else platform.node())
    txt = await asyncio.to_thread(testar)
    await update.effective_message.reply_text(f"{txt}\n\nRobô rodando em: {onde}")


def mapear() -> str:
    """Baixa a página da central e os arquivos de script dela para a pasta Downloads\\ac_mapa do notebook,
    para estudar como a central liga/desliga e mostra o estado (nada é alterado na central)."""
    import os
    from pathlib import Path
    from urllib.parse import urljoin
    destino = Path(os.path.expanduser("~")) / "Downloads" / "ac_mapa"
    destino.mkdir(parents=True, exist_ok=True)
    base = f"https://{ip()}/"
    salvos, erros = [], []
    with httpx.Client(verify=False, timeout=15, follow_redirects=True) as c:
        r = c.get(base)
        (destino / "index.html").write_bytes(r.content)
        salvos.append("index.html")
        refs = re.findall(r"""src=["']([^"'#?]+\.js)""", r.text, re.I)
        # só os scripts próprios da central (src/...): serviços, controles, login
        refs = [x for x in refs if x.lstrip("/").startswith("src/")]
        vistos = set()
        fila = list(dict.fromkeys(refs))
        while fila and len(salvos) < 200:
            ref = fila.pop(0)
            url = urljoin(str(r.url), ref)
            if url in vistos or not url.startswith(base):
                continue
            vistos.add(url)
            try:
                rr = c.get(url)
                nome = re.sub(r"[^\w.-]+", "_", url[len(base):])[:120] or "arquivo"
                (destino / nome).write_bytes(rr.content)
                salvos.append(nome)
            except Exception as e:
                erros.append(f"{ref}: {e}")
    return (f"📁 Salvei {len(salvos)} arquivo(s) da central em {destino}"
            + (f"\n⚠️ {len(erros)} não baixaram" if erros else ""))


async def cmd_ac_mapa(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if str(update.effective_user.id) != str(B.CFG.get("gestor_chat_id")):
        return
    import asyncio
    try:
        txt = await asyncio.to_thread(mapear)
    except Exception as e:
        txt = f"Não consegui mapear a central ⚠️ {type(e).__name__}: {str(e)[:200]}"
    await update.effective_message.reply_text(txt)


class Central:
    """Sessão na central AC Manager 5 (mesmos endereços que a tela da central usa).
    Login: POST /auth  ·  aparelhos: POST /api/wapi/pm/get_cpoint_all  ·  comando: POST /api/wapi/ps/set_values
    erros: GET /api/db/alarm/get_errors_of_device  ·  sair: DELETE /auth"""

    def __init__(self):
        import os
        import uuid
        self.usuario = os.getenv("ACSMART_USUARIO", "").strip()
        self.senha = os.getenv("ACSMART_SENHA", "").strip("\r\n")  # segredo colado com "Enter" no fim
        self.c = httpx.Client(base_url=f"https://{ip()}", verify=False, timeout=20,
                              headers={"Content-Type": "application/json;charset=UTF-8",
                                       "Accept": "application/json, text/plain, */*"})
        self.guid = str(uuid.uuid4())
        self.logado = False
        self.user_id = None

    def entrar(self):
        if not self.usuario or not self.senha:
            raise RuntimeError("faltam ACSMART_USUARIO e ACSMART_SENHA no ROBO_ENV")
        r = self.c.post("/auth", json={"provider": "password", "username": self.usuario, "password": self.senha,
                                       "guid": self.guid, "key": self.guid})
        try:
            d = r.json()
        except Exception:
            d = {}
        res = d.get("result")
        if r.status_code >= 400 or res in ("Unauthorized", "Waiting", "Duplicate", "Over"):
            msg = {"Unauthorized": "usuário ou senha da central errados", "Waiting": "a central pediu para aguardar",
                   "Duplicate": "esse usuário já está conectado em outro lugar",
                   "Over": "limite de usuários conectados atingido"}.get(res, f"resposta {r.status_code}")
            raise RuntimeError(f"a central recusou o login: {msg}")
        self.logado = True
        self.user_id = _id_usuario(d.get("userInfo"))
        return d

    def sair(self):
        if self.logado:
            try:
                self.c.delete("/auth")
            except Exception:
                pass
            self.logado = False

    def _post(self, caminho, **kw):
        """POST na API; se a central derrubou a sessão (302/401), entra de novo e tenta mais uma vez."""
        r = self.c.post(caminho, **kw)
        if r.status_code in (301, 302, 303, 401, 403):
            self.logado = False
            self.c.cookies.clear()
            self.entrar()
            r = self.c.post(caminho, **kw)
            if r.status_code in (301, 302, 303, 401, 403):
                raise RuntimeError("a central encerrou a sessão do robô logo após o login "
                                   "(alguém entrou na central com o mesmo usuário?)")
        r.raise_for_status()
        return r

    def pontos(self):
        return self._post("/api/wapi/pm/get_cpoint_all").json()

    def erros(self):
        r = self.c.get("/api/db/alarm/get_errors_of_device")
        r.raise_for_status()
        try:
            return r.json()
        except Exception:
            return r.text


    def unidades(self) -> list[dict]:
        """Unidades internas (evaporadoras) já resumidas: nome, ligado, erro, temperaturas…"""
        p = self.pontos()
        lista = p.get("cp_list", []) if isinstance(p, dict) else p
        nomes = {c.get("id"): c.get("name") for c in lista}
        saida = []
        for c in lista:
            if c.get("type_id") != TIPO_INTERNA:
                continue
            a = {x.get("attr_code"): x for x in c.get("cp_attr_list", [])}
            v = lambda k: (a.get(k) or {}).get("lp_value")
            saida.append({
                "id": c.get("id"), "nome": c.get("name"), "externa": nomes.get(c.get("parent_id")),
                "ligado": str(v("oper")).upper() == "ON", "erro": str(v("error") or "0"),
                "modo": v("ac_mode"), "temp": _f(v("ac_roomtemp")), "alvo": _f(v("ac_settemp")),
                "vent": v("ac_fanspeed"), "filtro": str(v("ac_filter")).upper() == "ON",
                "agenda": str(v("schedule")).upper() == "ON", "tipo": v("dmodel"),
                "lp_oper": (a.get("oper") or {}).get("lp_id"),
                "lp_alvo": (a.get("ac_settemp") or {}).get("lp_id"),
                "lp_vent": (a.get("ac_fanspeed") or {}).get("lp_id"),
                # 23/12: travas/limites de temperatura (para entender ajuste que a central não aceita)
                "travas": {k: x.get("lp_value") for k, x in a.items()
                           if any(t in str(k).lower() for t in ("lock", "limit", "min", "max", "upper", "lower"))},
            })
        return saida

    def velocidades(self) -> list[str]:
        """24/12: nomes das velocidades do ventilador que a PRÓPRIA tela da central usa (só lê os scripts dela)."""
        from urllib.parse import urljoin
        r = self.c.get("/", follow_redirects=True)
        base = f"https://{ip()}/"
        achou = set()
        refs = [x for x in re.findall(r"""src=["']([^"'#?]+\.js)""", r.text, re.I) if x.lstrip("/").startswith("src/")]
        import time
        fim = time.time() + 90  # não segura a rodada
        for ref in list(dict.fromkeys(refs))[:200]:
            if time.time() > fim:
                break
            url = urljoin(base, ref)
            if not url.startswith(base):
                continue
            try:
                t = self.c.get(url).text
            except Exception:
                continue
            for m in re.finditer(r"fan_?speed", t, re.I):
                trecho = t[max(0, m.start() - 500):m.end() + 500]
                achou |= {x.upper() for x in re.findall(r"""["']([A-Za-z_]{3,12})["']""", trecho)} & set(VELOCIDADES)
        return [v for v in VELOCIDADES if v in achou]

    def definir(self, lp_ids: list[int], valor: str):
        """Grava um valor (ex.: temperatura de ajuste "24") nos pontos, como a tela da central faz."""
        lista = [{"id": int(i), "by_who": self.user_id or 1, "point_value": str(valor)} for i in lp_ids if i is not None]
        if not lista:
            raise RuntimeError("nenhum aparelho para comandar")
        return self._post("/api/wapi/ps/set_values", json={"params": {"value_list": lista}}).text

    def ligar_desligar(self, lp_ids: list[int], ligar: bool):
        """Mesmo comando que a tela da central manda ao clicar em Ligar/Desligar."""
        valor = "ON" if ligar else "OFF"
        lista = [{"id": int(i), "by_who": self.user_id or 1, "point_value": valor} for i in lp_ids if i is not None]
        if not lista:
            raise RuntimeError("nenhum aparelho para comandar")
        r = self._post("/api/wapi/ps/set_values", json={"params": {"value_list": lista}})
        try:
            return r.json()
        except Exception:
            return r.text


TIPO_INTERNA = 262144
# velocidades do ventilador, da mais forte para a mais fraca (AUTO = o aparelho decide)
VELOCIDADES = ["POWER", "SUPER_HIGH", "SUPERHIGH", "HIGH", "MID", "MED", "MIDDLE", "LOW", "SLOW", "AUTO"]
CHAVE_TELA = "W03Cv48tslpT1C0iH37a134C6Y01E"  # chave pública que a própria tela da central usa


def _f(x):
    try:
        return float(x)
    except Exception:
        return None


def _id_usuario(user_info) -> int | None:
    """A central devolve os dados do usuário cifrados no formato do CryptoJS (Salted__ + AES-256-CBC)."""
    if not user_info:
        return None
    try:
        import base64
        import hashlib
        import json
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        bruto = base64.b64decode(str(user_info))
        if bruto[:8] != b"Salted__":
            return None
        sal, cif = bruto[8:16], bruto[16:]
        senha, d, ult = CHAVE_TELA.encode(), b"", b""
        while len(d) < 48:
            ult = hashlib.md5(ult + senha + sal).digest()
            d += ult
        dec = Cipher(algorithms.AES(d[:32]), modes.CBC(d[32:48])).decryptor()
        txt = dec.update(cif) + dec.finalize()
        txt = txt[:-txt[-1]].decode("utf-8")
        u = json.loads(txt)
        for k in ("id", "user_id", "userId", "uid"):
            if str(u.get(k, "")).isdigit():
                return int(u[k])
    except Exception:
        return None
    return None


def despejar() -> str:
    """Lê (sem alterar nada) a lista de aparelhos e os erros e salva em Downloads\\ac_mapa\\dados_*.json."""
    import json
    import os
    from pathlib import Path
    destino = Path(os.path.expanduser("~")) / "Downloads" / "ac_mapa"
    destino.mkdir(parents=True, exist_ok=True)
    c = Central()
    try:
        login = c.entrar()
        (destino / "dados_login.json").write_text(json.dumps(
            {k: v for k, v in login.items() if k != "userInfo"}, ensure_ascii=False, indent=1), encoding="utf-8")
        p = c.pontos()
        (destino / "dados_pontos.json").write_text(json.dumps(p, ensure_ascii=False, indent=1), encoding="utf-8")
        e = c.erros()
        (destino / "dados_erros.json").write_text(json.dumps(e, ensure_ascii=False, indent=1), encoding="utf-8")
    finally:
        c.sair()
    n = len(p) if isinstance(p, list) else len(p.get("cp_list", p)) if isinstance(p, dict) else "?"
    return f"📁 Li a central: {n} ponto(s). Salvei em {destino} (dados_pontos.json, dados_erros.json)."


async def cmd_ac_dados(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if str(update.effective_user.id) != str(B.CFG.get("gestor_chat_id")):
        return
    import asyncio
    try:
        txt = await asyncio.to_thread(despejar)
    except Exception as e:
        txt = f"Não consegui ler a central ⚠️ {type(e).__name__}: {str(e)[:250]}"
    await update.effective_message.reply_text(txt)


def registrar_handlers(app):
    app.add_handler(CommandHandler("ac_dados", cmd_ac_dados))
    app.add_handler(CommandHandler("ac_teste", cmd_ac_teste))
    app.add_handler(CommandHandler("ac_mapa", cmd_ac_mapa))
