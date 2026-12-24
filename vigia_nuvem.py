"""Vigia do notebook da loja (roda na NUVEM, dentro do robô principal, a cada ~1 min).

O notebook manda os dados do ar, da Tagme e do iFood. Se os dados pararem:
  • com 6 min: inicia outra rodada "Local" (o outro notebook pode assumir);
  • com 12 min: se a rodada antiga ficou presa num notebook travado, encerra ela e inicia outra;
  • com 10 min: avisa o gestor, dizendo onde parece estar o problema. Quando voltar, avisa de novo.
  • 23/12: se o notebook entrega mas NÃO alcança a central do ar por 4 min, passa a rodada para o outro.
Precisa de "actions: write" no robo.yml.
"""
from __future__ import annotations

import asyncio
import logging
import os
import time
from datetime import datetime, timezone

import httpx

log = logging.getLogger("vigia")
INICIAR_MIN, AVISAR_MIN, PRESA_MIN = 6, 10, 12
_CACHE = None


def _api(metodo, caminho, **kw):
    repo, tok = os.getenv("GITHUB_REPOSITORY"), os.getenv("GITHUB_TOKEN")
    if not (repo and tok):
        raise RuntimeError("sem GITHUB_TOKEN")
    return httpx.request(metodo, f"https://api.github.com/repos/{repo}/actions{caminho}", timeout=20, headers={
        "Authorization": f"Bearer {tok}", "Accept": "application/vnd.github+json"}, **kw)


def idade_dados() -> float | None:
    """Minutos desde o último envio do notebook. None = não deu para saber (GitHub fora): não faz nada."""
    global _CACHE
    from tagme_local import TagmeCache
    if _CACHE is None:
        _CACHE = TagmeCache()
    try:
        d = _CACHE.baixar(max_idade_seg=25)
        return (datetime.now(timezone.utc) - datetime.fromisoformat(d["gerado"])).total_seconds() / 60
    except Exception as e:
        log.info("Vigia: não li os dados do notebook (%s)", str(e)[:120])
        return None


def rodadas() -> list[dict]:
    r = _api("GET", "/workflows/local.yml/runs?per_page=6")
    r.raise_for_status()
    return r.json().get("workflow_runs", [])


def notebook_da_rodada(run_id) -> str:
    try:
        j = _api("GET", f"/runs/{run_id}/jobs").json().get("jobs", [])
        return (j[0].get("runner_name") or "") if j else ""
    except Exception:
        return ""


def agir(idade: float, st: dict) -> tuple[str, str]:
    """Decide e executa. Devolve (o que fez, diagnóstico)."""
    rs = rodadas()
    andando = [r for r in rs if r["status"] == "in_progress"]
    fila = [r for r in rs if r["status"] in ("queued", "pending", "waiting", "requested")]
    if andando:
        nb = notebook_da_rodada(andando[0]["id"])
        diag = f"a rodada está presa no notebook {nb or '(não identificado)'}: ele travou ou ficou sem internet"
    elif fila:
        diag = "nenhum notebook pegou a rodada: os dois parecem desligados, travados ou sem internet"
    else:
        diag = "não havia rodada em andamento"
    fez = ""
    # só encerra uma rodada que já teve tempo de entregar (não mata a que acabou de começar)
    if andando and idade >= PRESA_MIN:
        ini = datetime.fromisoformat(andando[0].get("run_started_at", andando[0]["created_at"]).replace("Z", "+00:00"))
        if (datetime.now(timezone.utc) - ini).total_seconds() / 60 >= PRESA_MIN:
            r = _api("POST", f"/runs/{andando[0]['id']}/force-cancel")
            if r.status_code >= 300:
                r = _api("POST", f"/runs/{andando[0]['id']}/cancel")
            fez = "encerrei a rodada presa" if r.status_code < 300 else f"não consegui encerrar a rodada ({r.status_code})"
    if not fila:
        r = _api("POST", "/workflows/local.yml/dispatches", json={"ref": "main"})
        novo = "iniciei outra rodada" if r.status_code < 300 else f"não consegui iniciar outra rodada ({r.status_code})"
        fez = f"{fez} e {novo}" if fez else novo
    return fez or "já há uma rodada na fila", diag


SEM_CENTRAL_MIN, TROCAS = 4, 3


def passar_a_vez() -> str:
    """Põe outra rodada na fila e encerra a atual: o outro notebook, que está livre, pega a próxima."""
    rs = rodadas()
    andando = [r for r in rs if r["status"] == "in_progress"]
    if not andando:
        return "não havia rodada em andamento"
    if not any(r["status"] in ("queued", "pending", "waiting", "requested") for r in rs):
        r = _api("POST", "/workflows/local.yml/dispatches", json={"ref": "main"})
        if r.status_code >= 300:  # sem próxima garantida, não encerra a atual (Tagme e iFood dependem dela)
            return f"não consegui iniciar outra rodada ({r.status_code})"
    r = _api("POST", f"/runs/{andando[0]['id']}/cancel")
    return "passei a rodada adiante" if r.status_code < 300 else f"não consegui encerrar a rodada ({r.status_code})"


async def tick_central(bot, B):
    """Dados chegando, mas sem a central do ar: troca de notebook (até 3 vezes; depois só de hora em hora)."""
    arq = B.DADOS / "vigia_central.json"
    st = B.ler(arq, {})
    ac = ((_CACHE.baixar(max_idade_seg=25) if _CACHE else {}) or {}).get("ac") or {}
    gestor = B.CFG.get("gestor_chat_id")
    if "ler a central" not in str(ac.get("erro") or ""):
        if ac.get("unidades") and st:
            if st.get("avisado") and gestor:
                await B.enviar(bot, gestor, "✅ <b>A leitura do ar voltou.</b>")
            B.gravar(arq, {})
        return
    agora = time.time()
    st.setdefault("desde", agora)
    nome = (ac.get("rede") or {}).get("nome") or "?"
    if nome not in st.setdefault("notebooks", []):
        st["notebooks"].append(nome)
    espera = 6 * 60 if st.get("n", 0) < TROCAS else 60 * 60
    if st.get("n", 0) >= TROCAS and agora - st["agiu"] >= 5 * 60 and not st.get("avisado") and gestor:
        st["avisado"] = True
        await B.enviar(bot, gestor,
                       f"⚠️ <b>Central do ar sem resposta há {int((agora - st['desde']) // 60)} min</b>\n"
                       f"• Notebooks que tentaram: {B.esc(', '.join(st['notebooks']))}.\n"
                       "• O robô não está ligando nem desligando o ar: <b>façam na mão</b>.\n"
                       "• Confiram se o notebook está na rede da loja e se a central está ligada, com o cabo de rede.")
    if agora - st["desde"] >= SEM_CENTRAL_MIN * 60 and agora - st.get("agiu", 0) >= espera:
        st["agiu"], st["n"] = agora, st.get("n", 0) + 1
        try:
            fez = await asyncio.to_thread(passar_a_vez)
        except Exception as e:
            fez = f"falhou: {str(e)[:100]}"
        log.warning("Vigia: %s não alcança a central do ar; %s", nome, fez)
    B.gravar(arq, st)


async def tick(bot, B):
    arq = B.DADOS / "vigia_notebook.json"
    st = B.ler(arq, {})
    idade = await asyncio.to_thread(idade_dados)
    if idade is None:
        return
    agora = time.time()
    gestor = B.CFG.get("gestor_chat_id")
    if idade < INICIAR_MIN:
        if st.get("avisado") and gestor:
            m = int((agora - st.get("desde", agora)) // 60)
            await B.enviar(bot, gestor, f"✅ <b>Os dados da loja voltaram</b> (ar, Tagme e iFood). Ficaram parados ~{m} min.")
        if st:
            B.gravar(arq, {})
        try:
            await tick_central(bot, B)
        except Exception as e:
            log.warning("Vigia da central: %s", str(e)[:150])
        return
    st.setdefault("desde", agora - idade * 60)
    # 3 primeiras tentativas a cada ~6 min; depois a cada 30 min (loja fechada, notebooks desligados)
    espera = 6 * 60 if st.get("n", 0) < 3 else 30 * 60
    if agora - st.get("agiu", 0) >= espera:
        st["agiu"], st["n"] = agora, st.get("n", 0) + 1
        try:
            st["fez"], st["diag"] = await asyncio.to_thread(agir, idade, st)
        except Exception as e:
            st["fez"], st["diag"] = "não consegui falar com o GitHub", str(e)[:100]
        log.warning("Vigia: dados parados há %.0f min; %s (%s)", idade, st["fez"], st["diag"])
    if idade >= AVISAR_MIN and not st.get("avisado") and gestor:
        st["avisado"] = True
        await B.enviar(bot, gestor,
                       f"⚠️ <b>Dados da loja parados há {int(idade)} min</b> (ar, Tagme e iFood)\n"
                       f"• O que parece: {B.esc(st.get('diag', '?'))}.\n• O que fiz: {B.esc(st.get('fez', '?'))}.\n"
                       "Aviso quando voltar. Se passar de 30 min, confira a internet da loja e os notebooks.")
    B.gravar(arq, st)
