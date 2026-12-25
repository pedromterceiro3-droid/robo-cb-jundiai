"""/menu – todos os comandos do privado em botões (para não precisar decorar).

Botão de comando simples → roda o comando na hora.
Botão de comando que precisa de complemento (ex.: /seguimento 31) → o robô pergunta
e você RESPONDE a mensagem com o complemento (ou toca em "Sem complemento").
Também cadastra a lista de comandos no botão "Menu" azul do Telegram.
"""
from __future__ import annotations

import types

from telegram import (BotCommand, BotCommandScopeAllPrivateChats, BotCommandScopeChat, ForceReply,
                      InlineKeyboardButton as Bt, InlineKeyboardMarkup as Kb, Update)
from telegram.constants import ParseMode
from telegram.ext import CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters

B = None
FUNCS: dict = {}  # comando -> função (preenchido em registrar_handlers)

# (comando, rótulo do botão, pergunta se precisa de complemento | None, complemento opcional?)
SECOES = {
    "lk": ("🧰 Manutenção / Leankeep", [
        ("pendentes", "📋 Pendentes agora", None, False),
        ("agenda", "📅 Agenda de hoje", None, False),
        ("baixar", "✅ Baixar atividades", None, False),
        ("conferir", "🔎 Conferir cobranças", None, False),
        ("semana", "🗓️ Semana", None, False),
        ("lembretes", "⏰ Lembretes", None, False),
        ("reenviar", "🔁 Reenviar cobrança", "Qual cobrança reenviar? (responda com o nome/horário)", True),
        ("testar_baixa", "🕒 Hora das baixas", "Filtrar por nome? (responda com um nome)", True),
    ]),
    "oc": ("🚨 Ocorrências / Auditoria", [
        ("auditoria", "🧾 Auditoria da semana", None, False),
        ("ocorrencias_pendentes", "🔧 Todas as pendentes", None, False),
        ("seguimento", "📌 Seguimento", "Número da ocorrência? (ex.: 31) – ou sem complemento = lista de pendentes", True),
        ("resolver", "✔️ Resolver ocorrência", "Número da ocorrência para resolver?", False),
        ("excluir", "🗑️ Excluir ocorrência", "Número da ocorrência para excluir?", False),
        ("reativar", "♻️ Reativar ocorrência", "Número da ocorrência para reativar?", False),
        ("registrar_leankeep", "📤 Registrar no Leankeep", "Número da ocorrência?", False),
        ("sem_leankeep", "📤 Abertas fora do Leankeep", None, False),
        ("relatorio", "📊 Relatório", "Qual período? (atual, 01/11 30/11; acrescente grupo para mandar também no grupo) – ou sem complemento = semana passada", True),
        ("relatorio_email", "📧 Relatório por e-mail", None, False),
    ]),
    "ac": ("❄️ Ar-condicionado", [
        ("ac", "❄️ Menu do ar", None, False),
        ("ac_conferencia", "📋 Aparelhos ligados", None, False),
        ("ac_auto", "🤖 Automático 23° / Livre", None, False),
        ("ac_relatorio", "📊 Relatório do dia", "Qual dia? (ontem ou 12/12) – ou sem complemento = hoje até agora", True),
        ("ac_horario", "⏲️ Horários de desligar", None, False),
        ("ac_bloqueios", "⛔ Períodos desligados", None, False),
        ("ac_regras", "🌡️ Regras de temperatura", "Novo limite? (ex.: 25) – ou sem complemento para ver", True),
        ("ac_evitar", "🚫 Aparelhos a evitar", "Quais? (ex.: WC) – ou sem complemento para ver", True),
        ("ac_teste_aviso", "🔔 Testar aviso", None, False),
    ]),
    "if": ("🛵 iFood", [
        ("ifood", "🛵 Painel do iFood (tempo e taxa)", None, False),
    ]),
    "tg": ("🍽️ Tagme / Salão", [
        ("fila", "👥 Fila de espera", None, False),
        ("reservas", "📖 Reservas", "Qual dia? (hoje, amanha, ontem, agora ou 25/12) – ou sem complemento", True),
        ("cardapio", "🍤 Conferir cardápio", None, False),
        ("cardapio_item", "🔍 Item do cardápio", "Código ou nome do item? (ex.: bacalhau)", False),
    ]),
    "bar": ("🍹 Bar", [
        ("bar", "🍹 Situação do bar", None, False),
        ("farol", "🚦 Publicar farol", None, False),
        ("bar_planilha", "📑 Planilha desperdício/contagens/produção", "Quantos dias? (ex.: 30) – ou sem complemento = 7 dias", True),
    ]),
    "fin": ("💼 Financeiro / Planilhas", [
        ("plano_manutencao", "📑 Plano de manutenção", None, False),
        ("testar_leituras", "📏 Consumo água/energia", "De qual mês? (número, ex.: 11) – ou sem complemento = mês passado", True),
        ("consumos", "💧 Leituras de hoje (água, energia, gás)", None, False),
        ("conferencia", "🗂 Conferência da diretoria (Leankeep)", None, False),
        ("consumos_semana", "📊 Consumos da semana: Leankeep x GIA", None, False),
        ("nfstock", "🧾 Análise NF stock", None, False),
        ("todo", "✅ TO DO", None, False),
        ("todo_link", "🔗 Link do TO DO", None, False),
        ("gemini_uso", "🤖 Uso do Gemini (fotos)", None, False),
    ]),
}

# só funcionam DENTRO do grupo/tópico – no menu viram uma "cola"
NO_GRUPO = [
    ("/topicos", "no MEU privado: cria os tópicos por área (on/off)"),
    ("/configurar_topico", "tópico das cobranças do Leankeep"),
    ("/configurar_keepbot", "tópico do Keepbot"),
    ("/configurar_ocorrencias", "tópico das ocorrências"),
    ("/configurar_conclusoes", "tópico das fotos de ocorrências resolvidas"),
    ("/configurar_consumos", "tópico de consumos (fotos dos medidores; com a palavra teste, não grava no Leankeep)"),
    ("/configurar_fechamento", "tópico do fechamento (fotos do relógio)"),
    ("/configurar_fila", "tópico da fila de espera"),
    ("/configurar_reservas", "tópico das reservas"),
    ("/configurar_cardapio", "tópico do cardápio Tagme"),
    ("/configurar_ac", "tópico do ar-condicionado"),
    ("/configurar_gerencia", "grupo da gerência (alertas do ar)"),
    ("/ac_painel", "painel fixo do ar (depois fixe a mensagem)"),
    ("/topico_bar", "tópico do bar"),
    ("/pendencias", "lista de pendências no tópico"),
    ("/alerta", "mandar um alerta"),
    ("/apagar", "respondendo a uma mensagem do robô, apaga ela"),
    ("/quinzena 1 ou 2", "respondendo à foto da quinzena do bar"),
]


def setup(m):
    global B
    B = m


def _gestor(uid) -> bool:
    return str(uid) == str(B.CFG.get("gestor_chat_id"))


def _arq():
    return B.DADOS / "menu_estado.json"


def kb_inicio():
    ch = list(SECOES.items())
    linhas = [[Bt(ch[i][1][0], callback_data=f"mn|s|{ch[i][0]}")] +
              ([Bt(ch[i + 1][1][0], callback_data=f"mn|s|{ch[i + 1][0]}")] if i + 1 < len(ch) else [])
              for i in range(0, len(ch), 2)]
    linhas.append([Bt("⚙️ Comandos do grupo (configurar)", callback_data="mn|g")])
    return Kb(linhas)


def kb_secao(chave):
    itens = SECOES[chave][1]
    linhas = [[Bt(it[1], callback_data=f"mn|c|{it[0]}") for it in itens[i:i + 2]] for i in range(0, len(itens), 2)]
    linhas.append([Bt("⬅️ Voltar", callback_data="mn|v")])
    return Kb(linhas)


def _item(cmd):
    for _, (_, itens) in SECOES.items():
        for it in itens:
            if it[0] == cmd:
                return it
    return None


async def cmd_menu(update: Update, context: ContextTypes.DEFAULT_TYPE):
    m = update.effective_message
    if update.effective_chat.type != "private":
        await m.reply_text("O menu funciona no meu privado: abra a conversa comigo e mande /menu.")
        return
    await m.reply_text("☰ <b>Menu do robô</b>\nEscolha a área:", parse_mode=ParseMode.HTML, reply_markup=kb_inicio())
    try:
        await cadastrar_comandos(context.bot)
    except Exception:
        B.log.warning("Menu: não consegui cadastrar a lista de comandos", exc_info=True)


async def cadastrar_comandos(bot):
    """Botão azul 'Menu' do Telegram (lista ao digitar /)."""
    basicos = [BotCommand("menu", "Todos os comandos em botões"), BotCommand("pendentes", "O que falta agora"),
               BotCommand("cadastrar", "Cadastrar seu nome do Leankeep")]
    await bot.set_my_commands(basicos, scope=BotCommandScopeAllPrivateChats())
    gestor = list(basicos)
    for _, (_, itens) in SECOES.items():
        for cmd, rot, _, _ in itens:
            if cmd not in ("pendentes",):
                gestor.append(BotCommand(cmd, rot.split(" ", 1)[-1][:60]))
    g = B.CFG.get("gestor_chat_id")
    if g:
        await bot.set_my_commands(gestor[:100], scope=BotCommandScopeChat(int(g)))


async def _rodar(cmd, q, context, args):
    """Roda o comando como se você tivesse digitado, respondendo no privado."""
    f = FUNCS.get(cmd)
    if not f:
        await q.message.reply_text(f"Não achei o comando /{cmd}.")
        return
    msg = q.message
    falso = types.SimpleNamespace(message=msg, effective_message=msg, effective_user=q.from_user,
                                  effective_chat=msg.chat, callback_query=None, update_id=0)
    context.args = list(args)
    try:
        await f(falso, context)
    except Exception as e:
        B.log.exception("Menu: erro rodando /%s", cmd)
        await msg.reply_text(f"Deu erro no /{cmd}: {e}\nTente digitar /{cmd} direto.")


async def botao(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if not _gestor(q.from_user.id):
        await q.answer("O menu é só para o gestor.", show_alert=True)
        return
    p = q.data.split("|")
    await q.answer()
    if p[1] == "s":
        await q.edit_message_text(f"☰ <b>{SECOES[p[2]][0]}</b>", parse_mode=ParseMode.HTML, reply_markup=kb_secao(p[2]))
    elif p[1] == "v":
        await q.edit_message_text("☰ <b>Menu do robô</b>\nEscolha a área:", parse_mode=ParseMode.HTML,
                                  reply_markup=kb_inicio())
    elif p[1] == "g":
        L = ["⚙️ <b>Comandos para mandar DENTRO do grupo/tópico</b> (toque para copiar):", ""]
        L += [f"<code>{c}</code> – {d}" for c, d in NO_GRUPO]
        await q.edit_message_text("\n".join(L), parse_mode=ParseMode.HTML,
                                  reply_markup=Kb([[Bt("⬅️ Voltar", callback_data="mn|v")]]))
    elif p[1] == "c":
        it = _item(p[2])
        if it and it[2]:
            r = await q.message.reply_text(f"/{it[0]} – {it[2]}\n<b>Responda esta mensagem.</b>",
                                           parse_mode=ParseMode.HTML, reply_markup=ForceReply(selective=True))
            B.gravar(_arq(), {"msg": r.message_id, "cmd": it[0]})
            if it[3]:
                await q.message.reply_text("Ou:", reply_markup=Kb([[Bt(f"Sem complemento (/{it[0]})",
                                                                        callback_data=f"mn|x|{it[0]}")]]))
        else:
            await _rodar(p[2], q, context, [])
    elif p[1] == "x":
        await _rodar(p[2], q, context, [])


async def resposta(update: Update, context: ContextTypes.DEFAULT_TYPE):
    m = update.effective_message
    st = B.ler(_arq(), {})
    if not st or not m.reply_to_message or m.reply_to_message.message_id != st.get("msg"):
        return
    if not _gestor(update.effective_user.id):
        return
    B.gravar(_arq(), {})
    q = types.SimpleNamespace(message=m, from_user=update.effective_user)
    await _rodar(st["cmd"], q, context, (m.text or "").split())


def registrar_handlers(app):
    """Chamar DEPOIS de todos os outros módulos: aproveita os comandos já registrados."""
    for grupo in app.handlers.values():
        for h in grupo:
            if isinstance(h, CommandHandler):
                for c in h.commands:
                    FUNCS.setdefault(c, h.callback)
    app.add_handler(CommandHandler(["menu", "comandos", "ajuda"], cmd_menu))
    app.add_handler(CallbackQueryHandler(botao, pattern=r"^mn\|"))
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & filters.TEXT & filters.REPLY & ~filters.COMMAND,
                                   resposta), group=4)
