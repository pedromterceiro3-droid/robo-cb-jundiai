"""TO DO list do gestor no Telegram + dashboard na web.

Telegram (no privado do robô):
  /todo                     → lista das pendências, com um botão por tarefa
  /todo Comprar lâmpadas    → cria a tarefa
     "!" ou "urgente"       → prioridade alta
     "até 05/12" ou "05/12" → prazo
     "#bar"                 → categoria
  Tocar numa tarefa → ✅ Concluir · 📅 Prazo · ⭐ Prioridade · 🗑️ Excluir

Dashboard: página todo.html (GitHub Pages do repositório). O robô grava as tarefas
CRIPTOGRAFADAS (AES-GCM) em todo.enc no ramo "estado"; a chave vai só no link (#k=...),
que nunca é enviado a servidor nenhum. Quem não tem o link vê só bytes embaralhados.
"""
from __future__ import annotations

import base64
import json
import os
import re
import secrets
from datetime import date, datetime, timedelta

from telegram import ForceReply, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.ext import CallbackQueryHandler, CommandHandler, ContextTypes

B = None  # módulo bot.py


def setup(modulo_bot):
    global B
    B = modulo_bot


def cfg() -> dict:
    return B.CFG.get("todo", {}) or {}


def arq():
    return B.DADOS / "todo.json"


def dados() -> dict:
    d = B.ler(arq(), {})
    d.setdefault("itens", {})
    d.setdefault("prox", 1)
    return d


def gravar(d):
    B.gravar(arq(), d)


def autorizado(user_id) -> bool:
    ok = {str(x) for x in cfg().get("usuarios", [])}
    if B.CFG.get("gestor_chat_id"):
        ok.add(str(B.CFG["gestor_chat_id"]))
    return str(user_id) in ok


# ------------------------------------------------------------------ texto da tarefa
_MESES = {"jan": 1, "fev": 2, "mar": 3, "abr": 4, "mai": 5, "jun": 6, "jul": 7, "ago": 8, "set": 9,
          "out": 10, "nov": 11, "dez": 12}


def _prazo_de(texto: str, base: date) -> tuple[date | None, str]:
    t = texto
    m = re.search(r"\b(?:até|ate|prazo|para|p/)?\s*(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?\b", t, re.I)
    if m:
        d, mes = int(m.group(1)), int(m.group(2))
        ano = int(m.group(3)) if m.group(3) else base.year
        if ano < 100:
            ano += 2000
        try:
            p = date(ano, mes, d)
            if not m.group(3) and p < base - timedelta(days=30):
                p = date(ano + 1, mes, d)
            return p, (t[:m.start()] + t[m.end():]).strip(" -·,")
        except ValueError:
            pass
    for palavra, dias in (("hoje", 0), ("amanhã", 1), ("amanha", 1)):
        m = re.search(rf"\b(?:até|ate|para)?\s*{palavra}\b", t, re.I)
        if m:
            return base + timedelta(days=dias), (t[:m.start()] + t[m.end():]).strip(" -·,")
    return None, t


def interpretar(texto: str) -> dict:
    base = B.hoje()
    t = " ".join(texto.split())
    alta = False
    if re.search(r"(^|\s)!+(\s|$)|^!", t) or re.search(r"\b(urgente|prioridade alta)\b", t, re.I):
        alta = True
        t = re.sub(r"\b(urgente|prioridade alta)\b", "", t, flags=re.I)
        t = re.sub(r"(^|\s)!+(?=\s|$)|^!+", " ", t).strip()
    tags = re.findall(r"#(\w+)", t)
    t = re.sub(r"\s*#\w+", "", t).strip()
    prazo, t = _prazo_de(t, base)
    return {"texto": t.strip(" -·,") or texto.strip(), "alta": alta, "prazo": prazo.isoformat() if prazo else None,
            "cat": tags[0].lower() if tags else ""}


def criar(texto: str, quem: str) -> dict:
    d = dados()
    info = interpretar(texto)
    n = d["prox"]
    d["prox"] = n + 1
    item = {"id": n, **info, "criado": datetime.now(B.FUSO).isoformat(timespec="minutes"), "por": quem}
    d["itens"][str(n)] = item
    gravar(d)
    return item


# ------------------------------------------------------------------ lista no Telegram
def _abertas(d):
    return [i for i in d["itens"].values() if not i.get("feito")]


def _ordem(i):
    p = i.get("prazo") or "9999-12-31"
    return (0 if i.get("alta") else 1, p, i["id"])


def _sit(i, hoje_: date) -> tuple[str, str]:
    """(bolinha, texto do prazo)"""
    if not i.get("prazo"):
        return ("🔴" if i.get("alta") else "⚪"), ""
    p = date.fromisoformat(i["prazo"])
    dias = (p - hoje_).days
    if dias < 0:
        return "🔴", f"atrasada {-dias}d" if dias < -1 else "venceu ontem"
    if dias == 0:
        return "🟠", "vence hoje"
    if dias == 1:
        return "🟡", "amanhã"
    return ("🟡" if dias <= 3 else "🟢"), f"até {p:%d/%m}"


def _curto(t: str, n: int) -> str:
    return t if len(t) <= n else t[:n - 1].rstrip() + "…"


def link_dashboard() -> str | None:
    base = cfg().get("dashboard_url")
    if not base:
        repo = os.getenv("GITHUB_REPOSITORY") or cfg().get("repositorio", "pedromterceiro3-droid/robo-cb-jundiai")
        dono, nome = repo.split("/", 1)
        base = f"https://{dono.lower()}.github.io/{nome}/todo.html"
    return f"{base}#k={chave_b64()}"


def texto_lista() -> tuple[str, InlineKeyboardMarkup]:
    d = dados()
    h = B.hoje()
    ab = sorted(_abertas(d), key=_ordem)
    feitas7 = sum(1 for i in d["itens"].values()
                  if i.get("feito") and i["feito"]["em"][:10] >= (h - timedelta(days=7)).isoformat())
    atras = sum(1 for i in ab if i.get("prazo") and i["prazo"] < h.isoformat())
    L = [f"📝 <b>MINHAS PENDÊNCIAS</b> (atualizado {datetime.now(B.FUSO):%d/%m %H:%M})", ""]
    if not ab:
        L.append("Nada pendente ✅")
    else:
        L.append(f"Abertas: <b>{len(ab)}</b> · Atrasadas: <b>{atras}</b> · Concluídas em 7 dias: <b>{feitas7}</b>")
        L.append("")
        for i in ab:
            bola, pz = _sit(i, h)
            extra = " · ".join(x for x in (pz, f"#{i['cat']}" if i.get("cat") else "") if x)
            estrela = " ⭐" if i.get("alta") else ""
            L.append(f"<b>{i['id']}.</b> {B.esc(_curto(i['texto'], 80))}"
                     + (f" · <i>{B.esc(extra)}</i>" if extra else "") + f" {bola}{estrela}")
    L += ["", "<i>Toque numa tarefa para concluir ou mudar. Para criar: /todo e o texto "
              "(ex.: /todo Ligar para o técnico até 05/12 !)</i>"]
    bts = []
    for i in ab[:50]:
        bola, _ = _sit(i, h)
        bts.append([InlineKeyboardButton(f"{bola} {i['id']}. {_curto(i['texto'], 40)}", callback_data=f"td|v|{i['id']}")])
    linha = [InlineKeyboardButton("➕ Nova tarefa", callback_data="td|novo")]
    url = link_dashboard()
    if url:
        linha.append(InlineKeyboardButton("📊 Dashboard", url=url))
    bts.append(linha)
    bts.append([InlineKeyboardButton("✔️ Concluídas recentes", callback_data="td|feitas")])
    return "\n".join(L), InlineKeyboardMarkup(bts)


def texto_item(i: dict) -> str:
    h = B.hoje()
    bola, pz = _sit(i, h)
    L = [f"📝 <b>Tarefa {i['id']}</b>", "", B.esc(i["texto"]), ""]
    L.append(f"Prazo: <b>{date.fromisoformat(i['prazo']):%d/%m/%Y}</b> ({pz}) {bola}" if i.get("prazo")
             else "Prazo: <b>sem prazo</b>")
    L.append("Prioridade: <b>alta</b> ⭐" if i.get("alta") else "Prioridade: normal")
    if i.get("cat"):
        L.append(f"Categoria: #{B.esc(i['cat'])}")
    L.append(f"<i>Criada em {datetime.fromisoformat(i['criado']):%d/%m %H:%M}</i>")
    if i.get("feito"):
        L.append(f"<i>Concluída em {datetime.fromisoformat(i['feito']['em']):%d/%m %H:%M}</i>")
    return "\n".join(L)


def kb_item(i: dict) -> InlineKeyboardMarkup:
    n = i["id"]
    if i.get("feito"):
        return InlineKeyboardMarkup([[InlineKeyboardButton("↩️ Reabrir", callback_data=f"td|r|{n}"),
                                      InlineKeyboardButton("⬅️ Lista", callback_data="td|lista")]])
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Concluir", callback_data=f"td|c|{n}")],
        [InlineKeyboardButton("📅 Prazo", callback_data=f"td|p|{n}"),
         InlineKeyboardButton("⭐ Tirar prioridade" if i.get("alta") else "⭐ Prioridade alta", callback_data=f"td|a|{n}")],
        [InlineKeyboardButton("✏️ Editar texto", callback_data=f"td|e|{n}"),
         InlineKeyboardButton("🗑️ Excluir", callback_data=f"td|x|{n}")],
        [InlineKeyboardButton("⬅️ Lista", callback_data="td|lista")],
    ])


async def _editar(q, texto, kb):
    try:
        await q.edit_message_text(B.limpar_texto(texto), parse_mode=ParseMode.HTML, reply_markup=kb,
                                  disable_web_page_preview=True)
    except Exception as e:
        if "not modified" not in str(e).lower():
            raise


async def cmd_todo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    m = update.effective_message
    if not autorizado(update.effective_user.id):
        return
    if m.chat.type != "private":
        await m.reply_text("A lista de pendências é só sua: use /todo no meu privado.")
        return
    texto = " ".join(context.args or []).strip()
    if texto:
        i = criar(texto, update.effective_user.full_name)
        publicar()
        await m.reply_text(B.limpar_texto("✅ Tarefa criada\n\n" + texto_item(i)), parse_mode=ParseMode.HTML,
                           reply_markup=kb_item(i))
        return
    t, kb = texto_lista()
    await m.reply_text(B.limpar_texto(t), parse_mode=ParseMode.HTML, reply_markup=kb, disable_web_page_preview=True)


_PEDIDOS = {"novo": "✍️ Escreva a nova tarefa <b>respondendo esta mensagem</b>.\n"
                    "<i>Dicas: \"até 05/12\" põe prazo, \"!\" põe prioridade alta, \"#bar\" põe categoria.</i>",
            "p": "📅 Qual o prazo da tarefa {n}? Responda com a data (ex.: <b>05/12</b>), \"hoje\", \"amanhã\" "
                 "ou \"sem\" para tirar o prazo.",
            "e": "✏️ Escreva o novo texto da tarefa {n} <b>respondendo esta mensagem</b>."}


async def botao(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if not autorizado(q.from_user.id):
        await q.answer("Só o gestor usa esta lista.", show_alert=True)
        return
    p = q.data.split("|")
    acao = p[1]
    d = dados()
    if acao == "lista":
        await q.answer()
        t, kb = texto_lista()
        await _editar(q, t, kb)
        return
    if acao == "feitas":
        await q.answer()
        feitas = sorted([i for i in d["itens"].values() if i.get("feito")], key=lambda i: i["feito"]["em"],
                        reverse=True)[:15]
        L = ["✔️ <b>Concluídas recentes</b>", ""] + [
            f"{datetime.fromisoformat(i['feito']['em']):%d/%m} · {B.esc(_curto(i['texto'], 70))}" for i in feitas]
        if not feitas:
            L.append("Nenhuma ainda.")
        kb = InlineKeyboardMarkup([[InlineKeyboardButton(f"↩️ Reabrir {i['id']}. {_curto(i['texto'], 30)}",
                                                         callback_data=f"td|r|{i['id']}")] for i in feitas[:8]]
                                  + [[InlineKeyboardButton("⬅️ Lista", callback_data="td|lista")]])
        await _editar(q, "\n".join(L), kb)
        return
    if acao in ("novo", "p", "e"):
        await q.answer()
        n = p[2] if len(p) > 2 else ""
        r = await context.bot.send_message(q.message.chat.id, _PEDIDOS[acao].format(n=n), parse_mode=ParseMode.HTML,
                                           reply_markup=ForceReply(selective=True,
                                                                   input_field_placeholder="Nova tarefa" if acao == "novo"
                                                                   else "Responda aqui"))
        d.setdefault("pedidos", {})[str(r.message_id)] = {"acao": acao, "n": n, "card": q.message.message_id}
        d["pedidos"] = dict(list(d["pedidos"].items())[-20:])
        gravar(d)
        return
    i = d["itens"].get(p[2]) if len(p) > 2 else None
    if not i:
        await q.answer("Essa tarefa não existe mais.", show_alert=True)
        return
    if acao == "v":
        await q.answer()
        await context.bot.send_message(q.message.chat.id, B.limpar_texto(texto_item(i)), parse_mode=ParseMode.HTML,
                                       reply_markup=kb_item(i))
        return
    agora = datetime.now(B.FUSO).isoformat(timespec="minutes")
    if acao == "c":
        i["feito"] = {"em": agora, "por": q.from_user.full_name}
        msg = f"✅ Tarefa {i['id']} concluída"
    elif acao == "r":
        i.pop("feito", None)
        msg = f"↩️ Tarefa {i['id']} reaberta"
    elif acao == "a":
        i["alta"] = not i.get("alta")
        msg = "⭐ Prioridade alta" if i["alta"] else "Prioridade normal"
    elif acao == "x":
        d["itens"].pop(str(i["id"]))
        gravar(d)
        publicar()
        await q.answer(f"🗑️ Tarefa {i['id']} excluída")
        t, kb = texto_lista()
        await _editar(q, t, kb)
        return
    else:
        await q.answer()
        return
    gravar(d)
    publicar()
    await q.answer(msg)
    if acao == "c":
        t, kb = texto_lista()
        await _editar(q, f"{msg}: {B.esc(_curto(i['texto'], 60))}\n\n" + t, kb)
    else:
        await _editar(q, texto_item(i), kb_item(i))


async def resposta(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Resposta às perguntas "escreva a tarefa", "qual o prazo", "novo texto"."""
    m = update.effective_message
    if not m or not m.reply_to_message or not m.text or not autorizado(update.effective_user.id):
        return False
    d = dados()
    ped = d.get("pedidos", {}).pop(str(m.reply_to_message.message_id), None)
    if not ped:
        return False
    gravar(d)
    try:
        await m.reply_to_message.delete()
    except Exception:
        pass
    acao, n = ped["acao"], ped.get("n")
    if acao == "novo":
        i = criar(m.text, update.effective_user.full_name)
        cab = "✅ Tarefa criada"
    else:
        d = dados()
        i = d["itens"].get(str(n))
        if not i:
            await m.reply_text("Essa tarefa não existe mais.")
            return True
        if acao == "p":
            txt = m.text.strip().lower()
            if txt in ("sem", "sem prazo", "nenhum", "-"):
                i["prazo"] = None
            else:
                pz, _ = _prazo_de(txt, B.hoje())
                if not pz:
                    await m.reply_text("Não entendi a data ⚠️ Toque em 📅 Prazo de novo e mande assim: 05/12")
                    return True
                i["prazo"] = pz.isoformat()
            cab = "📅 Prazo atualizado"
        else:
            info = interpretar(m.text)
            i["texto"] = info["texto"]
            if info["prazo"]:
                i["prazo"] = info["prazo"]
            if info["alta"]:
                i["alta"] = True
            if info["cat"]:
                i["cat"] = info["cat"]
            cab = "✏️ Texto atualizado"
        gravar(d)
    publicar()
    await m.reply_text(B.limpar_texto(f"{cab}\n\n" + texto_item(i)), parse_mode=ParseMode.HTML, reply_markup=kb_item(i))
    return True


# ------------------------------------------------------------------ lembrete diário
async def tick(bot):
    """Chamado a cada rodada: publica o arquivo do dashboard e manda o resumo da manhã."""
    publicar()
    h = cfg().get("lembrete", "08:00")
    if not h or not B.CFG.get("gestor_chat_id"):
        return
    agora = datetime.now(B.FUSO)
    hh, mm = (int(x) for x in h.split(":"))
    d = dados()
    marca = agora.date().isoformat()
    if d.get("lembrete_dia") == marca or (agora.hour, agora.minute) < (hh, mm) or agora.hour >= hh + 3:
        return
    d["lembrete_dia"] = marca
    gravar(d)
    if not _abertas(d):
        return
    t, kb = texto_lista()
    await B.enviar(bot, B.CFG["gestor_chat_id"], "☀️ Bom dia! " + t, reply_markup=kb)


# ------------------------------------------------------------------ dashboard (arquivo criptografado)
def chave_b64() -> str:
    d = dados()
    if not d.get("chave"):
        d["chave"] = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode().rstrip("=")
        gravar(d)
    return d["chave"]


def _chave() -> bytes:
    k = chave_b64()
    return base64.urlsafe_b64decode(k + "=" * (-len(k) % 4))


def conteudo_publico() -> dict:
    d = dados()
    return {"gerado": datetime.now(B.FUSO).isoformat(timespec="seconds"),
            "hoje": B.hoje().isoformat(),
            "itens": [{k: v for k, v in i.items() if k in ("id", "texto", "alta", "prazo", "cat", "criado", "feito")}
                      for i in d["itens"].values()]}


def publicar():
    """Grava todo.enc (AES-256-GCM) na pasta do robô; a rodada do GitHub sobe junto com o estado."""
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ImportError:
        B.log.warning("TO DO: biblioteca cryptography não instalada; dashboard não atualizado")
        return
    nonce = secrets.token_bytes(12)
    bruto = json.dumps(conteudo_publico(), ensure_ascii=False).encode("utf-8")
    ct = AESGCM(_chave()).encrypt(nonce, bruto, b"todo1")
    (B.PASTA / "todo.enc").write_bytes(b"TODO1" + nonce + ct)


async def cmd_todo_link(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/todo_link → manda o link do dashboard; /todo_link novo → troca a chave (o link antigo para de funcionar)."""
    if not autorizado(update.effective_user.id):
        return
    if (context.args or [""])[0].lower() == "novo":
        d = dados()
        d.pop("chave", None)
        gravar(d)
        publicar()
    url = link_dashboard()
    await update.effective_message.reply_text(
        "📊 Dashboard das pendências (só quem tem este link consegue abrir):\n" + url
        + "\n\nAtualiza sozinho a cada rodada do robô (5 em 5 minutos). Para invalidar este link: /todo_link novo",
        disable_web_page_preview=True)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE, arg: str) -> bool:
    """Links do dashboard: t.me/robo?start=td_c_3 (concluir), td_v_3 (abrir), td_novo, td_lista."""
    m = update.effective_message
    if not autorizado(update.effective_user.id) or m.chat.type != "private":
        return False
    p = arg.split("_")
    if len(p) >= 2 and p[1] == "novo":
        r = await m.reply_text(B.limpar_texto(_PEDIDOS["novo"]), parse_mode=ParseMode.HTML,
                               reply_markup=ForceReply(selective=True, input_field_placeholder="Nova tarefa"))
        d = dados()
        d.setdefault("pedidos", {})[str(r.message_id)] = {"acao": "novo", "n": ""}
        gravar(d)
        return True
    if len(p) >= 3 and p[2].isdigit():
        d = dados()
        i = d["itens"].get(p[2])
        if not i:
            await m.reply_text("Essa tarefa não existe mais.")
            return True
        if p[1] == "c" and not i.get("feito"):
            i["feito"] = {"em": datetime.now(B.FUSO).isoformat(timespec="minutes"), "por": update.effective_user.full_name}
            gravar(d)
            publicar()
            t, kb = texto_lista()
            await m.reply_text(B.limpar_texto(f"✅ Tarefa {i['id']} concluída: {B.esc(_curto(i['texto'], 60))}\n\n" + t),
                               parse_mode=ParseMode.HTML, reply_markup=kb, disable_web_page_preview=True)
            return True
        await m.reply_text(B.limpar_texto(texto_item(i)), parse_mode=ParseMode.HTML, reply_markup=kb_item(i))
        return True
    t, kb = texto_lista()
    await m.reply_text(B.limpar_texto(t), parse_mode=ParseMode.HTML, reply_markup=kb, disable_web_page_preview=True)
    return True


def registrar_handlers(app):
    app.add_handler(CommandHandler(["todo", "tarefa", "tarefas"], cmd_todo))
    app.add_handler(CommandHandler("todo_link", cmd_todo_link))
    app.add_handler(CallbackQueryHandler(botao, pattern=r"^td\|"))
