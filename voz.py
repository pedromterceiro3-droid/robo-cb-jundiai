"""Comando de voz para o ar-condicionado (14/12, pedido do Pedro).

A pessoa manda um ÁUDIO para o robô ("desliga o salão Canoa", "liga o eventos dois", "coloca o bar em 23
graus", "quem está ligado", "modo livre", "volta pro automático"). O robô transcreve (Whisper, rodando na
própria nuvem do GitHub, de graça), mostra o que entendeu e só executa depois do botão ✅ Confirmar.

Onde vale: no privado (gestor) e nos tópicos do ar / da gerência (/configurar_ac, /configurar_gerencia).
Em outros lugares os áudios são ignorados (a equipe manda muito áudio que não é para o robô).
"""
from __future__ import annotations

import asyncio
import os
import re
import tempfile
import time
import unicodedata

from telegram import InlineKeyboardButton as Bt, InlineKeyboardMarkup as Kb, Update
from telegram.constants import ParseMode
from telegram.ext import ContextTypes, MessageHandler, filters

B = None
A = None  # módulo ac_bot
_MODELO = None
MODELO_NOME = os.environ.get("VOZ_MODELO", "small")


def setup(bot_mod, ac_mod):
    global B, A
    B, A = bot_mod, ac_mod


# ------------------------------------------------------------------ transcrição
def _modelo():
    global _MODELO
    if _MODELO is None:
        from faster_whisper import WhisperModel
        _MODELO = WhisperModel(MODELO_NOME, device="cpu", compute_type="int8")
    return _MODELO


def transcrever(caminho: str) -> str:
    segs, _ = _modelo().transcribe(caminho, language="pt", beam_size=1, vad_filter=True,
                                   initial_prompt="Ar-condicionado: liga, desliga, Jeri, Canoa, Eventos, Recepção, "
                                                  "Bar, graus, modo livre, automático.")
    return " ".join(s.text for s in segs).strip()


# ------------------------------------------------------------------ entender o pedido
NUM = {"zero": 0, "um": 1, "uma": 1, "primeiro": 1, "dois": 2, "duas": 2, "segundo": 2, "tres": 3, "terceiro": 3,
       "quatro": 4, "cinco": 5, "seis": 6, "sete": 7, "oito": 8, "nove": 9, "dez": 10, "onze": 11, "doze": 12,
       "treze": 13, "catorze": 14, "quatorze": 14, "quinze": 15, "dezesseis": 16, "dezessete": 17, "dezoito": 18,
       "dezenove": 19, "vinte": 20, "trinta": 30}


def norm(t: str) -> str:
    t = unicodedata.normalize("NFKD", t or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9 ]+", " ", t)


def numeros(t: str) -> str:
    """'vinte e tres graus' -> '23 graus'; 'eventos dois' -> 'eventos 2'."""
    t = re.sub(r"\bvinte e (um|uma|dois|duas|tres|quatro|cinco|seis|sete|oito|nove)\b",
               lambda m: str(20 + NUM[m.group(1)]), t)
    t = re.sub(r"\b(" + "|".join(sorted(NUM, key=len, reverse=True)) + r")\b", lambda m: str(NUM[m.group(1)]), t)
    return re.sub(r"\s+", " ", t).strip()


AREA_PALAVRAS = [  # (palavras, áreas)
    (("saloes", "salao", "salaos"), ["Salão Jeri", "Salão Canoa"]),
    (("jeri", "jericoacoara", "gerry", "jerry", "jery"), ["Salão Jeri"]),
    (("canoa", "canoas", "quebrada"), ["Salão Canoa"]),
    (("eventos", "evento"), ["Eventos"]),
    (("recepcao", "entrada"), ["Recepção"]),
    (("bar",), ["Bar"]),
    (("apoio", "escritorio", "escritorios"), ["Apoio e escritórios"]),
]


def _nome_norm(nome: str) -> str:
    return re.sub(r"\b0+(\d)", r"\1", numeros(norm(nome)))


def entender(texto: str, unidades: list) -> dict:
    """{'acao': ligar|desligar|temp|status|livre|auto|None, 'temp': n, 'ids': [...], 'alvo': 'texto'}"""
    t = numeros(norm(texto))
    r = {"acao": None, "ids": [], "alvo": "", "texto": texto}
    if re.search(r"\b(modo livre|deixa livre|deixar livre|libera geral|livre|suspend\w*)\b", t):
        r["acao"] = "livre"
        return r
    if re.search(r"\b(automatico|automatica|volta (pro|para o|ao) normal|regras)\b", t):
        r["acao"] = "auto"
        return r
    if re.search(r"\b(quem (esta|ta) ligado|quais (estao|tao) ligados|status|como (esta|ta)|quantos)\b", t):
        r["acao"] = "status"
        return r
    m = re.search(r"\b(1[6-9]|2\d|30)\s*(graus?|°)?", t)
    if re.search(r"\b(desliga\w*|apaga\w*|desativa\w*)\b", t):
        r["acao"] = "desligar"
    elif re.search(r"\b(liga\w*|acende\w*|ativa\w*)\b", t):
        r["acao"] = "ligar"
    if m and (re.search(r"\b(graus?|temperatura|ajusta\w*|coloca\w*|bota\w*|poe|deixa)\b", t) or not r["acao"]):
        r["acao"], r["temp"] = "temp", float(m.group(1))
        t = t[:m.start()] + " " + t[m.end():]
    # aparelhos citados pelo nome (com número): "eventos 2", "jeri 1", "caixa", "gerencia"…
    ids, nomes = [], []
    for u in unidades:
        n = _nome_norm(u["nome"])
        n_base = re.sub(r"\s*-.*$", "", n).strip()  # "jeri 1 - grup" -> "jeri 1"
        pad = r"\b" + r"\s*".join(re.escape(p) for p in n_base.split()) + r"\b"
        if re.search(r"\d", n_base) or len(n_base) > 3:
            if re.search(pad, t) and ("grup" in n) == ("grup" in t):
                ids.append(u["id"])
                nomes.append(u["nome"])
    citadas_area = set()
    if ids:
        citadas_area = {A.AI.area(u["nome"]) for u in unidades if u["id"] in ids} if A else set()
    areas = []
    if re.search(r"\b(todos|todas|tudo|geral)\b", t):
        areas = ["*"]
    else:
        especifica = re.search(r"\b(jeri|jericoacoara|gerry|jerry|jery|canoa|canoas|quebrada)\b", t)
        for palavras, ars in AREA_PALAVRAS:
            if especifica and "salao" in palavras:
                continue  # "salão Canoa" = só o Canoa
            for p in palavras:
                # palavra da área sem número logo depois (com número é o aparelho, já pego acima)
                if re.search(rf"\b{p}\b(?!\s*\d)", t):
                    areas += [a for a in ars if a not in citadas_area]
    if areas:
        for u in unidades:
            if (areas == ["*"] or (A and A.AI.area(u["nome"]) in areas)) and u["id"] not in ids:
                ids.append(u["id"])
        nomes += ["todos os aparelhos"] if areas == ["*"] else areas
    r["ids"], r["alvo"] = ids, ", ".join(dict.fromkeys(nomes))
    return r


# ------------------------------------------------------------------ Telegram
def _arq():
    return B.DADOS / "ac_voz.json"


def _onde_vale(msg, uid) -> bool:
    chat = msg.chat
    if chat.type == "private":
        return A.pode_mandar(uid) or A.pode_operar(uid, chat.id)
    top = msg.message_thread_id if msg.is_topic_message else 0
    for ck, tk in (("ac_grupo_chat_id", "ac_topico_id"), ("ac_ger_chat_id", "ac_ger_topico_id")):
        if str(B.CFG.get(ck)) == str(chat.id) and int(B.CFG.get(tk) or 0) in (0, int(top or 0)):
            return A.pode_operar(uid, chat.id)
    for c, t in B.CFG.get("ac_extras") or []:  # /configurar_ac tambem
        if str(c) == str(chat.id) and int(t or 0) in (0, int(top or 0)):
            return A.pode_operar(uid, chat.id)
    return False


async def receber_audio(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    voz = msg.voice or msg.audio
    if not voz or not update.effective_user or not _onde_vale(msg, update.effective_user.id):
        return
    if (voz.duration or 0) > 40:
        return  # áudio longo não é comando
    aviso = await msg.reply_text("🎤 Ouvindo…")
    try:
        f = await context.bot.get_file(voz.file_id)
        with tempfile.TemporaryDirectory() as d:
            cam = os.path.join(d, "audio.ogg")
            await f.download_to_drive(cam)
            texto = await asyncio.wait_for(asyncio.to_thread(transcrever, cam), 120)
    except Exception as e:
        B.log.exception("Voz: transcrição falhou")
        await aviso.edit_text(f"🎤 Não consegui ouvir o áudio ({str(e)[:120]}). Use o menu: /ac")
        return
    try:
        ac = await asyncio.to_thread(A.retrato)
    except Exception as e:
        await aviso.edit_text(f"🎤 Ouvi: “{texto}”\nMas estou sem dados do ar agora: {e}")
        return
    r = entender(texto, ac["unidades"])
    ouvi = f"🎤 Ouvi: “<i>{B.esc(texto)}</i>”\n"
    u_por_id = {u["id"]: u for u in ac["unidades"]}
    if r["acao"] == "status":
        lig = [u["nome"] for u in ac["unidades"] if u.get("ligado")]
        await aviso.edit_text(B.limpar_texto(ouvi + f"🟢 {len(lig)} ligado(s): " + (", ".join(lig) or "nenhum")),
                              parse_mode=ParseMode.HTML)
        return
    if r["acao"] in ("livre", "auto"):
        quer = r["acao"] == "livre"
        if quer == A.livre_ativo():
            await aviso.edit_text(B.limpar_texto(ouvi + ("Já está em modo LIVRE." if quer else "Já está no automático.")),
                                  parse_mode=ParseMode.HTML)
            return
        acao_txt = "🔓 Colocar o ar em <b>MODO LIVRE</b> (suspende todas as automações)" if quer else \
            "🤖 Voltar o ar ao <b>AUTOMÁTICO</b> (as regras voltam a valer)"
        kb = Kb([[Bt("✅ Confirmar", callback_data=f"ac|lv|{1 if quer else 0}|ok"), Bt("✖️ Cancelar", callback_data="ac|x")]])
        await aviso.edit_text(B.limpar_texto(ouvi + f"Entendi: {acao_txt}.\nQuem autoriza: "
                                                   f"<b>{B.esc(update.effective_user.full_name)}</b>"),
                              parse_mode=ParseMode.HTML, reply_markup=kb)
        return
    if not r["acao"] or not r["ids"]:
        if r["acao"] == "temp" and not r["ids"]:  # "coloca em 23 graus" sem dizer onde = todos os ligados
            r["ids"] = [u["id"] for u in ac["unidades"] if u.get("ligado")]
            r["alvo"] = "todos os ligados"
        else:
            await aviso.edit_text(B.limpar_texto(
                ouvi + "Não entendi o pedido. Exemplos: “desliga o salão Canoa”, “liga o eventos dois”, "
                       "“coloca o bar em 23 graus”, “quem está ligado”, “modo livre”."), parse_mode=ParseMode.HTML)
            return
    lst = [u_por_id[i] for i in r["ids"] if i in u_por_id]
    if r["acao"] in ("ligar", "desligar"):
        quer = r["acao"] == "ligar"
        lst = [u for u in lst if bool(u.get("ligado")) != quer]
        if not lst:
            await aviso.edit_text(B.limpar_texto(ouvi + f"Nada a fazer: {B.esc(r['alvo'])} já está "
                                                        f"{'ligado' if quer else 'desligado'}."), parse_mode=ParseMode.HTML)
            return
        frase = f"{'🟢 Ligar' if quer else '⚪ Desligar'} <b>{len(lst)}</b> aparelho(s)"
    else:
        frase = f"🌡️ Ajustar <b>{len(lst)}</b> aparelho(s) para <b>{A.AI._num(r['temp'])}</b>"
        if not lst:
            await aviso.edit_text(B.limpar_texto(ouvi + "Nenhum aparelho para ajustar."), parse_mode=ParseMode.HTML)
            return
    pend = B.ler(_arq(), {})
    chave = str(int(time.time() * 1000))[-9:]
    pend[chave] = {"acao": r["acao"], "temp": r.get("temp"), "ids": [u["id"] for u in lst], "uid": update.effective_user.id,
                   "em": time.time()}
    pend = dict(list(pend.items())[-30:])
    B.gravar(_arq(), pend)
    nomes = ", ".join(u["nome"] for u in lst[:12]) + (" …" if len(lst) > 12 else "")
    await aviso.edit_text(B.limpar_texto(ouvi + f"Entendi: {frase} – {B.esc(r['alvo'])}\n{B.esc(nomes)}"),
                          parse_mode=ParseMode.HTML,
                          reply_markup=Kb([[Bt("✅ Confirmar", callback_data=f"ac|vz|{chave}"),
                                            Bt("✖️ Cancelar", callback_data="ac|x")]]))


async def confirmar(q, context, chave):
    """Botão ✅ de um comando de voz (chamado pelo ac_bot.botao)."""
    pend = B.ler(_arq(), {})
    p = pend.pop(chave, None)
    B.gravar(_arq(), pend)
    if not p or time.time() - p["em"] > 600:
        await q.answer("Esse pedido expirou. Mande o áudio de novo.", show_alert=True)
        return
    ac = await asyncio.to_thread(A.retrato)
    lst = [u for u in ac["unidades"] if u["id"] in p["ids"]]
    quem = getattr(q.from_user, "first_name", None) or "alguém"
    await q.answer("Enviando…")
    if p["acao"] == "temp":
        txt = (f"⏳ 🎤 Ajustando para <b>{A.AI._num(p['temp'])}</b> (pedido por voz de {B.esc(quem)}): "
               + ", ".join(B.esc(x["nome"]) for x in lst) + ".")
        await A.pedir(context.bot, True, lst, f"temp:{q.from_user.id}", q.message.chat.id, q.message.message_id,
                      txt, editar=True, temp=p["temp"])
        return
    ligar = p["acao"] == "ligar"
    lst = [u for u in lst if bool(u.get("ligado")) != ligar]
    if not lst:
        await q.edit_message_text("Nada a fazer: já está assim.")
        return
    if ligar:
        A.liberar_no_bloqueio([x["id"] for x in lst])
    txt = (f"⏳ 🎤 Pedido por voz de {B.esc(quem)}: <b>{'ligar' if ligar else 'desligar'}</b> "
           + ", ".join(B.esc(x["nome"]) for x in lst[:15]) + ". O resultado aparece aqui em alguns minutos.")
    await A.pedir(context.bot, ligar, lst, f"telegram:{q.from_user.id}", q.message.chat.id, q.message.message_id,
                  txt, editar=True)


def registrar_handlers(app):
    app.add_handler(MessageHandler(filters.VOICE | filters.AUDIO, receber_audio), group=8)
