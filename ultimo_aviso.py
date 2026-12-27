"""Último aviso antes do prazo (26/12, pedido do Pedro): 10 min antes, o robô mostra no grupo o que ainda falta no Leankeep.
O que NÃO pede foto nem leitura ganha o botão "Eu fiz": a pessoa confere a lista, confirma, e o robô baixa.
5 min antes, o que continua aberto e que ALGUÉM JÁ AVISOU que fez (texto no tópico, resposta ou "Baixa realizada") é
baixado pelo robô, com o nome de quem avisou. Sem ninguém avisar, não baixa: vence e aparece para o gestor."""
from __future__ import annotations

import asyncio
import re
from datetime import date, datetime, timedelta
from functools import partial

from telegram import InlineKeyboardButton as Bt
from telegram import InlineKeyboardMarkup as Kb
from telegram.constants import ParseMode

B = None
_MEDICAO = ("LEITURA", "QGBT", "HIDROMETRO")


def setup(m):
    global B
    B = m


def minutos(cob) -> int:
    return 0 if cob.get("so_gestor") else int(cob.get("ultimo_aviso_min", B.CFG.get("ultimo_aviso_min", 0)))


def no_grupo() -> bool:
    """27/12 (Pedro): "não quero que mostre no grupo". Com false, tudo isto vai só para o privado do gestor."""
    return bool(B.CFG.get("ultimo_aviso_grupo", False)) or not B.CFG.get("gestor_chat_id")


def min_auto(cob) -> int:
    return int(cob.get("baixa_auto_min", B.CFG.get("baixa_auto_min", 0))) if minutos(cob) else 0


def envios() -> list:
    if not B or B.MODO != "leankeep":
        return []
    out = []
    for i, cob in enumerate(B.CFG.get("cobrancas", [])):
        if B.vira_meia_noite(cob):
            continue
        dias = tuple(sorted((B.DIAS[d] + 1) % 7 for d in cob.get("dias", B.DIAS.keys())))
        for nome, func, n, fim in (("ultimo", avisar, minutos(cob), min_auto(cob)), ("auto", baixar_avisadas, min_auto(cob), 0)):
            if n:
                t = (datetime.combine(date.today(), B.hora(cob["prazo"])) - timedelta(minutes=n)).timetz()
                # janela curta: não manda "faltam 10 min" depois da hora
                out.append((f"{nome}_{i}", partial(func, cob=cob), t, dias, max(n - fim - 1, 1) / 60))
    return out


# ---------------- quem já avisou que fez ----------------
_NEGA = re.compile(r"\b(NAO|NEM|NUNCA|FALTA|FALTAM|FALTOU|FALTANDO|PENDENTE|PENDENTES|QUASE|VOU|VAMOS|AMANHA|AINDA|EXCETO|MENOS|"
                   r"SEM|SO|SOMENTE|APENAS|METADE|PARTE|SERA|VAI|PRECISA|FAZER|ONTEM)\b")
_SOLTAS = set("""FEITO FEITOS FEITA FEITAS BAIXEI BAIXADO BAIXADOS BAIXADA BAIXADAS BAIXAMOS CONCLUIDO CONCLUIDOS CONCLUIDA CONCLUIDAS
FINALIZADO FINALIZADOS FINALIZADA FINALIZADAS PRONTO PRONTOS PRONTA PRONTAS REALIZADO REALIZADOS REALIZADA REALIZADAS CHECKLIST
CHECKLISTS CHECK LIST LEANKEEP APP TUDO TODOS TODAS TODO TODA JA OK BOM BOA DIA TARDE NOITE HOJE PESSOAL EQUIPE FOI FORAM ESTA ESTAO
DE DA DO DAS DOS E A O AS OS NO NA NOS NAS COM POR AQUI AGORA ATIVIDADE ATIVIDADES""".split())


def _limpo(t: str) -> str:
    return " ".join(re.sub(r"[^A-Z0-9 ]", " ", B.normalizar(t or "").replace("OES", "AO")).split())


def _raiz(w: str) -> str:
    return w[:5] if len(w) > 5 else w.rstrip("S")


def _arq():
    return B.DADOS / "avisos_feito.json"


def anotar(cob, user, texto: str, via: str):
    """Guarda o que a pessoa disse. Frase com "não", "falta", "só", pergunta etc. não conta como feito."""
    if not user or user.is_bot or "?" in (texto or "") or _NEGA.search(_limpo(texto)):
        return
    d = B.ler(_arq(), {})
    d.setdefault(B._chave_decl(cob), []).append({"uid": user.id, "quem": user.full_name, "texto": (texto or "")[:300], "via": via,
                                                 "em": datetime.now(B.FUSO).isoformat(timespec="minutes")})
    corte = (B.hoje() - timedelta(days=5)).isoformat()
    B.gravar(_arq(), {k: v for k, v in d.items() if k[:10] >= corte})


def esquecer(cob):
    """Alguém marcou "Baixa pendente": o que foi dito antes deixa de valer."""
    d = B.ler(_arq(), {})
    if d.pop(B._chave_decl(cob), None):
        B.gravar(_arq(), d)


def aviso_do_plano(cob, plano: str) -> dict | None:
    """Quem avisou que fez ESTE plano. "banheiros feito" não vale para a brinquedoteca; "feito" respondendo à cobrança
    vale para todos; se a frase tem um assunto que não bate com o plano, não vale."""
    no_plano = {_raiz(w) for w in _limpo(plano).split() if w not in _SOLTAS}
    for a in reversed(B.ler(_arq(), {}).get(B._chave_decl(cob), [])):
        assunto = {_raiz(w) for w in _limpo(a["texto"]).split() if w not in _SOLTAS}
        if not assunto or assunto & no_plano:
            return a
    return None


def pede_foto(plano: str, descs, info: dict) -> bool:
    """Foto ou leitura: pela lista do config, pelo nome, ou porque o próprio Leankeep diz que a foto é obrigatória."""
    txt = B.normalizar(" ".join([plano, *descs]))
    if B.ag_foto_obrigatoria(plano, descs) or B.ag_medidores(plano, ["0"] * len(descs), descs) or any(w in txt for w in _MEDICAO):
        return True

    def exige(o):
        return isinstance(o, dict) and any(
            v is True and "foto" in k.lower() and any(w in k.lower() for w in ("obrig", "exig", "requer")) for k, v in o.items())
    return exige(info) or any(exige(a) for a in info.get("atividades", []))


def _consultar(cob, dia: date) -> list[dict]:
    """Planos com algo em aberto AGORA: [{plano, ids, desc, foto}]. O Backlog atrasa; quem dá a palavra final é a
    consulta de baixa do próprio Leankeep (o que já foi baixado não volta)."""
    planos = {}
    for a in B.sem_duplicadas(B.LK.pendentes(dia, dia, B.CFG.get("unidade"))):
        if B.do_plano(a, cob) and a.tarefa_id:
            planos.setdefault(a.plano or "-", []).append(a)
    out = []
    for plano, lst in planos.items():
        info = B.LK.baixa_info([a.tarefa_id for a in lst]) or {}
        vivos = {str(x.get("tarefaId")) for x in info.get("atividades", [])}
        lst = [a for a in lst if str(a.tarefa_id) in vivos]
        if lst:
            desc = [B.legivel(a.descricao) for a in lst]
            out.append({"plano": plano, "ids": [str(a.tarefa_id) for a in lst], "desc": desc, "prazo": cob["prazo"],
                        "foto": pede_foto(plano, desc, info)})
    return out


def _exemplo(plano: str) -> str:
    return " ".join(w for w in B._ag_nome(plano).replace(":", " ").split() if _limpo(w) not in ("CHECKLIST", "")).lower()[:40]


def _nome(p) -> str:
    return f"• {B.esc(B._ag_nome(p['plano'], 60))} ({len(p['ids'])})"


async def avisar(context, cob):
    dia = B.data_ref(cob)
    try:
        planos = await asyncio.wait_for(asyncio.to_thread(_consultar, cob, dia), 180)
    except Exception as e:
        B.log.warning("Último aviso de %s: Leankeep não respondeu: %s", cob["nome"], str(e)[:150])
        return
    fim = B.prazo_dt(cob, dia)
    if fim.tzinfo is None:
        fim = fim.replace(tzinfo=B.FUSO)
    if not planos or datetime.now(B.FUSO) >= fim:
        return
    # o que já avisaram que fizeram não é cobrado de novo: o robô baixa 5 min antes do prazo
    sem = [p for p in planos if not p["foto"] and not (min_auto(cob) and aviso_do_plano(cob, p["plano"]))]
    com = [p for p in planos if p["foto"]]
    if not sem and not com:
        return
    L = [f"🚨 <b>ÚLTIMO AVISO: {B.esc(cob['nome'])}</b>", "", B.tempo_prazo(fim)]
    bts = []
    if sem:
        L += ["", "Falta baixar:"] + [_nome(p) for p in sem]
        if not no_grupo():
            L += ["", "<b>Confirmou com a equipe que foi feito?</b> Toque no botão que eu baixo. Ninguém avisou no tópico que fez."]
        else:
            L += ["", "<b>Já fez e esqueceu de baixar?</b> Toque no botão que eu baixo. Se ainda não fez, dá tempo: faça agora."]
        if min_auto(cob) and no_grupo():
            L.append(f"<i>Também vale escrever aqui, por exemplo: \"{B.esc(_exemplo(sem[0]['plano']))} feito\". Às "
                     f"{fim - timedelta(minutes=min_auto(cob)):%H:%M} eu baixo o que tiver sido avisado.</i>")
        d = B.ler(B.ARQ_AG, {})
        chave = "u" + str(int(datetime.now(B.FUSO).timestamp()))[-7:]
        d.setdefault("listas", {})[chave] = sem
        d["listas"] = dict(list(d["listas"].items())[-20:])
        B.gravar(B.ARQ_AG, d)
        rot = "✅ Eu fiz" if no_grupo() else "✅ Foi feito"
        bts = [[Bt(f"{rot}: {B._ag_nome(p['plano'], 38)} ({len(p['ids'])})", callback_data=f"ag|e|{chave}|{i}")]
               for i, p in enumerate(sem[:12])]
    if com:
        L += ["", "📷 <b>Precisa de foto ou leitura</b> (baixem pelo app):"] + [_nome(p) for p in com]
    if not no_grupo():
        await B.enviar(context.bot, B.CFG["gestor_chat_id"], "\n".join(L), reply_markup=Kb(bts) if bts else None)
        return
    if cob.get("marcar"):
        L += ["", B.marcacoes(cob["marcar"])]
    m = await B.enviar_grupo(context.bot, "\n".join(L), reply_markup=Kb(bts) if bts else None)
    if m is not None:  # quem responder "feito" a esta mensagem está falando desta cobrança
        B.MSG_COBRANCA[m.message_id] = B.CFG["cobrancas"].index(cob)


async def baixar_avisadas(context, cob):
    """5 min antes do prazo: baixa o que alguém avisou que fez e continua aberto. O resto, só avisa."""
    dia, g = B.data_ref(cob), B.CFG.get("gestor_chat_id")
    fim = B.prazo_dt(cob, dia)
    if fim.tzinfo is None:
        fim = fim.replace(tzinfo=B.FUSO)
    if datetime.now(B.FUSO) >= fim:
        return
    try:
        planos = await asyncio.wait_for(asyncio.to_thread(_consultar, cob, dia), 180)
    except Exception as e:
        B.log.warning("Baixa automática de %s: Leankeep não respondeu: %s", cob["nome"], str(e)[:150])
        return
    feitas, faltam, uni = [], [], int(B.ag_cfg().get("unidade_id", 57896))
    for p in planos:
        if p["foto"]:
            continue
        a = aviso_do_plano(cob, p["plano"])
        if not a:
            faltam.append(p)
            continue
        try:
            ex = await asyncio.to_thread(B._ag_executor, a["uid"], uni)
            obs = f"Baixa automática pelo robô: {a['quem']} avisou no Telegram às {a['em'][11:16]} que foi feito ({a['via']})"
            res = await asyncio.wait_for(asyncio.to_thread(
                B.LK.baixar, p["ids"], uni, datetime.now(B.FUSO).replace(tzinfo=None), [(ex, None)], obs), 240)
        except Exception as e:
            B.log.exception("Baixa automática falhou")
            if g:
                await B.enviar(context.bot, g, f"⚠️ {B.esc(a['quem'])} avisou que fez <b>{B.esc(B._ag_nome(p['plano']))}</b>, mas a "
                                               f"baixa automática deu erro. Veja no Leankeep.\n<i>{B.esc(str(e)[:200] or type(e).__name__)}</i>")
            continue
        if res.get("baixadas"):
            feitas.append(f"{_nome(p)}: {B.esc(a['quem'])} avisou às {a['em'][11:16]}")
            d = B.ler(B.ARQ_AG, {})
            d["historico"] = (d.get("historico", []) + [{
                "plano": p["plano"], "ids": res["baixadas"], "quem": a["quem"] + " (automática)", "fotos": 0,
                "em": datetime.now(B.FUSO).isoformat(timespec="minutes")}])[-200:]
            B.gravar(B.ARQ_AG, d)
    if not no_grupo():  # o que falta já foi para o gestor 5 min antes, com o botão
        faltam = []
    if not feitas and not faltam:
        return
    L = [f"🤖 <b>{B.esc(cob['nome'])}</b>", "", B.tempo_prazo(fim)]
    if feitas:
        L += ["", "Baixei no Leankeep o que " + ("vocês avisaram que fizeram:" if no_grupo() else "a equipe avisou que fez:")] + feitas
    if faltam:
        L += ["", "🚨 <b>Ninguém avisou que fez, então não baixei:</b>"] + [_nome(p) for p in faltam]
        if cob.get("marcar"):
            L += ["", B.marcacoes(cob["marcar"])]
    if not no_grupo():
        await B.enviar(context.bot, g, "\n".join(L))
        return
    m = await B.enviar_grupo(context.bot, "\n".join(L))
    if m is not None:  # quem responder "feito" a esta mensagem está falando desta cobrança
        B.MSG_COBRANCA[m.message_id] = B.CFG["cobrancas"].index(cob)
    if g and feitas:
        await B.enviar(context.bot, g, "\n".join(L))


async def eu_fiz(q, bot, d, p):
    """1º toque em "Eu fiz": mostra item por item para a própria pessoa confirmar."""
    try:
        g = d["listas"][p[2]][int(p[3])]
    except Exception:
        await q.answer("Esse aviso é antigo. Use 📲 Baixar no Leankeep.", show_alert=True)
        return
    if B.CONF_DIR.e_conferencia(g["plano"]):  # botão de um aviso antigo
        await B.CONF_DIR.desviar(q, bot)
        return
    u, chat = q.from_user, q.message.chat.id
    for m, x in (d.get("pend") or {}).items():
        if x.get("fiz") and x["ids"] == g["ids"] and x.get("pedido_por") == u.id:
            await q.answer("Já te mostrei a lista. Confirme na mensagem abaixo.", show_alert=True)
            return
    await q.answer()
    L = [f"📋 {B._mencao_usuario(u)}, confira antes de confirmar: <b>{B.esc(B._ag_nome(g['plano']))}</b>", ""]
    L += [f"• {B.esc(x)}" for x in g["desc"][:40]]
    if len(g["desc"]) > 40:
        L.append(f"• … e mais {len(g['desc']) - 40}")
    gestor = str(u.id) == str(B.CFG.get("gestor_chat_id")) and str(chat) == str(u.id)
    L += ["", ("Você confirmou com a equipe que <b>todos</b> estes itens foram feitos hoje?" if gestor else
               "Você fez <b>todos</b> estes itens hoje?") + " A baixa fica registrada com o seu nome.",
          "<i>Se fez só uma parte, volte e baixe pelo app só o que foi feito.</i>"]
    m = await B.enviar(bot, chat, "\n".join(L), reply_to_message_id=q.message.message_id,
                       message_thread_id=q.message.message_thread_id if q.message.is_topic_message else None)
    if m is None:
        return
    d = B.ler(B.ARQ_AG, {})
    d.setdefault("pend", {})[str(m.message_id)] = {
        "plano": g["plano"], "ids": g["ids"], "desc": g["desc"], "fotos": [], "pedido_por": u.id, "quem": u.first_name,
        "foto_obrig": False, "medidores": [], "leituras": {}, "fiz": True, "obs": "Gestor confirmou a execução com a equipe" if gestor else "Execução confirmada no último aviso"}
    d["pend"] = dict(list(d["pend"].items())[-30:])
    B.gravar(B.ARQ_AG, d)
    await bot.edit_message_reply_markup(chat, m.message_id, reply_markup=teclado(m.message_id, len(g["ids"]), gestor))


def teclado(mid, n: int, gestor=False):
    return Kb([[Bt(f"✅ Sim, {'todos feitos' if gestor else 'fiz todos'}. Baixar ({n})", callback_data=f"ag|S|{mid}")],
               [Bt("⬅️ Voltar (não baixar)", callback_data=f"ag|x|{mid}")]])


async def contar_ao_gestor(bot, pend, quem, n: int):
    g = B.CFG.get("gestor_chat_id")
    if g and n and str(quem.id) != str(g):
        await B.enviar(bot, g, f"📲 <b>{B.esc(quem.full_name)}</b> confirmou que fez e baixou pelo último aviso, às "
                               f"{datetime.now(B.FUSO):%H:%M}: {B.esc(B._ag_nome(pend['plano']))} ({n}).")
