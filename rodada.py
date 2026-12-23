"""Uma "rodada" do robô no GitHub (roda de 5 em 5 minutos).

Cada rodada:
  1. abre os dados guardados (estado.enc, criptografado);
  2. responde ao que chegou no Telegram desde a última rodada (fotos, botões, comandos, "baixei");
  3. envia o que estava marcado entre a última rodada e agora (cobranças, listas, lembretes...);
  4. confere a fila da Tagme e as baixas em atraso;
  5. guarda os dados de novo, criptografados.
"""
from __future__ import annotations

import asyncio
import os
import sys
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

PASTA = Path(__file__).parent
DADOS = PASTA / "dados"
ARQ_ESTADO = PASTA / "estado.enc"
ARQ_INICIAL = PASTA / "estado_inicial.enc"

# ---- 0) .env vindo do segredo ROBO_ENV do GitHub ----
if os.getenv("ROBO_ENV"):
    (PASTA / ".env").write_text(os.environ["ROBO_ENV"].replace("\r", "").strip() + "\n", encoding="utf-8")
from dotenv import load_dotenv  # noqa: E402

load_dotenv(PASTA / ".env")
SENHA = (os.getenv("CHAVE_ESTADO") or "").strip()
if not SENHA:
    sys.exit("Falta CHAVE_ESTADO no segredo ROBO_ENV (rode o EXPORTAR_PARA_GITHUB no PC).")

import cofre  # noqa: E402

# ---- 1) dados guardados: precisam estar na pasta ANTES de abrir o bot.py ----
origem = ARQ_ESTADO if ARQ_ESTADO.exists() else (ARQ_INICIAL if ARQ_INICIAL.exists() else None)
if origem:
    n = cofre.desempacotar(origem.read_bytes(), DADOS, SENHA)
    print(f"Estado aberto de {origem.name}: {n} arquivo(s)")
else:
    print("Nenhum estado guardado ainda: começando do zero")

import bot as B  # noqa: E402

log = B.log

# Botão tocado alguns minutos antes: o Telegram não aceita mais o "ok" do toque,
# mas o resto (atualizar a ocorrência, a lista etc.) precisa continuar.
from telegram import CallbackQuery  # noqa: E402

_answer_original = CallbackQuery.answer


async def _answer_tolerante(self, *a, **k):
    try:
        return await _answer_original(self, *a, **k)
    except Exception as e:
        log.info("Toque no botão respondido tarde (ok): %s", e)


CallbackQuery.answer = _answer_tolerante
ARQ_RODADA = B.DADOS / "rodada.json"
MAX_ATRASO_COBRANCA = timedelta(minutes=90)   # cobrança muito atrasada não sai mais
MAX_ATRASO_LEMBRETE = timedelta(minutes=60)


def ctx(app, data=None):
    return SimpleNamespace(bot=app.bot, application=app, job=SimpleNamespace(data=data),
                           job_queue=None, bot_data={}, chat_data={}, user_data={})


def _dias(desde: datetime, agora: datetime):
    d = desde.date() - timedelta(days=1)
    while d <= agora.date():
        yield d
        d += timedelta(days=1)


def eventos(desde: datetime, agora: datetime):
    """Tudo que estava marcado no intervalo (desde, agora]. Retorna (chave, previsto, tipo, dado)."""
    saida = []
    ref = B.CFG.get("reforco", {})
    # cobranças (mesma regra do agendar() do bot.py)
    for cob in B.CFG.get("cobrancas", []):
        intervalo = int(cob.get("reforco_intervalo_min", ref.get("intervalo_min", 30)))
        maximo = int(cob.get("reforco_maximo", ref.get("maximo", 3)))
        horarios = [(B.hora(cob["aviso"]), 0)]
        prazo = datetime.combine(date.today(), B.hora(cob["prazo"]))
        antes = int(cob.get("aviso_antes_prazo_min", B.CFG.get("aviso_antes_prazo_min", 0)))
        if antes:
            t2 = (prazo - timedelta(minutes=antes)).time()
            if (t2.hour, t2.minute) != B.hm(cob["aviso"]):
                horarios.append((t2, -1))
        for k in range(maximo + 1):
            horarios.append(((prazo + timedelta(minutes=intervalo * k)).time(), k + 1))
        for t, rod in horarios:
            depois_meia_noite = (t.hour, t.minute) < B.hm(cob["aviso"])
            for d in _dias(desde, agora):
                base = d - timedelta(days=1) if depois_meia_noite else d
                if not B.roda_hoje(cob, base):
                    continue
                prev = datetime.combine(d, t.replace(tzinfo=None), tzinfo=B.FUSO)
                if desde < prev <= agora:
                    saida.append((f"cob|{cob['nome']}|{rod}|{prev:%Y-%m-%dT%H:%M}", prev, "cobranca",
                                  {"cobranca": cob, "rodada": rod}))
    # envios diários (resumo, lista de ocorrências, reservas, relógio, semanal)
    for nome, func, h, dias_ptb, janela in B.envios_diarios():
        for d in _dias(agora - timedelta(hours=janela), agora):
            if (d.weekday() + 1) % 7 not in dias_ptb:
                continue
            prev = datetime.combine(d, h.replace(tzinfo=None), tzinfo=B.FUSO)
            if prev <= agora <= prev + timedelta(hours=janela):
                saida.append((f"env|{nome}|{d}", prev, "diario", (nome, func)))
    # lembretes personalizados
    for i, lem in enumerate(B.CFG.get("lembretes", [])):
        if not lem.get("ativo", True):
            continue
        dias = [B.DIAS[x] for x in lem.get("dias", B.DIAS.keys())]
        for d in _dias(desde, agora):
            if d.weekday() not in dias:
                continue
            prev = datetime.combine(d, B.hora(lem["horario"]).replace(tzinfo=None), tzinfo=B.FUSO)
            if desde < prev <= agora and agora - prev <= MAX_ATRASO_LEMBRETE:
                saida.append((f"lem|{i}|{prev:%Y-%m-%dT%H:%M}", prev, "lembrete", lem))
    return sorted(saida, key=lambda e: e[1])


def descrever(u) -> str:
    """Resumo de uma mensagem recebida, para o registro (sem conteúdo longo)."""
    try:
        if u.callback_query:
            q = u.callback_query
            return f"botão '{q.data}' de {q.from_user.id} no chat {q.message.chat.id if q.message else '?'}"
        m = u.effective_message
        if m:
            txt = (m.text or m.caption or "").strip()
            tipo = "foto" if m.photo else ("texto" if m.text else "outro")
            ini = txt[:20] if txt.startswith("/") else (txt[:20] + "…" if txt else "")
            return (f"{tipo} '{ini}' de {u.effective_user.id if u.effective_user else '?'} "
                    f"no chat {m.chat.id} ({m.chat.type})")
    except Exception as e:
        return f"(não consegui descrever: {e})"
    return "outro tipo de atualização"


async def processar_mensagens(app, estado):
    """Pega tudo que chegou no Telegram desde a última rodada e responde."""
    offset = estado.get("offset")
    total = 0
    for _ in range(20):
        try:
            ups = await app.bot.get_updates(offset=offset, timeout=0, limit=100,
                                            allowed_updates=["message", "edited_message", "callback_query"])
        except Exception as e:
            log.warning("Não consegui ler as mensagens do Telegram: %s", e)
            break
        if not ups:
            break
        for u in ups:
            offset = u.update_id + 1
            estado["offset"] = offset
            log.info("Recebido: %s", descrever(u))
            try:
                await app.process_update(u)
            except Exception:
                log.exception("Erro ao tratar mensagem")
            total += 1
    if offset is not None:  # confirma para o Telegram que já lemos
        try:
            await app.bot.get_updates(offset=offset, timeout=0, limit=1)
        except Exception:
            pass
    log.info("Mensagens tratadas nesta rodada: %s", total)


async def tique_rapido(app):
    """A cada ~1 min enquanto escuta: fila da Tagme e ar-condicionado (respostas, erros, horários)."""
    try:  # 23/12: notebook parado? inicia outra rodada e avisa o gestor
        import vigia_nuvem
        await vigia_nuvem.tick(app.bot, B)
    except Exception:
        log.exception("Erro no vigia do notebook")
    if B.TG and B.tg_cfg().get("ativo", True):
        try:
            await B.vigiar_fila(ctx(app))
        except Exception:
            log.exception("Erro na fila da Tagme")
    try:
        import ac_bot
        await ac_bot.vigiar(ctx(app))
    except Exception:
        log.exception("Erro no ar-condicionado")
    try:
        import ifood_bot
        if ifood_bot.B:
            await ifood_bot.vigiar(ctx(app))
    except Exception:
        log.exception("Erro no iFood")


async def escutar(app, estado, segundos: int, tique=None):
    """Fica alguns segundos esperando mensagens novas: assim, quem toca em vários botões
    seguidos (/testar, /alerta…) recebe a resposta na hora, e não só na próxima rodada."""
    import time as _t
    fim = _t.monotonic() + segundos
    total = 0
    prox_tique = _t.monotonic() + 60
    while True:
        resta = fim - _t.monotonic()
        if resta < 3:
            break
        if tique and _t.monotonic() >= prox_tique:
            prox_tique = _t.monotonic() + 60
            await tique(app)
            resta = fim - _t.monotonic()
            if resta < 3:
                break
        try:
            ups = await app.bot.get_updates(offset=estado.get("offset"), timeout=int(max(1, min(20, resta, prox_tique - _t.monotonic() if tique else 20))), limit=100,
                                            allowed_updates=["message", "edited_message", "callback_query"])
        except Exception as e:
            log.warning("Escuta interrompida: %s", e)
            break
        for u in ups:
            estado["offset"] = u.update_id + 1
            log.info("Recebido: %s", descrever(u))
            try:
                await app.process_update(u)
            except Exception:
                log.exception("Erro ao tratar mensagem")
            total += 1
        pend = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
        if pend:
            await asyncio.wait(pend, timeout=120)
    if estado.get("offset") is not None:
        try:
            await app.bot.get_updates(offset=estado["offset"], timeout=0, limit=1)
        except Exception:
            pass
    log.info("Escuta de %ss: %s mensagem(ns)", segundos, total)


async def enviar_marcados(app, estado, agora):
    feitos = estado.setdefault("feitos", {})
    ultima = estado.get("ultima")
    desde = datetime.fromisoformat(ultima) if ultima else agora - timedelta(minutes=15)
    desde = max(desde, agora - timedelta(hours=40))
    evs = [e for e in eventos(desde, agora) if e[0] not in feitos]
    # lembrete que confere uma cobrança substitui a mensagem dessa cobrança no mesmo horário
    juntos = set()
    for e in evs:
        if e[2] == "lembrete":
            cob = B.cobranca_do_lembrete(e[3])
            if cob:
                juntos.add((cob["nome"], e[1]))
    restantes = []
    for e in evs:
        if e[2] == "cobranca" and (e[3]["cobranca"]["nome"], e[1]) in juntos:
            feitos[e[0]] = agora.date().isoformat()
            log.info("Cobrança %s vai junto com o lembrete do mesmo horário", e[0])
            continue
        restantes.append(e)
    evs = restantes
    # da mesma cobrança, só manda a mensagem mais recente (se a rodada atrasou, não manda 3 seguidas)
    ultima_cob = {}
    for e in evs:
        if e[2] == "cobranca":
            ultima_cob[e[3]["cobranca"]["nome"]] = e[0]
    exec_hoje = B.ler(B.ARQ_EXEC, {})
    for chave, prev, tipo, dado in evs:
        feitos[chave] = agora.date().isoformat()
        try:
            if tipo == "cobranca":
                if chave != ultima_cob.get(dado["cobranca"]["nome"]) or agora - prev > MAX_ATRASO_COBRANCA:
                    log.info("Pulando cobrança atrasada/repetida: %s", chave)
                    continue
                log.info("Cobrança: %s", chave)
                await B.cobrar(ctx(app, dado))
            elif tipo == "diario":
                nome, func = dado
                if exec_hoje.get(nome) == prev.date().isoformat():
                    continue
                log.info("Envio diário: %s", chave)
                await B.registrar_envio(nome, func)(ctx(app))
            elif tipo == "lembrete":
                log.info("Lembrete: %s", chave)
                await B.enviar_lembrete(ctx(app, dado))
        except Exception:
            log.exception("Erro no envio %s", chave)
    # esquece marcas com mais de 3 dias
    limite = (agora.date() - timedelta(days=3)).isoformat()
    estado["feitos"] = {k: v for k, v in feitos.items() if v >= limite}


def codigo_novo() -> bool:
    """Alguém subiu arquivos novos no GitHub? Então esta rodada longa termina para a próxima usar o código novo."""
    sha = os.getenv("GITHUB_SHA")
    tok = os.getenv("GITHUB_TOKEN")
    repo = os.getenv("GITHUB_REPOSITORY")
    if not (sha and tok and repo):
        return False
    try:
        import httpx
        r = httpx.get(f"https://api.github.com/repos/{repo}/commits/{os.getenv('GITHUB_REF_NAME') or 'main'}",
                      headers={"Authorization": f"Bearer {tok}", "Accept": "application/vnd.github.sha"}, timeout=15)
        return r.status_code == 200 and r.text.strip() != sha
    except Exception:
        return False


def salvar_no_github():
    """Guarda os dados (criptografados) no ramo "estado" no meio da rodada longa, para não perder nada
    se a rodada for interrompida."""
    import subprocess
    import tempfile
    tok, repo = os.getenv("GITHUB_TOKEN"), os.getenv("GITHUB_REPOSITORY")
    if not (tok and repo):
        return
    try:
        guardar()
        with tempfile.TemporaryDirectory() as d:
            import shutil
            shutil.copy(ARQ_ESTADO, Path(d) / "estado.enc")
            arqs = ["estado.enc"]
            if (PASTA / "todo.enc").exists():
                shutil.copy(PASTA / "todo.enc", Path(d) / "todo.enc")
                arqs.append("todo.enc")
            g = ["git", "-C", d]
            subprocess.run(g + ["init", "-q", "-b", "estado"], check=True)
            subprocess.run(g + ["add"] + arqs, check=True)
            subprocess.run(g + ["-c", "user.name=robo", "-c", "user.email=robo@users.noreply.github.com",
                                "commit", "-q", "-m", "estado"], check=True)
            subprocess.run(g + ["push", "-q", "-f", f"https://x-access-token:{tok}@github.com/{repo}.git", "estado"],
                           check=True, capture_output=True, timeout=60)
    except Exception as e:
        log.warning("Não consegui guardar os dados no meio da rodada: %s", e)


async def ciclo(app, estado):
    """Tudo que o robô faz a cada ~5 min (o que antes era uma rodada inteira)."""
    agora = datetime.now(B.FUSO)
    try:
        await processar_mensagens(app, estado)
        await enviar_marcados(app, estado, agora)
        # rotinas do bar
        try:
            await B.BAR.tick(ctx(app))
        except Exception:
            log.exception("Erro nas rotinas do bar")
        # TO DO: arquivo do dashboard + resumo da manhã
        try:
            await B.TODO.tick(app.bot)
        except Exception:
            log.exception("Erro no TO DO")
        # fila da Tagme + ar-condicionado
        await tique_rapido(app)
        # baixas em atraso (a cada ~10 min)
        ult_v = estado.get("vigiar")
        if not ult_v or agora - datetime.fromisoformat(ult_v) >= timedelta(minutes=9):
            try:
                await B.vigiar_atrasos(ctx(app))
            except Exception:
                log.exception("Erro ao vigiar atrasos")
            estado["vigiar"] = agora.isoformat(timespec="seconds")
            try:
                await B.verificar_declaradas(ctx(app))
            except Exception:
                log.exception("Erro ao conferir baixas declaradas")
        # relatório semanal de atividades pedido ao Leankeep: confere se ficou pronto
        try:
            await B.relatorio_semanal_continuar(ctx(app))
        except Exception:
            log.exception("Erro no relatório semanal")
        # espera tarefas que ficaram rodando (ex.: /testar)
        pend = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
        if pend:
            await asyncio.wait(pend, timeout=240)
    finally:
        estado["ultima"] = agora.isoformat(timespec="seconds")
        estado["msg_cobranca"] = {str(k): v for k, v in list(B.MSG_COBRANCA.items())[-300:]}
        estado["tg_erro"] = B._TG_ULTIMO_ERRO[0]
        B.gravar(ARQ_RODADA, estado)


async def rodada():
    import time as _t
    estado = B.ler(ARQ_RODADA, {})
    B.MSG_COBRANCA.update({int(k): v for k, v in estado.get("msg_cobranca", {}).items()})
    B._TG_ULTIMO_ERRO[0] = float(estado.get("tg_erro", 0))
    token = (os.getenv("TELEGRAM_TOKEN") or "").strip().strip("`'\" ")
    app = B.montar_app(token)
    await app.initialize()
    log.info("Robô @%s | modo %s | Tagme %s | gestor configurado: %s | grupo configurado: %s",
             app.bot.username, B.MODO, "ligada" if B.TG else "desligada",
             "sim" if B.CFG.get("gestor_chat_id") else "NÃO", "sim" if B.CFG.get("grupo_chat_id") else "NÃO")
    gh = B.CFG.get("github") or {}
    # rodada LONGA: fica ouvindo o Telegram o tempo todo (botões respondem na hora) e repete o ciclo a cada
    # 5 min. Termina sozinha depois de ~50 min (ou quando sobem código novo) e o agendamento abre a próxima.
    fim = _t.monotonic() + 60 * int(gh.get("duracao_min", 50))
    intervalo = 60 * int(gh.get("ciclo_min", 5))
    try:
        while True:
            t0 = _t.monotonic()
            await ciclo(app, estado)
            if _t.monotonic() >= fim - 60:
                break
            if codigo_novo():
                log.info("Código novo no GitHub: encerrando esta rodada para a próxima usar a versão nova")
                break
            salvar_no_github()
            espera = max(30, min(intervalo - (_t.monotonic() - t0), fim - _t.monotonic() - 30))
            await escutar(app, estado, int(espera), tique=tique_rapido)
    finally:
        B.gravar(ARQ_RODADA, estado)
        try:
            await app.shutdown()
        except Exception:
            pass


def guardar():
    ARQ_ESTADO.write_bytes(cofre.empacotar(DADOS, SENHA))
    print(f"Estado guardado ({ARQ_ESTADO.stat().st_size // 1024} KB, criptografado)")


if __name__ == "__main__":
    try:
        asyncio.run(rodada())
    finally:
        guardar()
