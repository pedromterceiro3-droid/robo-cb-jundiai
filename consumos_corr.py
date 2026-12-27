"""Correção de leitura já registrada (27/12, pedido do Pedro): "Deseja fazer alguma correção?" → a pessoa escreve o número
certo numa caixa, confere o antes e o depois, confirma, e o robô corrige no Leankeep e no próprio histórico.
Na GIA o robô não entra: quando o errado é o número da GIA, ele diz o que corrigir lá."""
from __future__ import annotations

import asyncio
import re
from datetime import date, datetime, timedelta

from telegram import ForceReply, InlineKeyboardButton as Bt, InlineKeyboardMarkup as Kb, Update
from telegram.constants import ParseMode
from telegram.ext import CallbackQueryHandler, CommandHandler, ContextTypes

B = None
C = None
_NUM = re.compile(r"\d{1,3}(?:\.\d{3})+,\d{1,2}|\d+,\d{1,2}")
IGUAL = 0.005


def setup(m):
    global B, C
    B, C = m, m.CONSUMOS


def _nome(med) -> str:
    return C.INFO[med][1].split(" ", 1)[1]


def _i(med) -> int:
    return [m[0] for m in C.MEDS].index(med)


def _dd(dia) -> str:
    return f"{date.fromisoformat(dia):%d/%m}"


def _top(msg):
    return msg.message_thread_id if msg.is_topic_message else None


def botao_dia(dia: str):
    """Vai embaixo do resumo das leituras do dia."""
    return Kb([[Bt("✏️ Fazer correção", callback_data=f"cz|N|{dia}")]])


def botao_um(dia: str, med: str):
    return Kb([[Bt("✏️ Corrigir", callback_data=f"cz|m|{dia}|{_i(med)}")]])


def botoes_dif(difs: list):
    return Kb([[Bt(f"✏️ Corrigir {_nome(x['med'])} de {_dd(x['dia'])}", callback_data=f"cz|m|{x['dia']}|{_i(x['med'])}")]
               for x in difs[:10]])


def guardar_dif(mid, difs: list):
    """Para entender quem responde direto ao aviso ("O correto é 223.538,94")."""
    d = C._ler()
    d.setdefault("dif", {})[str(mid)] = difs
    d["dif"] = dict(list(d["dif"].items())[-20:])
    C._gravar(d)


def _kb_dias():
    h = datetime.now(B.FUSO).date()
    dias = [h - timedelta(days=i) for i in range(6)]
    b = [Bt(("Hoje" if i == 0 else "Ontem" if i == 1 else f"{x:%d/%m}"), callback_data=f"cz|D|{x.isoformat()}") for i, x in enumerate(dias)]
    return Kb([b[:3], b[3:], [Bt("⬅️ Voltar", callback_data="cz|x")]])


def _kb_meds(dia, volta="cz|x"):
    return Kb([[Bt(m[1], callback_data=f"cz|m|{dia}|{i}")] for i, m in enumerate(C.MEDS)] + [[Bt("⬅️ Voltar", callback_data=volta)]])


# ------------------------------------------------------------------ Leankeep
def _achar(dia: str, med: str):
    """(tarefa, valor) da leitura já baixada naquele dia, ou (None, None). Roda em thread."""
    import plano_bot
    x = date.fromisoformat(dia)
    for a in B.LK.baixadas(x, x, B.CFG.get("unidade")):
        tid = a.tarefa_id or a.numero
        if any(m["nome"] == med for m in B.ag_medidores(a.plano or "", [tid], [B.legivel(a.descricao)])):
            return tid, plano_bot._valor_medicao(B.LK.medicoes(tid))
    return None, None


def _gravar_lk(tid, valor: float):
    import plano_bot
    if not B.LK.salvar_medicao(tid, valor):
        raise RuntimeError("a atividade não tem campo de medição")
    return plano_bot._valor_medicao(B.LK.medicoes(tid))


# ------------------------------------------------------------------ coerência
def _vizinho(d, med, dia: str, passo: int):
    """(dia, valor) conhecido mais perto, antes (-1) ou depois (+1), até 7 dias. Vale o robô; sem ele, a GIA."""
    g, reg = B.CONS_GIA.dados_gia(d), d.get("reg") or {}
    for i in range(1, 8):
        x = (date.fromisoformat(dia) + timedelta(days=passo * i)).isoformat()
        v = ((reg.get(x) or {}).get(med) or {}).get("valor")
        v = v if v is not None else (g.get(x) or {}).get(med)
        if v is not None:
            return x, v
    return None, None


def incoerente(d, med, dia: str, v: float) -> str:
    hist = C._historico(d, med)
    teto = 1.6 * max(hist) if hist else None
    for passo in (-1, 1):
        x, o = _vizinho(d, med, dia, passo)
        if o is None:
            continue
        cons = round((v - o) * -passo, 2)
        n = abs((date.fromisoformat(dia) - date.fromisoformat(x)).days)
        if cons < -0.05:
            return f"é {'menor' if passo < 0 else 'maior'} que a leitura de {_dd(x)} ({B._fmt_br(o)})"
        if teto and cons / n > teto:
            return f"daria {B._fmt_br(round(cons / n, 2))} {C.INFO[med][3]} por dia em relação a {_dd(x)}, muito acima do normal"
    return ""


# ------------------------------------------------------------------ caixa e cartão
async def pedir(bot, chat, top, user, dia, med):
    d = C._ler()
    atual = ((d.get("reg") or {}).get(dia, {}).get(med) or {}).get("valor")
    gia = (B.CONS_GIA.dados_gia(d).get(dia) or {}).get(med)
    ex = B._fmt_br(atual if atual is not None else gia) if (atual is not None or gia is not None) else C.exemplo(med)
    L = [f"✏️ {B._mencao_usuario(user)}, escreva o número <b>certo</b> de <b>{_nome(med)}</b> do dia <b>{_dd(dia)}</b>, "
         "<b>respondendo esta mensagem</b>."]
    if atual is not None:
        L.append(f"Registrado pelo robô: <code>{B._fmt_br(atual)}</code>")
    if gia is not None:
        L.append(f"Na GIA: <code>{B._fmt_br(gia)}</code>")
    m = await B.enviar(bot, chat, "\n".join(L), message_thread_id=top,
                       reply_markup=ForceReply(selective=True, input_field_placeholder=f"Ex.: {ex}"))
    if m is not None:
        d = C._ler()
        d.setdefault("corr_ped", {})[str(m.message_id)] = {"dia": dia, "med": med}
        d["corr_ped"] = dict(list(d["corr_ped"].items())[-20:])
        C._gravar(d)


async def on_texto(bot, msg, alvo: str) -> bool:
    d = C._ler()
    ped, difs = (d.get("corr_ped") or {}).get(alvo), (d.get("dif") or {}).get(alvo)
    if not ped and not difs:
        return False
    nums = [B._num_br(x) for x in _NUM.findall(msg.text or "")]
    if len(nums) != 1:
        if not ped:
            return False  # comentário qualquer no aviso
        await B.enviar(bot, msg.chat.id, "⚠️ Escreva só o número, com a vírgula. "
                                         f"Ex.: <code>{C.exemplo(ped['med'])}</code>", reply_to_message_id=msg.message_id,
                       message_thread_id=_top(msg))
        return True
    v = nums[0]
    if not ped:  # respondeu direto ao aviso: descobre de qual linha está falando
        cand = [x for x in difs if min(abs(v - x["gia"]), abs(v - x["robo"])) < IGUAL] or (difs if len(difs) == 1 else [])
        if len(cand) != 1:
            await B.enviar(bot, msg.chat.id, "✏️ Esse número é de qual leitura?", reply_to_message_id=msg.message_id,
                           message_thread_id=_top(msg), reply_markup=botoes_dif(cand or difs))
            return True
        ped = cand[0]
    else:
        d["corr_ped"].pop(alvo, None)
        C._gravar(d)
        try:
            await bot.delete_message(msg.chat.id, int(alvo))
        except Exception:
            pass
    await B.reagir(bot, msg, "👍")
    await cartao(bot, msg, ped["dia"], ped["med"], v)
    return True


async def cartao(bot, msg, dia, med, v):
    try:
        tid, lk = await asyncio.wait_for(asyncio.to_thread(_achar, dia, med), 150)
    except Exception as e:
        B.log.warning("Correção: não consultei o Leankeep: %s", str(e)[:150])
        await B.enviar(bot, msg.chat.id, "⚠️ Não consegui consultar o Leankeep agora. Não mudei nada. Tente de novo em alguns minutos.",
                       reply_to_message_id=msg.message_id, message_thread_id=_top(msg))
        return
    d = C._ler()
    rob = ((d.get("reg") or {}).get(dia, {}).get(med) or {}).get("valor")
    gia = (B.CONS_GIA.dados_gia(d).get(dia) or {}).get(med)
    f = B._fmt_br
    difere = lambda x: x is not None and abs(x - v) >= IGUAL
    L = [f"✏️ <b>Correção: {_nome(med)} de {_dd(dia)}</b>", "", f"Número certo: <b>{f(v)}</b> {C.INFO[med][3]}", ""]
    L.append("Leankeep: " + ("não achei essa leitura baixada nesse dia" if tid is None else
                             "sem número gravado → vai ser corrigido" if lk is None else
                             f"{f(lk)} → <b>vai ser corrigido</b>" if difere(lk) else f"{f(lk)} ✅ já está certo"))
    if rob is not None:
        L.append(f"Robô: {f(rob)}" + (" → <b>vai ser corrigido</b>" if difere(rob) else " ✅ já está certo"))
    if gia is not None:
        L.append(f"GIA: {f(gia)}" + (" → <b>corrijam lá</b> (o robô não entra na GIA)" if difere(gia) else " ✅ já está certo"))
    motivo = incoerente(d, med, dia, v)
    if motivo:
        L += ["", f"🚨 <b>Esse número não faz sentido:</b> {motivo}. Só o gestor pode confirmar."]
    muda = (tid is not None and (lk is None or difere(lk))) or difere(rob)
    if not muda:
        L += ["", "Não há nada para mudar no Leankeep."]
        await B.enviar(bot, msg.chat.id, "\n".join(L), reply_to_message_id=msg.message_id, message_thread_id=_top(msg))
        return
    L += ["", "Confirma a correção?"]
    m = await B.enviar(bot, msg.chat.id, "\n".join(L), reply_to_message_id=msg.message_id, message_thread_id=_top(msg))
    if m is None:
        return
    d = C._ler()
    d.setdefault("corr", {})[str(m.message_id)] = {"dia": dia, "med": med, "novo": v, "grave": bool(motivo)}
    d["corr"] = dict(list(d["corr"].items())[-20:])
    C._gravar(d)
    await bot.edit_message_reply_markup(msg.chat.id, m.message_id, reply_markup=Kb([
        [Bt("✅ Sim, corrigir", callback_data=f"cz|S|{m.message_id}")], [Bt("⬅️ Voltar (não mudar)", callback_data="cz|x")]]))


def aplicar_no_robo(d, dia, med, v, quem) -> dict:
    """Troca o valor no histórico e acerta o consumo do dia e do dia seguinte."""
    reg = d.setdefault("reg", {})
    r = (reg.get(dia) or {}).get(med)
    if r and r.get("valor") is not None:
        delta = round(v - r["valor"], 2)
        r.update(valor=v, corrigido=quem)

        def somar(x, q):
            if x and x.get("consumo") is not None:
                x["consumo"] = round(x["consumo"] + q, 2)
                x["por_dia"] = round(x["consumo"] / (x.get("dias") or 1), 2) if x["consumo"] >= 0 else None
        somar(r, delta)
        prox = next((x for x in sorted(reg) if x > dia and med in reg[x]), None)
        if prox:
            somar(reg[prox][med], -delta)
    if med == C.AGUA and dia in (d.get("abre") or {}):
        d["abre"][dia]["valor"] = v
    d.setdefault("correcoes", []).append({"dia": dia, "med": med, "para": v, "quem": quem,
                                          "em": datetime.now(B.FUSO).isoformat(timespec="minutes")})
    d["correcoes"] = d["correcoes"][-100:]
    return d


# ------------------------------------------------------------------ botões
async def botao(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    p = q.data.split("|")
    bot, chat, top = context.bot, q.message.chat.id, _top(q.message)
    if p[1] == "x":
        d = C._ler()
        (d.get("corr") or {}).pop(str(q.message.message_id), None)
        C._gravar(d)
        await q.answer("Nada foi mudado.")
        try:
            await q.message.delete()
        except Exception:
            pass
        return
    if p[1] == "d":
        await q.answer()
        await q.edit_message_text("✏️ Correção de qual dia?", reply_markup=_kb_dias())
        return
    if p[1] in ("N", "D"):
        await q.answer()
        t = f"✏️ <b>Correção de {_dd(p[2])}</b>\nQual medidor?"
        if p[1] == "N":  # veio do resumo: não apaga o resumo
            await B.enviar(bot, chat, t, message_thread_id=top, reply_to_message_id=q.message.message_id, reply_markup=_kb_meds(p[2]))
        else:
            await q.edit_message_text(t, parse_mode=ParseMode.HTML, reply_markup=_kb_meds(p[2], "cz|d"))
        return
    if p[1] == "m":
        await q.answer()
        await pedir(bot, chat, top, q.from_user, p[2], C.MEDS[int(p[3])][0])
        return
    if p[1] != "S":
        return
    mid = p[2]
    if C._GRAVANDO.locked():
        await q.answer("Já estou gravando. Aguarde um instante…")
        return
    async with C._GRAVANDO:
        d = C._ler()
        c = (d.get("corr") or {}).get(mid)
        if not c:
            await q.answer("Essa correção já foi feita ou cancelada.")
            return
        if c["grave"] and not C._gestor(q.from_user.id):
            await q.answer("Esse número está fora do normal. Só o gestor pode confirmar.", show_alert=True)
            return
        await q.answer("Corrigindo…")
        dia, med, v = c["dia"], c["med"], c["novo"]
        antes, feito, erro = None, "", ""
        try:
            tid, antes = await asyncio.wait_for(asyncio.to_thread(_achar, dia, med), 150)
            if tid is None:
                feito = "ℹ️ Não achei essa leitura baixada no Leankeep nesse dia: corrigi só no robô."
            elif antes is not None and abs(antes - v) < IGUAL:
                feito = "✅ O Leankeep já estava com esse número."
            else:
                ficou = await asyncio.wait_for(asyncio.to_thread(_gravar_lk, tid, v), 120)
                if ficou is not None and abs(ficou - v) < IGUAL:
                    feito = "✅ Corrigido no Leankeep. 🔁 Reli lá e está igual."
                else:
                    erro = f"o Leankeep continua com {B._fmt_br(ficou) if ficou is not None else 'outro valor'}"
        except Exception as e:
            B.log.exception("Correção de leitura falhou")
            erro = str(e)[:200] or type(e).__name__
        if erro:  # não muda o robô: senão ele passaria a dizer que está certo o que lá está errado
            await B.enviar(bot, chat, f"⚠️ <b>Não consegui corrigir no Leankeep.</b> Corrijam pelo app: {_nome(med)} de {_dd(dia)} = "
                                      f"<b>{B._fmt_br(v)}</b>.\n<i>{B.esc(erro)}</i>", message_thread_id=top, reply_to_message_id=int(mid))
            return
        quem = q.from_user.full_name
        d = C._ler()
        rob = ((d.get("reg") or {}).get(dia, {}).get(med) or {}).get("valor")
        aplicar_no_robo(d, dia, med, v, quem)
        d["corr"].pop(mid, None)
        C._gravar(d)
        a = B.ler(B.ARQ_AG, {})
        u = (a.get("leituras") or {}).get(med)
        if u and str(u.get("em", ""))[:10] == dia:  # era a última leitura: o próximo consumo parte do número certo
            u.update(valor=v, texto=B._fmt_br(v))
            B.gravar(B.ARQ_AG, a)
        velho = antes if antes is not None else rob
        gia = (B.CONS_GIA.dados_gia(d).get(dia) or {}).get(med)
        L = [f"✏️ <b>{_nome(med)} de {_dd(dia)}</b>: " + (f"{B._fmt_br(velho)} → " if velho is not None else "") + f"<b>{B._fmt_br(v)}</b>",
             feito, f"Corrigido por {B.esc(q.from_user.first_name)} às {datetime.now(B.FUSO):%H:%M}."]
        if gia is not None and abs(gia - v) >= IGUAL:
            L.append(f"⚠️ Na GIA está {B._fmt_br(gia)}: corrijam lá também e postem o print.")
        try:
            await q.edit_message_text(B.limpar_texto("\n".join(L)), parse_mode=ParseMode.HTML)
        except Exception:
            await B.enviar(bot, chat, "\n".join(L), message_thread_id=top)
        g = B.CFG.get("gestor_chat_id")
        if g and str(g) != str(q.from_user.id):
            await B.enviar(bot, g, "\n".join(L))
        if med == C.AGUA:
            await C.alertar_noite(bot, date.fromisoformat(dia))


async def cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    m = update.effective_message
    if not C.no_topico(m):
        await m.reply_text("Mande /corrigir no grupo de Consumos.")
        return
    await B.enviar(context.bot, m.chat.id, "✏️ Correção de qual dia?", message_thread_id=_top(m), reply_markup=_kb_dias())


def registrar_handlers(app):
    app.add_handler(CallbackQueryHandler(botao, pattern=r"^cz\|"))
    app.add_handler(CommandHandler("corrigir", cmd))
