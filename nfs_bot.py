"""Telegram: projeto "Análise de NF stock".

/nfstock (no privado do gestor) → botões para atualizar as abas BD da planilha com o período escolhido.
A planilha é a última que o gestor mandou no privado (o robô guarda só o file_id do Telegram;
o arquivo fica no próprio Telegram, nada vai para o GitHub).
"""
from __future__ import annotations

import asyncio
import io
import os
import zipfile
from datetime import date, datetime, timedelta

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters

import nfstock as NF

B = None  # módulo bot.py
MESES = ["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"]


def setup(modulo_bot):
    global B
    B = modulo_bot


def cfg() -> dict:
    return B.CFG.get("nfstock", {}) or {}


def arq():
    return B.DADOS / "nfstock.json"


def dados() -> dict:
    return B.ler(arq(), {})


def credenciais():
    c = (os.getenv("NFSTOCK_CNPJ") or "").strip()
    s = os.getenv("NFSTOCK_SENHA") or ""
    return (c, s) if c and s else (None, None)


def autorizado(user_id) -> bool:
    ok = {str(x) for x in cfg().get("usuarios", [])}
    g = B.CFG.get("gestor_chat_id")
    if g:
        ok.add(str(g))
    return str(user_id) in ok


def _mes(d: date) -> str:
    return f"{MESES[d.month - 1]}/{d.year}"


def periodos():
    h = B.hoje()
    ini_atual = h.replace(day=1)
    fim_ant = ini_atual - timedelta(days=1)
    ini_ant = fim_ant.replace(day=1)
    fim_ant2 = ini_ant - timedelta(days=1)
    ini_ant2 = fim_ant2.replace(day=1)
    return {"ant": (ini_ant, fim_ant), "atual": (ini_atual, h),
            "ant_atual": (ini_ant, h),          # mês anterior + mês atual (até hoje)
            "ult2": (ini_ant2, fim_ant)}        # os dois últimos meses fechados


def texto_card() -> str:
    d = dados()
    p = d.get("planilha")
    linhas = ["📊 <b>Análise de NF stock</b>", ""]
    if p:
        linhas.append(f"📎 Planilha: <b>{B.esc(p['nome'])}</b>")
        linhas.append(f"Recebida em {B.esc(p['em'][:16].replace('T', ' '))}")
    else:
        linhas.append("📎 Ainda não tenho a planilha. Me mande o arquivo .xlsx aqui no privado.")
    if d.get("ultima"):
        u = d["ultima"]
        linhas += ["", f"Última atualização: {B.esc(u['de'])} a {B.esc(u['ate'])} ({B.esc(u['em'][:16].replace('T', ' '))})"]
    if not credenciais()[0]:
        linhas += ["", "⚠️ Falta o acesso ao NF Stock: NFSTOCK_CNPJ e NFSTOCK_SENHA no segredo ROBO_ENV."]
    linhas += ["", "Escolha o período para buscar no NF Stock e preencher as abas BD:"]
    return "\n".join(linhas)


def teclado():
    p = periodos()
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(f"🔄 Mês anterior ({_mes(p['ant'][0])})", callback_data="ns|ant")],
        [InlineKeyboardButton(f"🔄 Mês atual ({_mes(p['atual'][0])} até hoje)", callback_data="ns|atual")],
        [InlineKeyboardButton(f"🔄 Mês anterior + atual ({MESES[p['ant'][0].month - 1]} e "
                              f"{_mes(p['atual'][0])} até hoje)", callback_data="ns|ant_atual")],
        [InlineKeyboardButton(f"🔄 Últimos 2 meses fechados ({MESES[p['ult2'][0].month - 1]} e "
                              f"{_mes(p['ant'][0])})", callback_data="ns|ult2")],
    ])


async def cmd_nfstock(update: Update, context: ContextTypes.DEFAULT_TYPE):
    m = update.effective_message
    if m.chat.type != "private" or not autorizado(update.effective_user.id):
        await m.reply_text("A análise de NF stock só funciona no meu privado, para o gestor.")
        return
    await m.reply_text(texto_card(), parse_mode=ParseMode.HTML, reply_markup=teclado())


async def receber_planilha(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Documento .xlsx no privado do gestor com as abas BD → vira a planilha guardada."""
    m = update.effective_message
    doc = m.document
    if not doc or not (doc.file_name or "").lower().endswith((".xlsx", ".xlsm")):
        return False
    if not autorizado(update.effective_user.id):
        return False
    f = await context.bot.get_file(doc.file_id)
    conteudo = bytes(await f.download_as_bytearray())
    try:
        abas = NF._abas_arquivos(zipfile.ZipFile(io.BytesIO(conteudo)))
    except Exception:
        return False
    faltam = [a for a in NF.ABAS if a not in abas]
    if len(faltam) == len(NF.ABAS):
        return False  # não é a planilha do NF stock
    d = dados()
    d["planilha"] = {"file_id": doc.file_id, "nome": doc.file_name, "em": datetime.now(B.FUSO).isoformat()}
    B.gravar(arq(), d)
    aviso = ("\n⚠️ Não achei estas abas (vão ficar de fora): " + ", ".join(faltam)) if faltam else ""
    await m.reply_text("✅ Planilha guardada para a análise de NF stock." + aviso + "\n\n" + texto_card(),
                       parse_mode=ParseMode.HTML, reply_markup=teclado())
    return True


async def botao(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if not autorizado(q.from_user.id):
        await q.answer("Só o gestor pode usar.", show_alert=True)
        return
    chave = q.data.split("|", 1)[1]
    if chave not in periodos():
        await q.answer("Botão antigo, mande /nfstock de novo.", show_alert=True)
        return
    de, ate = periodos()[chave]
    d = dados()
    if not d.get("planilha"):
        await q.answer("Me mande a planilha .xlsx primeiro.", show_alert=True)
        return
    cnpj, senha = credenciais()
    if not cnpj:
        await q.answer("Falta NFSTOCK_CNPJ e NFSTOCK_SENHA no ROBO_ENV.", show_alert=True)
        return
    await q.answer("Buscando no NF Stock…")
    await q.edit_message_text(f"⏳ Buscando no NF Stock: {de:%d/%m/%Y} a {ate:%d/%m/%Y}…")
    try:
        f = await context.bot.get_file(d["planilha"]["file_id"])
        original = bytes(await f.download_as_bytearray())
        abas = NF._abas_arquivos(zipfile.ZipFile(io.BytesIO(original)))
        bds = await asyncio.to_thread(NF.buscar_bds, cnpj, senha, de, ate, cfg().get("nome_empresa", "CB JUNDIAI"))
        bds = {a: v for a, v in bds.items() if a in abas}
        nova = await asyncio.to_thread(NF.preencher_planilha, original, bds)
    except Exception as e:
        B.log.exception("nfstock")
        await q.edit_message_text(f"Não consegui atualizar os BDs ⚠️\n{B.esc(e)}", parse_mode=ParseMode.HTML,
                                  reply_markup=teclado())
        return
    linhas = [f"✅ <b>BDs atualizados</b> · {de:%d/%m/%Y} a {ate:%d/%m/%Y}", ""]
    for aba, n, soma in NF.resumo(bds):
        linhas.append(f"• {B.esc(aba)}: {n} linha(s) · R$ {B._fmt_br(soma) if hasattr(B, '_fmt_br') else f'{soma:.2f}'}")
    linhas += ["", "Ao abrir no Excel, as fórmulas recalculam sozinhas. Se aparecer aviso de links externos, "
               "pode clicar em Atualizar normalmente."]
    nome = d["planilha"]["nome"].rsplit(".", 1)
    nome_novo = f"{nome[0]} - BD {de:%d.%m}-{ate:%d.%m.%Y}.{nome[1] if len(nome) > 1 else 'xlsx'}"
    enviada = await context.bot.send_document(q.message.chat.id, io.BytesIO(nova), filename=nome_novo,
                                              caption="\n".join(linhas), parse_mode=ParseMode.HTML)
    d["planilha"] = {"file_id": enviada.document.file_id, "nome": d["planilha"]["nome"],
                     "em": datetime.now(B.FUSO).isoformat()}
    d["ultima"] = {"de": f"{de:%d/%m/%Y}", "ate": f"{ate:%d/%m/%Y}", "em": datetime.now(B.FUSO).isoformat()}
    B.gravar(arq(), d)
    await q.edit_message_text(texto_card(), parse_mode=ParseMode.HTML, reply_markup=teclado())


def registrar_handlers(app):
    app.add_handler(CommandHandler("nfstock", cmd_nfstock))
    app.add_handler(CallbackQueryHandler(botao, pattern=r"^ns\|"))

    async def _doc(update, context):
        await receber_planilha(update, context)

    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & filters.Document.ALL, _doc), group=1)
