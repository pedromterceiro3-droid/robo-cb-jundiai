"""Batidão pelo privado: o gestor seleciona várias fotos e manda no privado do robô.

Cada foto vira um item (ocorrência) do batidão: o robô pede a descrição (se a foto veio sem legenda),
registra a ocorrência interna (aparece para a equipe no Keepbot) e já abre a escolha de grupo › área ›
prioridade do Leankeep para ela, item por item, com o batidão (auditoria da semana) como primeira opção.
Terminado um item (registrado ou pulado), vem o próximo.

Também: /sem_leankeep – ocorrências em aberto que ainda não foram para o Leankeep, com botão para
registrar como batidão ou ocorrência avulsa.
"""
from __future__ import annotations

import time
from datetime import datetime

from telegram import ForceReply, InlineKeyboardButton as Bt, InlineKeyboardMarkup as Kb, Update
from telegram.constants import ParseMode
from telegram.ext import CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters

B = None
JUNTAR_SEG = 5 * 60  # fotos mandadas em até 5 min entram no mesmo lote


def setup(m):
    global B
    B = m


def _arq():
    return B.DADOS / "batidao_lote.json"


def lote() -> dict:
    return B.ler(_arq(), {})


def gravar(d):
    B.gravar(_arq(), d)


def _gestor(uid) -> bool:
    return str(uid) == str(B.CFG.get("gestor_chat_id"))


def _kb_lote(n):
    return Kb([[Bt(f"🔎 Abrir {n} {'item' if n == 1 else 'itens'} no Batidão", callback_data="bt|ok")],
               [Bt(f"✅ São correções (dar baixa)", callback_data="bt|cor")],
               [Bt("✖️ Descartar estas fotos", callback_data="bt|x")]])


def eh_correcao(leg: str) -> bool:
    t = B.normalizar(leg or "")
    return bool(leg) and (B.eh_resolvido(leg) or any(p in t for p in ("CORRIGID", "CONSERTAD", "BAIXA", "SOLUCIONAD")))


async def receber_foto(update: Update, context: ContextTypes.DEFAULT_TYPE):
    m = update.effective_message
    if not m.photo or not _gestor(update.effective_user.id) or m.reply_to_message:
        return
    if eh_correcao(m.caption or ""):  # 19/12: foto do item já corrigido → dar baixa (Solucionada)
        await cor_adicionar(context.bot, m.chat.id, [{"mid": m.message_id, "file": m.photo[-1].file_id,
                                                      "leg": m.caption or ""}])
        return
    d = lote()
    agora = time.time()
    if not d.get("fotos") or d.get("rodando") or agora - d.get("ult", 0) > JUNTAR_SEG:
        if d.get("rodando") and agora - d.get("ult", 0) <= JUNTAR_SEG * 6:
            # ainda registrando um lote: a foto nova entra no fim da fila
            d["fotos"].append({"mid": m.message_id, "file": m.photo[-1].file_id, "leg": m.caption or "",
                               "em": datetime.now(B.FUSO).isoformat(timespec="seconds")})
            d["ult"] = agora
            gravar(d)
            await m.reply_text(f"➕ Entrou na fila do batidão ({len(d['fotos'])} itens).")
            return
        d = {"fotos": [], "msg": None, "chat": m.chat.id, "thread": m.message_thread_id if m.is_topic_message else None,
             "autor": update.effective_user.full_name or "Gestor"}
    d["fotos"].append({"mid": m.message_id, "file": m.photo[-1].file_id, "leg": m.caption or "",
                       "em": datetime.now(B.FUSO).isoformat(timespec="seconds")})
    d["ult"] = agora
    n = len(d["fotos"])
    txt = (f"📸 <b>{n} foto(s)</b> para o batidão.\nCada foto vira um item no Leankeep: eu peço a descrição "
           "(se não tiver legenda) e você escolhe área e prioridade de cada uma.\n"
           "<i>Mandou mais fotos? Elas entram aqui também. Se forem fotos de itens JÁ CORRIGIDOS, toque em "
           "✅ São correções (ou mande a foto com a legenda \"corrigido\").</i>")
    if d.get("msg"):
        try:
            await context.bot.edit_message_text(B.limpar_texto(txt), d["chat"], d["msg"], parse_mode=ParseMode.HTML,
                                                reply_markup=_kb_lote(n))
            gravar(d)
            return
        except Exception:
            pass
    r = await m.reply_text(B.limpar_texto(txt), parse_mode=ParseMode.HTML, reply_markup=_kb_lote(n))
    d["msg"] = r.message_id
    gravar(d)


async def proximo(bot, chat=None):
    """Começa o próximo item do lote (ou encerra)."""
    d = lote()
    fila = d.get("fila") or []
    chat = chat or d.get("chat")
    thread = d.get("thread")
    kw = {"message_thread_id": thread} if thread else {}
    if not fila:
        if d.get("rodando"):
            feitos = d.get("feitos", [])
            gravar({})
            await bot.send_message(chat, B.limpar_texto(
                "✅ <b>Batidão: lote concluído.</b>\n" + (", ".join(f"#{n}" for n in feitos) if feitos else "nenhum item")
                + " registrado(s). A equipe vê os itens no Keepbot."), parse_mode=ParseMode.HTML, **kw)
        return
    f = fila[0]
    total = d.get("total", len(fila))
    i = total - len(fila) + 1
    if not (f.get("leg") or "").strip():
        if "sug" not in f and B.VISAO.disponivel():  # 19/12: o robô sugere a descrição olhando a foto
            try:
                arq = await bot.get_file(f["file"])
                f["sug"] = await B.VISAO.descrever_ocorrencia(bytes(await arq.download_as_bytearray()))
            except Exception:
                f["sug"] = None
            gravar(d)
        r = await bot.send_message(chat, B.limpar_texto(
            f"✏️ <b>Item {i}/{total}</b>: descreva o problema desta foto.\n<b>Responda esta mensagem</b> "
            "(ex.: \"Rejunte soltando atrás da fritadeira\")."), parse_mode=ParseMode.HTML,
            reply_to_message_id=f["mid"], reply_markup=ForceReply(selective=True), **kw)
        f["pergunta"] = r.message_id
        gravar(d)
        lin = [[Bt("⏭️ Pular esta foto", callback_data="bt|pular")]]
        txt_ou = "Ou:"
        if f.get("sug"):
            lin.insert(0, [Bt(f"✅ Usar a sugestão"[:60], callback_data="bt|usar")])
            txt_ou = B.limpar_texto(f"🤖 Sugestão pela foto: <b>{B.esc(f['sug'])}</b>\nOu:")
        r2 = await bot.send_message(chat, txt_ou, reply_markup=Kb(lin), parse_mode=ParseMode.HTML, **kw)
        f["msg_pular"] = r2.message_id
        gravar(d)
        return
    await abrir_item(bot, d, f, i, total)


async def abrir_item(bot, d, f, i, total):
    dados = B.oc_dados()
    criada = datetime.fromisoformat(f["em"])
    item = {"chat_id": d["chat"], "topico": d.get("thread") or 0, "msg_ids": [f["mid"]],
            "autor": d.get("autor") or "Gestor", "autor_id": int(B.CFG["gestor_chat_id"]),
            "texto": f["leg"].strip(), "foto": True, "foto_file": f["file"], "album": None,
            "criada": criada.isoformat(timespec="minutes"), "ultima_msg": criada.isoformat(timespec="seconds"),
            "resolvida": None, "batidao": True}
    num = await B.oc_registrar(bot, dados, item, oferecer=False)
    d = lote()
    d["fila"][0]["num"] = num
    d.setdefault("feitos", []).append(num)
    gravar(d)
    areas = B.lk_areas()
    kw = {"message_thread_id": d["thread"]} if d.get("thread") else {}
    if not areas:
        await bot.send_message(d["chat"], "⚠️ Para registrar no Leankeep, rode antes /testar_leankeep "
                                          "(carrega os grupos e áreas). O item ficou registrado só no robô.", **kw)
        d["fila"].pop(0)
        gravar(d)
        await proximo(bot)
        return
    bts = [Bt(nome.title(), callback_data=f"lk|a|{num}|{gid}") for gid, (nome, _) in areas.items()]
    linhas = [bts[k:k + 2] for k in range(0, len(bts), 2)]
    linhas.append([Bt("⏭️ Não registrar no Leankeep", callback_data=f"lk|x|{num}")])
    await bot.send_message(d["chat"], B.limpar_texto(
        f"📤 <b>Item {i}/{total} – Ocorrência #{num}</b> (batidão)\n{B.esc(item['texto'][:200])}\n\n"
        "<b>1/3 – Grupo de áreas?</b>"), parse_mode=ParseMode.HTML, reply_to_message_id=f["mid"],
        reply_markup=Kb(linhas), **kw)


async def depois_leankeep(bot, num):
    """Chamado quando o item do lote foi registrado no Leankeep (ou o gestor desistiu dele)."""
    d = lote()
    fila = d.get("fila") or []
    if d.get("rodando") and fila and str(fila[0].get("num")) == str(num):
        fila.pop(0)
        gravar(d)
        await proximo(bot)


async def resposta_descricao(update: Update, context: ContextTypes.DEFAULT_TYPE):
    m = update.effective_message
    d = lote()
    fila = d.get("fila") or []
    if not (d.get("rodando") and fila and m.reply_to_message and m.reply_to_message.message_id == fila[0].get("pergunta")):
        return
    if not _gestor(update.effective_user.id):
        return
    f = fila[0]
    f["leg"] = (m.text or "").strip()
    gravar(d)
    if f.get("msg_pular"):
        try:
            await context.bot.delete_message(d["chat"], f["msg_pular"])
        except Exception:
            pass
    total = d.get("total", len(fila))
    await abrir_item(context.bot, d, f, total - len(fila) + 1, total)


async def botao(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if not _gestor(q.from_user.id):
        await q.answer("Só o gestor.", show_alert=True)
        return
    op = q.data.split("|")[1]
    d = lote()
    await q.answer()
    if op == "x":
        gravar({})
        await q.edit_message_text("Fotos descartadas – nada foi registrado.")
    elif op == "ok":
        if not d.get("fotos"):
            await q.edit_message_text("Esse lote já foi tratado.")
            return
        d.update(rodando=True, fila=list(d["fotos"]), total=len(d["fotos"]), feitos=[])
        gravar(d)
        await q.edit_message_text(B.limpar_texto(f"🔎 Abrindo <b>{d['total']}</b> item(ns) no batidão, um por vez…"),
                                  parse_mode=ParseMode.HTML)
        await proximo(context.bot, q.message.chat.id)
    elif op == "cor":  # 19/12: as fotos do lote são de itens já corrigidos
        fotos = d.get("fotos") or []
        if not fotos or d.get("rodando"):
            await q.edit_message_text("Esse lote já foi tratado.")
            return
        gravar({})
        await q.edit_message_text(B.limpar_texto(f"✅ <b>{len(fotos)} foto(s) de correção.</b> Vou ver qual ocorrência "
                                                 "cada uma resolve…"), parse_mode=ParseMode.HTML)
        await cor_adicionar(context.bot, q.message.chat.id, fotos)
    elif op == "usar":  # 19/12: usar a descrição sugerida pelo robô
        fila = d.get("fila") or []
        if not fila or not fila[0].get("sug"):
            return
        f = fila[0]
        f["leg"] = f["sug"]
        gravar(d)
        try:
            await q.edit_message_text(B.limpar_texto(f"✏️ Descrição: <b>{B.esc(f['leg'])}</b>"), parse_mode=ParseMode.HTML)
        except Exception:
            pass
        total = d.get("total", len(fila))
        await abrir_item(context.bot, d, f, total - len(fila) + 1, total)
    elif op == "pular":
        fila = d.get("fila") or []
        if fila:
            fila.pop(0)
            gravar(d)
        try:
            await q.edit_message_text("⏭️ Foto pulada.")
        except Exception:
            pass
        await proximo(context.bot)


# ------------------------------------------------------------------ 19/12: foto da correção → Solucionada
def _arq_cor():
    return B.DADOS / "batidao_correcoes.json"


def _abertas_lk() -> list[dict]:
    """Ocorrências do robô que estão no Leankeep e ainda não foram solucionadas (mais recentes primeiro)."""
    return sorted([o for o in B.oc_dados()["itens"].values()
                   if (o.get("leankeep") or {}).get("numero")
                   and o["leankeep"].get("status") not in ("Solucionada", "Excluída no Leankeep")],
                  key=lambda o: -o["num"])


async def cor_adicionar(bot, chat, fotos: list[dict]):
    c = B.ler(_arq_cor(), {})
    fila = c.get("fila") or []
    rodando = bool(fila)
    fila += [{"mid": f["mid"], "file": f["file"], "leg": f.get("leg", "")} for f in fotos]
    c.update(fila=fila, chat=chat)
    B.gravar(_arq_cor(), c)
    if not rodando:
        await cor_proximo(bot)
    else:
        await bot.send_message(chat, f"➕ Entrou na fila de correções ({len(fila)}).")


async def cor_proximo(bot):
    c = B.ler(_arq_cor(), {})
    fila = c.get("fila") or []
    if not fila:
        return
    f, chat = fila[0], c["chat"]
    abertas = _abertas_lk()
    if not abertas:
        c["fila"] = []
        B.gravar(_arq_cor(), c)
        await bot.send_message(chat, "Não há ocorrências do robô em aberto no Leankeep para dar baixa. "
                                     "Para outra, use /seguimento NÚMERO e responda com a foto.")
        return
    sug = None
    if B.VISAO.disponivel():
        try:
            arq = await bot.get_file(f["file"])
            nova = bytes(await arq.download_as_bytearray())
            cands = []
            for o in abertas[:12]:
                foto = None
                if o.get("foto_file") and sum(1 for x in cands if x.get("foto")) < 8:
                    try:
                        fo = await bot.get_file(o["foto_file"])
                        foto = bytes(await fo.download_as_bytearray())
                    except Exception:
                        foto = None
                cands.append({"num": str(o["num"]), "texto": (o.get("texto") or "")[:150], "foto": foto})
            sug = await B.VISAO.identificar_resolucao(nova, cands)
        except Exception:
            B.log.info("Correção: identificação pela foto falhou", exc_info=True)
    f["sug"] = sug
    B.gravar(_arq_cor(), c)
    await _cor_tela(bot, chat, f, abertas)


def _rot(o) -> str:
    return f"#{o['num']} {(o.get('texto') or 'só foto')[:40]} ({o['leankeep']['numero']})"


async def _cor_tela(bot, chat, f, abertas, editar=None, lista=False):
    sug = f.get("sug") or {}
    o = None if lista else next((x for x in abertas if str(x["num"]) == str(sug.get("num"))), None)
    if o:
        txt = (f"🤖 Esta foto parece a <b>{B.esc(_rot(o))}</b>."
               + (f"\n<i>{B.esc(sug['motivo'])}</i>" if sug.get("motivo") else "")
               + ("" if sug.get("corrigido") else "\n⚠️ Na foto, o problema <b>não parece corrigido</b>: confira."))
        linhas = [[Bt("✅ Dar Solucionada no Leankeep", callback_data=f"cr|s|{o['num']}")],
                  [Bt("🔎 É outra", callback_data="cr|o"), Bt("⏭️ Pular", callback_data="cr|p")]]
    else:
        txt = "🔎 <b>Qual ocorrência esta foto resolve?</b>"
        linhas = [[Bt(_rot(x)[:60], callback_data=f"cr|s|{x['num']}")] for x in abertas[:12]]
        linhas.append([Bt("⏭️ Pular esta foto", callback_data="cr|p")])
        if lista and sug.get("num"):
            linhas.append([Bt("⬅️ Voltar à sugestão", callback_data="cr|v")])
    if editar:
        await editar.edit_message_text(B.limpar_texto(txt), parse_mode=ParseMode.HTML, reply_markup=Kb(linhas))
    else:
        await bot.send_message(chat, B.limpar_texto(txt), parse_mode=ParseMode.HTML, reply_markup=Kb(linhas),
                               reply_to_message_id=f["mid"])


async def botao_cor(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if not _gestor(q.from_user.id):
        await q.answer("Só o gestor.", show_alert=True)
        return
    p = q.data.split("|")
    c = B.ler(_arq_cor(), {})
    fila = c.get("fila") or []
    if not fila:
        await q.answer("Essa foto já foi tratada.")
        return
    f = fila[0]
    await q.answer()
    if p[1] == "o":  # escolher outra
        await _cor_tela(context.bot, c["chat"], f, _abertas_lk(), editar=q, lista=True)
        return
    if p[1] == "v":
        await _cor_tela(context.bot, c["chat"], f, _abertas_lk(), editar=q)
        return
    fila.pop(0)
    B.gravar(_arq_cor(), c)
    if p[1] == "p":
        try:
            await q.edit_message_text("⏭️ Foto pulada.")
        except Exception:
            pass
    elif p[1] == "s":
        import legado
        num = p[2]
        try:
            await q.edit_message_text(B.limpar_texto(f"✅ Foto da correção da <b>#{num}</b>. Confira e grave:"),
                                      parse_mode=ParseMode.HTML)
        except Exception:
            pass
        B._sg_extra(num, foto_file=f["file"])
        await B.sg_confirmar(context.bot, c["chat"], num, legado.SOLUCIONADA)
    await cor_proximo(context.bot)


# ------------------------------------------------------------------ ocorrências antigas → Leankeep
async def cmd_sem_leankeep(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Ocorrências em aberto que ainda não foram para o Leankeep (toque para registrar)."""
    m = update.effective_message
    if not _gestor(update.effective_user.id):
        await m.reply_text("Só o gestor pode usar este comando.")
        return
    abertas = sorted([o for o in B.oc_dados()["itens"].values() if not o.get("resolvida")
                      and not (o.get("leankeep") and not str(o["leankeep"].get("numero", "")).startswith("SALVA"))],
                     key=lambda o: -o["num"])
    if not abertas:
        await m.reply_text("✅ Todas as ocorrências em aberto já estão no Leankeep.")
        return
    linhas = [[Bt(f"#{o['num']} {(o.get('texto') or 'só foto')[:34]}", callback_data=f"lk|g|{o['num']}")]
              for o in abertas[:25]]
    await m.reply_text(B.limpar_texto(
        f"📤 <b>{len(abertas)} ocorrência(s) em aberto ainda fora do Leankeep</b>\n"
        "Toque numa para registrar: no fim você escolhe <b>Batidão</b> (auditoria da semana) ou "
        "<b>ocorrência avulsa</b>." + ("\n<i>Mostrando as 25 mais recentes.</i>" if len(abertas) > 25 else "")),
        parse_mode=ParseMode.HTML, reply_markup=Kb(linhas))


def registrar_handlers(app):
    app.add_handler(CallbackQueryHandler(botao, pattern=r"^bt\|"))
    app.add_handler(CallbackQueryHandler(botao_cor, pattern=r"^cr\|"))
    app.add_handler(CommandHandler(["sem_leankeep", "leankeep_pendentes"], cmd_sem_leankeep))
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & filters.PHOTO, receber_foto), group=6)
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & filters.TEXT & filters.REPLY & ~filters.COMMAND,
                                   resposta_descricao), group=7)
