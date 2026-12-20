"""iFood no Telegram (roda na NUVEM; quem mexe no portal é o notebook — ver ifood_local.py).

/ifood   painel das lojas de Jundiaí no iFood:
         • CB Jundiaí (entrega própria): tempo −10/−5/+5/+10/+20, taxa −R$1/+R$1/+R$2, voltar ao padrão
         • CB Express e Dani (Entrega Parceira): só consulta (o iFood define tempo e taxa)
Toda mudança pede confirmação. Quem usa: o gestor e quem estiver em [ifood] autorizados no config.toml.
"""
from __future__ import annotations

import asyncio
import time
from datetime import datetime, timezone

from telegram import InlineKeyboardButton as Bt, InlineKeyboardMarkup as Kb, Update
from telegram.constants import ParseMode
from telegram.ext import CallbackQueryHandler, CommandHandler, ContextTypes

B = None
_CACHE = None
VALIDADE_MIN = 25
ALTERAVEL = "1641213"
ORDEM = ["1641213", "3620540", "3620539"]
NOMES = {"1641213": "Coco Bambu Jundiaí", "3620540": "Coco Bambu Express Jundiaí",
         "3620539": "Dani Cozinha Brasileira Jundiaí"}


def setup(modulo_bot):
    global B
    B = modulo_bot


def _arq(nome):
    return B.DADOS / nome


def _cfg() -> dict:
    return B.CFG.get("ifood") or {}


def pode_usar(uid) -> bool:
    ok = {str(B.CFG.get("gestor_chat_id"))} | {str(x) for x in (_cfg().get("autorizados") or [])}
    return str(uid) in ok


def retrato() -> dict:
    global _CACHE
    from tagme_local import TagmeCache
    if _CACHE is None:
        _CACHE = TagmeCache()
    d = _CACHE.baixar(max_idade_seg=25)
    i = d.get("ifood")
    if not i:
        raise RuntimeError("o notebook da loja ainda não mandou dados do iFood (falta subir a versão nova)")
    ger = datetime.fromisoformat(i["gerado"])
    if (datetime.now(timezone.utc) - ger).total_seconds() / 60 > VALIDADE_MIN:
        raise RuntimeError(f"dados do iFood parados desde {ger.astimezone(B.FUSO):%d/%m %H:%M}: "
                           "o notebook da loja parece desligado")
    return i


def _faixa(vals, fmt) -> str:
    if not vals:
        return "?"
    a, b = min(vals), max(vals)
    return fmt(a) if a == b else f"{fmt(a)} a {fmt(b)}"


def _rs(v) -> str:
    return "R$ " + f"{v:.2f}".replace(".", ",")


def texto_painel(i: dict | None, erro: str = "") -> str:
    L = ["🛵 <b>iFood – lojas de Jundiaí</b>", ""]
    if erro:
        L += [f"⚠️ {B.esc(erro)}", ""]
    if i:
        if i.get("login") == "precisa":
            L += ["🔑 <b>O iFood pediu login de novo.</b> No notebook da loja, rode o <b>ENTRAR_NO_IFOOD</b>.", ""]
        elif i.get("login") == "verificacao":
            L += ["🧩 <b>O iFood pediu a verificação “clique e segure”.</b> No notebook da loja, rode o "
                  "<b>ENTRAR_NO_IFOOD</b> e faça a verificação.", ""]
        elif i.get("erro"):
            L += [f"⚠️ {B.esc(str(i['erro'])[:200])}", ""]
        lojas = i.get("lojas") or {}
        for lid in ORDEM:
            l = lojas.get(lid)
            nome = NOMES[lid]
            if not l:
                L += [f"<b>{nome}</b>: ainda sem leitura", ""]
                continue
            tempos = [x["tempo"] for x in l.get("linhas", [])]
            taxas = [x["taxa"] for x in l.get("linhas", [])]
            tipo = "entrega própria" if lid == ALTERAVEL else "Entrega Parceira (o iFood define) · só consulta"
            L.append(f"<b>{nome}</b> – {tipo}")
            if l.get("situacao"):
                L.append(f"• {B.esc(l['situacao'])}")
            L.append(f"• Tempo: <b>{_faixa(tempos, lambda v: f'{v} min')}</b>")
            L.append(f"• Taxa: <b>{_faixa(taxas, _rs)}</b>")
            if l.get("aviso"):
                L.append(f"• ⚠️ {B.esc(l['aviso'])}")
            try:
                L.append(f"• lido às {datetime.fromisoformat(l['lido']).astimezone(B.FUSO):%H:%M}")
            except Exception:
                pass
            L.append("")
    return "\n".join(L).rstrip()


def kb_painel():
    return Kb([
        [Bt("−10 min", callback_data="if|c|t|-2"), Bt("−5", callback_data="if|c|t|-1"),
         Bt("+5", callback_data="if|c|t|1"), Bt("+10", callback_data="if|c|t|2"),
         Bt("+20", callback_data="if|c|t|4")],
        [Bt("Taxa −R$1", callback_data="if|c|x|-1"), Bt("+R$1", callback_data="if|c|x|1"),
         Bt("+R$2", callback_data="if|c|x|2")],
        [Bt("↩️ Voltar ao tempo/taxa padrão", callback_data="if|c|p|0")],
        [Bt("📸 Foto do portal", callback_data="if|foto"), Bt("📋 Tabela por raio", callback_data="if|tab")],
        [Bt("🔄 Atualizar agora", callback_data="if|ler"), Bt("⬅️ Voltar", callback_data="if|fim")],
    ])


def texto_tabela(i: dict) -> str:
    L = ["📋 <b>Tabela por raio</b>", ""]
    for lid in ORDEM:
        l = (i.get("lojas") or {}).get(lid)
        if not l:
            continue
        L.append(f"<b>{NOMES[lid]}</b>")
        L += [f"• {B.esc(x['raio'])}: {x['tempo']} min · {_rs(x['taxa'])}" for x in l.get("linhas", [])]
        L.append("")
    if len(L) == 2:
        L.append("Ainda sem leitura das lojas. Toque em 🔄 Atualizar agora e espere 1–3 minutos.")
    return "\n".join(L).rstrip()


async def enviar_fotos(bot, chat, i: dict, lojas: list, topico=None) -> int:
    """Manda o recorte "Tempo e taxa" do portal de cada loja (tirado pelo notebook na última leitura)."""
    import base64
    import io
    from telegram import InputMediaPhoto
    midias = []
    for lid in lojas:
        l = (i.get("lojas") or {}).get(lid) or {}
        if not l.get("foto"):
            continue
        try:
            hora = datetime.fromisoformat(l["lido"]).astimezone(B.FUSO).strftime("%d/%m %H:%M")
        except Exception:
            hora = "?"
        leg = f"🛵 {NOMES[lid]} – portal do iFood às {hora}"
        if l.get("aviso"):
            leg += f"\n⚠️ {l['aviso']}"
        midias.append(InputMediaPhoto(io.BytesIO(base64.b64decode(l["foto"])), caption=leg[:1024]))
    if not midias:
        return 0
    extra = {"message_thread_id": topico} if topico else {}
    if len(midias) == 1:
        await bot.send_photo(chat, midias[0].media, caption=midias[0].caption, **extra)
    else:
        await bot.send_media_group(chat, midias, **extra)
    return len(midias)


def descrever(acao: str, n: int) -> str:
    if acao == "t":
        return f"{'+' if n > 0 else '−'}{abs(n) * 5} min no tempo de entrega (todos os raios)"
    if acao == "x":
        return f"{'+' if n > 0 else '−'}R$ {abs(n)} na taxa de entrega (todos os raios)"
    return "voltar a tabela ao padrão (40 a 70 min, taxa R$ 0, R$ 20 no raio 10–20 km)"


async def _mostrar(q, texto, kb):
    try:
        await q.edit_message_text(B.limpar_texto(texto), parse_mode=ParseMode.HTML, reply_markup=kb)
    except Exception as e:
        if "not modified" not in str(e).lower():
            raise


async def cmd_ifood(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id if update.effective_user else None
    if not pode_usar(uid):
        await update.effective_message.reply_text("O painel do iFood é só para o gestor.")
        return
    try:
        i = await asyncio.to_thread(retrato)
        t = texto_painel(i)
    except Exception as e:
        t = texto_painel(None, str(e))
    await update.effective_message.reply_text(B.limpar_texto(t), parse_mode=ParseMode.HTML, reply_markup=kb_painel())


async def pedir(bot, dados: dict, origem: str, chat, msg_id, texto: str, topico=None):
    import ac_local
    try:
        p = await asyncio.to_thread(ac_local.novo_pedido_tipo, "ifood", dados, origem)
    except Exception as e:
        await bot.edit_message_text(f"⚠️ Não consegui mandar o pedido agora ({str(e)[:150]}). Tente de novo em 1–2 minutos.",
                                    chat, msg_id, reply_markup=Kb([[Bt("⬅️ Voltar", callback_data="if|menu")]]))
        return
    await bot.edit_message_text(B.limpar_texto(texto), chat, msg_id, parse_mode=ParseMode.HTML)
    pend = B.ler(_arq("ifood_pendentes.json"), {})
    pend[p["id"]] = {"chat": chat, "msg": msg_id, "texto": texto, "ts": time.time(), "topico": topico}
    B.gravar(_arq("ifood_pendentes.json"), pend)


async def botao(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    uid = q.from_user.id if q.from_user else None
    if not pode_usar(uid):
        await q.answer("Só o gestor pode usar o painel do iFood.", show_alert=True)
        return
    partes = q.data.split("|")
    op = partes[1]
    await q.answer()
    if op == "fim":
        await _mostrar(q, "🛵 Painel do iFood fechado. Para abrir de novo: /ifood", None)
        return
    if op in ("menu", "tab"):
        try:
            i = await asyncio.to_thread(retrato)
            t = texto_tabela(i) if op == "tab" else texto_painel(i)
        except Exception as e:
            t = texto_painel(None, str(e))
        await _mostrar(q, t, Kb([[Bt("⬅️ Voltar", callback_data="if|menu")]]) if op == "tab" else kb_painel())
        return
    if op == "foto":
        try:
            i = await asyncio.to_thread(retrato)
        except Exception as e:
            await q.message.reply_text(f"⚠️ {e}")
            return
        enviadas = await enviar_fotos(context.bot, q.message.chat_id, i, ORDEM,
                                      getattr(q.message, "message_thread_id", None))
        if not enviadas:
            await q.message.reply_text("📸 Ainda não tenho foto do portal. Toque em 🔄 Atualizar agora e tente "
                                       "de novo em 1–3 minutos.")
        return
    if op == "c":  # confirmar
        acao, n = partes[2], int(partes[3])
        t = (f"🛵 <b>Coco Bambu Jundiaí</b>\nConfirma <b>{descrever(acao, n)}</b>?\n\n"
             "O robô aperta o Ajuste Rápido no portal, salva e confere.")
        await _mostrar(q, t, Kb([[Bt("✅ Confirmar", callback_data=f"if|ok|{acao}|{n}")],
                                 [Bt("⬅️ Voltar", callback_data="if|menu")]]))
        return
    nome = q.from_user.first_name if q.from_user else "?"
    if op == "ok":
        acao, n = partes[2], int(partes[3])
        dados = {"loja": ALTERAVEL, "acao": {"t": "tempo", "x": "taxa", "p": "padrao"}[acao], "passos": n}
        t = (f"⏳ <b>iFood – Coco Bambu Jundiaí</b>: {descrever(acao, n)}\n"
             f"Pedido por {B.esc(nome)}. O notebook da loja faz em 1–3 minutos; esta mensagem mostra o resultado.")
        await pedir(context.bot, dados, f"ifood:{nome}", q.message.chat_id, q.message.message_id, t,
                    getattr(q.message, "message_thread_id", None))
        return
    if op == "ler":
        t = "⏳ <b>iFood</b>: lendo as 3 lojas agora (1–3 minutos)…"
        await pedir(context.bot, {"acao": "ler"}, f"ifood:{nome}", q.message.chat_id, q.message.message_id, t,
                    getattr(q.message, "message_thread_id", None))
        return


async def vigiar(context: ContextTypes.DEFAULT_TYPE):
    """A cada ~1 min (tique rápido): responde os pedidos e avisa login/verificação."""
    pend = B.ler(_arq("ifood_pendentes.json"), {})
    est = B.ler(_arq("ifood_estado.json"), {})
    try:
        i = await asyncio.to_thread(retrato)
    except Exception:
        i = None
    if i:
        feitos = i.get("feitos") or {}
        mudou = False
        for pid, p in list(pend.items()):
            f = feitos.get(pid)
            if not f and time.time() - p["ts"] < 20 * 60:
                continue
            res = (f"{'✅' if f.get('ok') else '⚠️'} {f.get('msg', '')}" if f
                   else "⚠️ O notebook da loja não respondeu em 20 minutos. Nada foi feito.")
            txt = f"{p['texto'].replace('⏳ ', '')}\n\n<b>Resultado:</b> {B.esc(res)}\n\n{texto_painel(i)}"
            try:
                await context.bot.edit_message_text(B.limpar_texto(txt), p["chat"], p["msg"], parse_mode=ParseMode.HTML,
                                                    reply_markup=kb_painel())
            except Exception:
                B.log.exception("iFood: não consegui responder o pedido")
            if f and f.get("ok"):
                try:  # depois de uma mudança (ou leitura), a foto do portal mostra como ficou
                    lojas = ORDEM if "lendo as 3 lojas" in p["texto"] else [ALTERAVEL]
                    await enviar_fotos(context.bot, p["chat"], i, lojas, p.get("topico"))
                except Exception:
                    B.log.exception("iFood: foto do resultado falhou")
            pend.pop(pid)
            mudou = True
        if mudou:
            B.gravar(_arq("ifood_pendentes.json"), pend)
        login = i.get("login")
        if login in ("precisa", "verificacao") and est.get("avisado") != login and B.CFG.get("gestor_chat_id"):
            msg = ("🔑 <b>iFood:</b> o portal pediu login de novo." if login == "precisa" else
                   "🧩 <b>iFood:</b> o portal pediu a verificação “clique e segure”.")
            await B.enviar(context.bot, B.CFG["gestor_chat_id"],
                           msg + "\nNo notebook da loja, dê dois cliques em <b>ENTRAR_NO_IFOOD</b> e entre. "
                                 "Até lá o painel /ifood fica só com a última leitura.")
            est["avisado"] = login
        elif login == "ok" and est.get("avisado"):
            est["avisado"] = None
            await B.enviar(context.bot, B.CFG["gestor_chat_id"], "🛵 iFood: o robô voltou a entrar no portal ✅")
    B.gravar(_arq("ifood_estado.json"), est)


def registrar_handlers(app):
    app.add_handler(CommandHandler("ifood", cmd_ifood))
    app.add_handler(CallbackQueryHandler(botao, pattern=r"^if\|"))
