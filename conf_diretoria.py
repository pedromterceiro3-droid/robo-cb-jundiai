"""Conferência da diretoria (25/12, pedido do Pedro): às 19:00 o robô confere se as outras atividades do dia foram
baixadas no Leankeep. Só com tudo feito ele oferece a baixa da conferência, no privado do gestor.
Faltando alguma, ele mostra quais e volta a conferir sozinho a cada 30 min até 23:30.
A baixa sai com o toque do gestor ou, se ele esquecer, sozinha a partir de `baixa_automatica` (20:00), sempre
conferindo tudo de novo na hora. O botão "Não baixar sozinho hoje" segura a automática."""
from __future__ import annotations

import asyncio
from datetime import date, datetime

from telegram import InlineKeyboardButton as Bt
from telegram import InlineKeyboardMarkup as Kb
from telegram import Update
from telegram.constants import ParseMode
from telegram.ext import CallbackQueryHandler, CommandHandler, ContextTypes

B = None
RECONFERIR = ["19:30", "20:00", "20:30", "21:00", "21:30", "22:00", "22:30", "23:00", "23:30"]
_BAIXANDO = asyncio.Lock()


def setup(m):
    global B
    B = m


def cobranca():
    return next((c for c in B.CFG.get("cobrancas", []) if c.get("conferir_antes")), None)


def _arq():
    return B.DADOS / "conf_diretoria.json"


def _marcar(dia: date, **k):
    d = B.ler(_arq(), {})
    d.setdefault(dia.isoformat(), {}).update(k)
    B.gravar(_arq(), dict(sorted(d.items())[-15:]))


def _estado(dia: date) -> dict:
    return B.ler(_arq(), {}).get(dia.isoformat()) or {}


def _agora():
    return datetime.now(B.FUSO).replace(tzinfo=None)


def _da_conferencia(a, cob) -> bool:
    return any(B.normalizar(p) in B.normalizar(a.plano) for p in cob.get("palavras", []))


def e_conferencia(plano: str) -> bool:
    cob = cobranca() if B else None
    return bool(cob) and any(B.normalizar(p) in B.normalizar(plano) for p in cob.get("palavras", []))


async def desviar(q, bot):
    """Tentaram baixar a conferência pelo menu comum: só o diretor, no privado, e depois de conferir as outras."""
    if str(q.from_user.id) != str(B.CFG.get("gestor_chat_id")):
        await q.answer("A conferência da diretoria é baixada só pelo diretor.", show_alert=True)
        return
    await q.answer("Vou conferir as outras antes. Veja no seu privado.")
    await conferir(bot, _agora().date())


def pode_depois(a) -> bool:
    """25/12 (regra do Pedro): SÓ os três fechamentos podem ser baixados depois da diretoria. Compara o nome INTEIRO
    do plano, para "limpeza dos exaustores", por exemplo, não passar por engano."""
    return B.normalizar(a.plano).strip() in {B.normalizar(p).strip() for p in cobranca().get("podem_depois", [])}


def _consultar(dia: date):
    """(itens da conferência em aberto, faltam, para depois), cruzando três consultas do Leankeep.
    Na dúvida (uma diz feito, outra diz pendente), conta como pendente. Se uma falhar, o erro sobe e nada é baixado."""
    cob, uni = cobranca(), B.CFG.get("unidade")
    agenda = B.LK.agenda(dia, False, uni)
    back = B.sem_duplicadas(B.LK.pendentes(dia, dia, uni))
    planos_ag = {B.normalizar(a.plano).strip() for a in agenda}
    por_plano = {}
    for a in back:
        por_plano.setdefault(B.normalizar(a.plano).strip(), []).append(a)
    abertas = []
    for plano, lst in por_plano.items():
        info = B.LK.baixa_info([a.tarefa_id for a in lst])  # só leitura: quais ainda aceitam baixa neste instante
        ids = {str(x["tarefaId"]) for x in info.get("atividades", [])}
        vivas = [a for a in lst if str(a.tarefa_id) in ids]
        abertas += vivas or (lst if plano in planos_ag else [])
    abertas += [a for a in B.sem_duplicadas(agenda) if B.normalizar(a.plano).strip() not in por_plano]
    meus = [a for a in abertas if _da_conferencia(a, cob)]
    outras = [a for a in abertas if not _da_conferencia(a, cob)]
    return meus, [a for a in outras if not pode_depois(a)], [a for a in outras if pode_depois(a)]


async def situacao(dia: date):
    return await asyncio.wait_for(asyncio.to_thread(_consultar, dia), 240)


def _por_plano(ativs) -> list[str]:
    c = {}
    for a in ativs:
        c[a.plano] = c.get(a.plano, 0) + 1
    return [f"• {B.esc(B._ag_nome(p, 60))}" + (f" ({n})" if n > 1 else "") for p, n in c.items()]


def _auto() -> str:
    return str((cobranca() or {}).get("baixa_automatica") or "")


def _aviso_auto(dia: date) -> str:
    h = _auto()
    if not h:
        return ""
    if _estado(dia).get("segurar"):
        return "\n\n✋ Hoje não vou baixar sozinho. Só com o seu toque."
    if _agora().strftime("%H:%M") < h and dia == _agora().date():
        return f"\n\n⏰ Se você não baixar até as {h}, eu baixo sozinho, desde que as outras estejam feitas."
    return "\n\n⏰ Assim que as outras estiverem feitas, eu baixo sozinho (confiro a cada 30 min, até 23:30)."


def _botoes(dia: date, pronto: bool, n: int = 0):
    x = f"{dia:%Y%m%d}"
    ls = [[Bt(f"✅ Baixar a conferência ({n})", callback_data=f"cd|s|{x}")]] if pronto else []
    ls.append([Bt("🔄 Conferir de novo", callback_data=f"cd|r|{x}")])
    if _auto():
        seg = _estado(dia).get("segurar")
        ls.append([Bt("▶️ Voltar a baixar sozinho hoje" if seg else "✋ Não baixar sozinho hoje",
                      callback_data=f"cd|{'l' if seg else 'h'}|{x}")])
    return Kb(ls)


def montar(dia: date, meus, faltam, depois):
    if not meus:
        return f"✅ <b>Conferência da diretoria de {dia:%d/%m}</b>: nada em aberto no Leankeep.", None
    tarde = "\n\n<i>Podem ficar para depois: " + ", ".join(
        sorted({B.esc(B._ag_nome(a.plano, 60)) for a in depois})) + ".</i>" if depois else ""
    if faltam:
        return ("\n".join([f"⏳ <b>Conferência da diretoria de {dia:%d/%m}: ainda não dá para baixar</b>", "",
                           "Falta baixar no Leankeep:"] + _por_plano(faltam))
                + tarde + (_aviso_auto(dia) or "\n\nVou conferindo a cada 30 min e aviso quando estiver tudo feito.")), _botoes(dia, False)
    return ("\n".join([f"✅ <b>Conferência da diretoria de {dia:%d/%m}: pode baixar</b>", "",
                       "As outras atividades do dia estão baixadas no Leankeep.", "",
                       f"Itens da conferência ({len(meus)}):"] + B.bloco_atividades(meus, {}, limite=20))
            + tarde + _aviso_auto(dia)), _botoes(dia, True, len(meus))


async def conferir(bot, dia: date, so_se_pronto=False):
    g = B.CFG.get("gestor_chat_id")
    if not g or not cobranca():
        return
    try:
        meus, faltam, depois = await situacao(dia)
    except Exception as e:
        B.log.warning("Conferência da diretoria: consulta falhou: %s", str(e)[:150])
        if not so_se_pronto:
            await B.enviar(bot, g, "⚠️ Não consegui consultar o Leankeep para a <b>Conferência da diretoria</b>. "
                                   "Tento de novo em 30 min.", reply_markup=_botoes(dia, False))
        return
    if so_se_pronto and (faltam or not meus):
        return
    texto, kb = montar(dia, meus, faltam, depois)
    await B.enviar(bot, g, texto, reply_markup=kb)
    if meus and not faltam:
        _marcar(dia, avisado=True)  # já ofereci a baixa: não repete o cartão


async def _baixar(meus, telegram_id, obs: str) -> dict:
    uni = int(B.ag_cfg().get("unidade_id", 57896))
    ex = await asyncio.to_thread(B._ag_executor, telegram_id, uni)
    return await asyncio.wait_for(asyncio.to_thread(
        B.LK.baixar, [a.tarefa_id for a in meus], uni, _agora(), [(ex, None)], obs), 240)


async def baixa_sozinha(bot, dia: date, hora_job: str):
    """Rede de segurança: o gestor esqueceu. Mesma conferência do botão; qualquer pendência ou erro = não baixa."""
    g = B.CFG.get("gestor_chat_id")
    if not g:
        return
    ultima = hora_job == RECONFERIR[-1]
    fim = "\nFoi a última tentativa de hoje." if ultima else "\nTento de novo em 30 min."
    async with _BAIXANDO:
        if _estado(dia).get("baixada") or _estado(dia).get("segurar"):
            return
        try:
            meus, faltam, depois = await situacao(dia)
        except Exception as e:
            B.log.warning("Conferência da diretoria: consulta falhou: %s", str(e)[:150])
            if ultima or hora_job == _auto():
                await B.enviar(bot, g, "⚠️ Não consegui consultar o Leankeep, então <b>não baixei</b> a Conferência da "
                                       "diretoria." + fim, reply_markup=_botoes(dia, False))
            return
        if not meus:
            return
        if faltam or not all(a.tarefa_id for a in meus):
            if ultima or hora_job == _auto():
                L = _por_plano(faltam) or ["• o Leankeep ainda não mostrou todos os itens da conferência"]
                await B.enviar(bot, g, "⏳ <b>Não baixei a Conferência da diretoria.</b> Falta no Leankeep:\n"
                               + "\n".join(L) + "\n" + fim, reply_markup=_botoes(dia, False))
            return
        try:
            # a observação diz a verdade: foi o robô, não uma conferência pessoal
            res = await _baixar(meus, int(g), "Baixa automática pelo robô, após verificar no Leankeep que as demais "
                                              "atividades do dia estavam baixadas")
        except Exception as e:
            B.log.exception("Conferência da diretoria: baixa automática falhou")
            await B.enviar(bot, g, "⚠️ Tentei baixar a <b>Conferência da diretoria</b> e deu erro." + fim
                           + f"\n<i>{B.esc(str(e)[:200] or type(e).__name__)}</i>", reply_markup=_botoes(dia, True, len(meus)))
            return
        _marcar(dia, baixada=True)
        n = len(res.get("baixadas") or [])
        if n:
            await B.enviar(bot, g, f"🤖 Baixei sozinho a <b>Conferência da diretoria de {dia:%d/%m}</b> às {_agora():%H:%M} "
                                   f"({n} atividade{'s' if n != 1 else ''}). As outras estavam feitas no Leankeep.")


async def job_reconferir(context: ContextTypes.DEFAULT_TYPE):
    """A cada 30 min depois das 19:00. Antes de `baixa_automatica`: só avisa quando ficar pronto. Depois: baixa."""
    ag = _agora()
    dia, cob = ag.date(), cobranca()
    if not cob or not B.roda_hoje(cob, dia) or _estado(dia).get("baixada"):
        return
    hora_job = max((h for h in RECONFERIR if h <= ag.strftime("%H:%M")), default="")
    if _auto() and hora_job >= _auto() and not _estado(dia).get("segurar"):
        await baixa_sozinha(context.bot, dia, hora_job)
    elif not _estado(dia).get("avisado"):
        await conferir(context.bot, dia, so_se_pronto=True)


def envios():
    if not cobranca() or B.MODO != "leankeep":
        return []
    return [(f"conf_diretoria_{h.replace(':', '')}", job_reconferir, B.hora(h), B.TODOS_DIAS, 0.4) for h in RECONFERIR]


async def botao(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if str(q.from_user.id) != str(B.CFG.get("gestor_chat_id")):
        await q.answer("Só o diretor pode baixar a conferência.", show_alert=True)
        return
    _, acao, x = q.data.split("|")
    dia = datetime.strptime(x, "%Y%m%d").date()
    if acao == "s":  # 1º toque: confirma
        await q.answer()
        await q.edit_message_reply_markup(Kb([[Bt("✅ Sim, conferi. Baixar agora", callback_data=f"cd|S|{x}")],
                                              [Bt("⬅️ Voltar", callback_data=f"cd|r|{x}")]]))
        return
    if acao in ("h", "l"):  # segurar / liberar a baixa automática de hoje
        _marcar(dia, segurar=acao == "h")
        acao = "r"
    if _BAIXANDO.locked():
        await q.answer("Já estou baixando…")
        return
    async with _BAIXANDO:
        await q.answer("Conferindo no Leankeep…")
        try:
            meus, faltam, depois = await situacao(dia)
        except Exception as e:
            await B.enviar(context.bot, q.message.chat.id, "⚠️ Não consegui consultar o Leankeep agora. Não baixei nada.\n"
                                                          f"<i>{B.esc(str(e)[:150] or type(e).__name__)}</i>")
            return
        if acao == "S" and meus and not faltam and all(a.tarefa_id for a in meus):
            try:
                res = await _baixar(meus, q.from_user.id, f"Conferência feita por {q.from_user.full_name} pelo Telegram, "
                                                          "com as demais atividades do dia baixadas")
            except Exception as e:
                B.log.exception("Conferência da diretoria: baixa falhou")
                await B.enviar(context.bot, q.message.chat.id,
                               "⚠️ Não consegui baixar a <b>Conferência da diretoria</b>. Veja no Leankeep antes de tentar de novo.\n"
                               f"<i>{B.esc(str(e)[:200] or type(e).__name__)}</i>", reply_markup=_botoes(dia, True, len(meus)))
                return
            _marcar(dia, baixada=True)
            n = len(res.get("baixadas") or [])
            texto = (f"✅ <b>Conferência da diretoria de {dia:%d/%m}</b>: "
                     + ("já estava baixada no Leankeep." if res.get("ja_baixadas") else
                        f"baixada no Leankeep às {_agora():%H:%M} ({n} atividade{'s' if n != 1 else ''})."))
            kb = None
        else:
            texto, kb = montar(dia, meus, faltam, depois)
        try:
            await q.edit_message_text(B.limpar_texto(texto), parse_mode=ParseMode.HTML, reply_markup=kb)
        except Exception as e:
            if "not modified" not in str(e).lower():
                await B.enviar(context.bot, q.message.chat.id, texto, reply_markup=kb)


async def cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if str(update.effective_user.id) != str(B.CFG.get("gestor_chat_id")):
        return
    if B.MODO != "leankeep":
        await update.effective_message.reply_text("O robô está sem acesso ao Leankeep.")
        return
    await conferir(context.bot, _agora().date())


def registrar_handlers(app):
    app.add_handler(CallbackQueryHandler(botao, pattern=r"^cd\|"))
    app.add_handler(CommandHandler("conferencia", cmd))
