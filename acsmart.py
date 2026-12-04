"""LG AC Smart 5 (central dos ar-condicionados, rede da loja).

Só funciona quando o robô roda num computador DENTRO da rede da loja
(runner do GitHub instalado no notebook). Primeiro passo: /ac_teste.
"""
from __future__ import annotations

import re

import httpx
from telegram import Update
from telegram.ext import CommandHandler, ContextTypes

B = None


def setup(modulo_bot):
    global B
    B = modulo_bot


def ip() -> str:
    return (B.CFG.get("ac_smart", {}) or {}).get("ip", "192.168.19.71")


def testar() -> str:
    linhas = [f"🌬️ Teste da central AC Smart ({ip()})", ""]
    try:
        with httpx.Client(verify=False, timeout=8, follow_redirects=True) as c:  # certificado da central é próprio
            r = c.get(f"https://{ip()}/")
            titulo = re.search(r"<title>(.*?)</title>", r.text, re.I | re.S)
            linhas.append(f"Conectou: resposta {r.status_code} ✅")
            if titulo:
                linhas.append(f"Página: {titulo.group(1).strip()[:80]}")
            linhas.append(f"Tamanho: {len(r.content)} bytes")
    except Exception as e:
        linhas.append(f"Não alcancei a central ⚠️ {type(e).__name__}: {str(e)[:150]}")
        linhas.append("Se o robô está rodando no GitHub (nuvem) isso é esperado; precisa rodar no notebook da loja.")
    return "\n".join(linhas)


async def cmd_ac_teste(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if str(update.effective_user.id) != str(B.CFG.get("gestor_chat_id")):
        return
    import asyncio
    import os
    import platform
    onde = "notebook (runner próprio)" if os.getenv("RUNNER_ENVIRONMENT") == "self-hosted" else \
        ("GitHub (nuvem)" if os.getenv("GITHUB_ACTIONS") else platform.node())
    txt = await asyncio.to_thread(testar)
    await update.effective_message.reply_text(f"{txt}\n\nRobô rodando em: {onde}")


def registrar_handlers(app):
    app.add_handler(CommandHandler("ac_teste", cmd_ac_teste))
