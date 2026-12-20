"""Tópicos no privado do gestor (recurso do Telegram "Threaded Mode", ligado no @BotFather).

Cada aviso que o robô manda SOZINHO para o privado do gestor cai no tópico da sua área:
❄️ Ar-condicionado · 🧰 Manutenção · 💼 Financeiro · 🍽️ Tagme · 🍹 Bar · 🔧 Seguimento.
Respostas a comandos continuam no tópico onde o comando foi digitado.
Se o Telegram recusar (modo de tópicos desligado, tópico apagado…), manda no privado normal.

/topicos        – cria os tópicos que faltam e mostra a situação
/topicos off    – volta a mandar tudo no privado normal (/topicos on liga de novo)
"""
from __future__ import annotations

import sys
from datetime import datetime, timedelta

from telegram.error import BadRequest
from telegram.ext import CommandHandler, ExtBot

B = None
AREAS = {
    "ar": "❄️ Ar-condicionado",
    "manut": "🧰 Manutenção",
    "fin": "💼 Financeiro",
    "tagme": "🍽️ Tagme",
    "bar": "🍹 Bar",
    "seg": "🔧 Seguimento",
    "ifood": "🛵 iFood",
}
MODULOS = {"ac_bot": "ar", "ac_local": "ar", "acsmart": "ar", "ac_imagem": "ar",
           "bar": "bar", "plano_bot": "fin", "plano_manut": "fin", "nfs_bot": "fin", "todo": "fin",
           "fila_imagem": "tagme", "tagme": "tagme", "tagme_local": "tagme",
           "ifood_bot": "ifood", "ifood_local": "ifood"}
PALAVRAS_TAGME = ("fila", "reserva", "tagme", "cardapio")
_IGNORAR = {"topicos", "telegram", "asyncio", "httpx"}


def setup(m):
    global B
    B = m


def _arq():
    return B.DADOS / "topicos_privado.json"


def _est() -> dict:
    return B.ler(_arq(), {}) if B else {}


def _gravar(d):
    B.gravar(_arq(), d)


def area_do_chamador() -> str:
    """Descobre a área pelo módulo/função que pediu o envio."""
    f = sys._getframe(2)
    while f:
        mod = (f.f_globals.get("__name__") or "").split(".")[0]
        if mod and mod not in _IGNORAR and not mod.startswith("telegram"):
            if mod in MODULOS:
                return MODULOS[mod]
            if mod in ("bot", "__main__", "rodada"):
                fn = f.f_code.co_name.lower()
                if fn in ("enviar", "enviar_grupo", "_send_message"):
                    f = f.f_back
                    continue
                if fn.startswith("tg_") or any(p in fn for p in PALAVRAS_TAGME):
                    return "tagme"
                if fn.startswith("ac_"):
                    return "ar"
                if fn.startswith("sg_") or "seguimento" in fn:  # 19/12: lista de pendências de ocorrências
                    return "seg"
                return "manut"
        f = f.f_back
    return "manut"


def ligado() -> bool:
    d = _est()
    if d.get("desligado"):
        return False
    pausa = d.get("pausa_ate")
    return not (pausa and datetime.now().isoformat() < pausa)


async def thread_de(bot, area: str, criar: bool = True):
    """id do tópico da área no privado do gestor (cria se faltar). None = mandar sem tópico."""
    g = B.CFG.get("gestor_chat_id") if B else None
    if not g or not ligado():
        return None
    d = _est()
    ids = d.setdefault("ids", {})
    if ids.get(area):
        return ids[area]
    if not criar:
        return None
    try:
        t = await bot.create_forum_topic(int(g), AREAS.get(area, area))
    except Exception as e:  # modo de tópicos desligado no BotFather, etc.: tenta de novo em 6 h
        B.log.info("Tópicos no privado indisponíveis (%s) – mando no privado normal", e)
        d["pausa_ate"] = (datetime.now() + timedelta(hours=6)).isoformat()
        d["ultimo_erro"] = str(e)[:200]
        _gravar(d)
        return None
    ids[area] = t.message_thread_id
    d.pop("ultimo_erro", None)
    _gravar(d)
    return ids[area]


def esquecer(thread_id):
    d = _est()
    ids = d.get("ids", {})
    for k, v in list(ids.items()):
        if v == thread_id:
            del ids[k]
    _gravar(d)


class BotComTopicos(ExtBot):
    """Põe no tópico certo tudo que o robô manda por conta própria ao privado do gestor."""

    async def send_media_group(self, chat_id, media, *args, **kw):
        """Álbum (ex.: gráficos do relatório do Leankeep) não passa pelo _send_message: trata aqui."""
        g = B.CFG.get("gestor_chat_id") if B else None
        if (g and str(chat_id) == str(g) and not kw.get("message_thread_id") and not kw.get("reply_to_message_id")
                and not kw.get("reply_parameters") and ligado()):
            try:
                t = await thread_de(self, area_do_chamador())
                if t:
                    kw["message_thread_id"] = t
            except Exception:
                B.log.warning("Tópicos: não consegui escolher o tópico do álbum", exc_info=True)
        try:
            return await super().send_media_group(chat_id, media, *args, **kw)
        except BadRequest as e:
            t = kw.get("message_thread_id")
            if t and ("thread" in str(e).lower() or "topic" in str(e).lower()):
                esquecer(t)
                kw.pop("message_thread_id", None)
                return await super().send_media_group(chat_id, media, *args, **kw)
            raise

    async def _send_message(self, endpoint, data, *args, **kw):
        thread = None
        try:
            g = B.CFG.get("gestor_chat_id") if B else None
            novo = (endpoint.startswith("send") and g and str(data.get("chat_id")) == str(g)
                    and not kw.get("message_thread_id") and not kw.get("reply_to_message_id")
                    and not kw.get("reply_parameters") and not (len(args) > 3 and args[3])
                    and not (B.TESTE.get() if hasattr(B, "TESTE") else False))
            if novo and ligado():
                thread = await thread_de(self, area_do_chamador())
                if thread:
                    kw["message_thread_id"] = thread
        except Exception:
            B.log.warning("Tópicos: não consegui escolher o tópico", exc_info=True)
            thread = None
        try:
            return await super()._send_message(endpoint, data, *args, **kw)
        except BadRequest as e:
            if thread and ("thread" in str(e).lower() or "topic" in str(e).lower()):
                B.log.info("Tópico %s sumiu (%s) – recrio na próxima e mando no privado normal", thread, e)
                esquecer(thread)
                kw.pop("message_thread_id", None)
                return await super()._send_message(endpoint, data, *args, **kw)
            raise


async def cmd_topicos(update, context):
    m = update.effective_message
    g = B.CFG.get("gestor_chat_id")
    if update.effective_chat.type != "private" or str(update.effective_user.id) != str(g):
        await m.reply_text("Só no privado do gestor.")
        return
    d = _est()
    arg = (context.args[0].lower() if context.args else "")
    if arg in ("off", "desligar"):
        d["desligado"] = True
        _gravar(d)
        await m.reply_text("Ok: os avisos voltam para o privado normal. Para ligar de novo: /topicos on")
        return
    d.pop("desligado", None)
    d.pop("pausa_ate", None)
    _gravar(d)
    antes = set((_est().get("ids") or {}).keys())
    linhas = ["🗂️ Tópicos do meu privado:"]
    for area, nome in AREAS.items():
        t = await thread_de(context.bot, area)
        linhas.append(f"{'✅' if t else '❌'} {nome}")
        if not t:
            break
    if not _est().get("ids"):
        erro = _est().get("ultimo_erro", "")
        linhas = ["❌ O Telegram não deixou criar tópicos aqui.",
                  "Ligue no @BotFather: Abrir (Mini App) → escolha o robô → Mode Settings → "
                  "Threads Settings → ativar Threaded Mode. Depois mande /topicos de novo.",
                  f"(erro: {erro})" if erro else ""]
    else:
        linhas.append("\nOs avisos de cada área vão para o tópico dela. /topicos off desliga.")
        for area, t in _est().get("ids", {}).items():
            if area in antes:
                continue
            try:
                await context.bot.send_message(int(g), f"{AREAS[area]}: os avisos desta área chegam aqui.",
                                               message_thread_id=t)
            except Exception:
                pass
    await m.reply_text("\n".join(x for x in linhas if x))


def registrar_handlers(app):
    app.add_handler(CommandHandler("topicos", cmd_topicos))
