"""Ar-condicionado no Telegram (roda na NUVEM; quem fala com a central é o notebook — ver ac_local.py).

/ac            imagem com os aparelhos + botões (ligar/desligar, desligamento automático, atualizar)
/ac_horario    23:30 [nomes]        desliga todos (ou só os que têm esses nomes) todo dia nesse horário
               10:00 ligar JERI     também dá para agendar ligar
/ac_horarios   lista e apaga horários
/configurar_ac dentro do tópico que vai receber os avisos do ar (erros, horários)
"""
from __future__ import annotations

import asyncio
import math
import io
import time
from datetime import date, datetime, timedelta, timezone

from telegram import InlineKeyboardButton as Bt, InlineKeyboardMarkup as Kb, InputMediaPhoto, Update
from telegram.constants import ParseMode
from telegram.ext import CallbackQueryHandler, CommandHandler, ContextTypes

import ac_imagem as AI

B = None
_CACHE = None
VALIDADE_MIN = 20


def setup(modulo_bot):
    global B
    B = modulo_bot


def _arq(nome):
    return B.DADOS / nome


def _agora():
    return datetime.now(B.FUSO)


# ------------------------------------------------------------------ dados
def retrato() -> dict:
    """Parte "ac" do retrato do notebook. Levanta erro com texto amigável se não der."""
    global _CACHE
    from tagme_local import TagmeCache
    if _CACHE is None:
        _CACHE = TagmeCache()
    d = _CACHE.baixar(max_idade_seg=25)
    ac = d.get("ac")
    if not ac:
        raise RuntimeError("o notebook da loja ainda não mandou dados do ar (falta subir a versão nova)")
    ger = datetime.fromisoformat(ac["gerado"])
    if (datetime.now(timezone.utc) - ger).total_seconds() / 60 > VALIDADE_MIN:
        raise RuntimeError(f"dados do ar parados desde {ger.astimezone(B.FUSO):%d/%m %H:%M}: "
                           "o notebook da loja parece desligado ou sem a janela do robô aberta")
    if ac.get("erro") and not ac.get("unidades"):
        r = ac.get("rede") or {}
        onde = f" · lida pelo notebook {r['nome']} (rede {r.get('ip') or '?'})" if r.get("nome") else ""
        raise RuntimeError(str(ac["erro"]) + onde)
    return ac


def retrato_tela() -> dict:
    """Para os MENUS (23/12): sem dados agora, mostra a última leitura boa, marcada com "sem_dados".
    As automações continuam usando retrato(), que nunca devolve dado velho."""
    try:
        return retrato()
    except Exception as e:
        u = B.ler(_arq("ac_ultimo.json"), {})
        return {"unidades": u.get("unidades") or [], "gerado": u.get("gerado"), "feitos": {},
                "sem_dados": str(e)[:200]}


def faixa_sem_dados(ac) -> str:
    if not ac.get("sem_dados"):
        return ""
    try:
        quando = f"última leitura: {datetime.fromisoformat(ac['gerado']).astimezone(B.FUSO):%d/%m %H:%M}"
    except Exception:
        quando = "ainda sem nenhuma leitura guardada"
    return (f"⚠️ <b>Sem dados do ar agora</b> ({quando})\n<i>{B.esc(ac['sem_dados'])}</i>\n"
            "Dá para navegar e mudar as regras. Ligar, desligar e ajustar só quando a leitura voltar.\n\n")


# botões que mandam ordem para os aparelhos: com a central fora, avisam em vez de fingir que mandaram
MANDAM = ("s", "ts", "tbg", "ecg", "tgo", "tp", "vs")


def pode_mandar(uid) -> bool:
    ok = {str(B.CFG.get("gestor_chat_id"))}
    ok |= {str(x) for x in ((B.CFG.get("ac_smart") or {}).get("autorizados") or [])}
    return str(uid) in ok


def pode_operar(uid, chat_id) -> bool:
    """Ligar/desligar/ajustar: qualquer pessoa dos grupos do robô (no privado, só o gestor/autorizados).
    Configurações (horários, regras) continuam só com o gestor (pode_mandar)."""
    if pode_mandar(uid):
        return True
    if (B.CFG.get("ac_smart") or {}).get("so_gestor"):
        return False
    grupos = {str(B.CFG.get(k)) for k in ("ac_grupo_chat_id", "grupo_chat_id", "tagme_grupo_chat_id",
                                          "fila_grupo_chat_id", "ac_ger_chat_id") if B.CFG.get(k)}
    grupos |= {str(c) for c, _ in (B.CFG.get("ac_extras") or [])}  # /configurar_ac tambem
    return str(chat_id) in grupos


def destino():
    if B.CFG.get("ac_grupo_chat_id"):
        return B.CFG["ac_grupo_chat_id"], (B.CFG.get("ac_topico_id") or None)
    return B.CFG.get("gestor_chat_id"), None


def destino_gerencia():
    """Grupo da gerência (/configurar_gerencia). Sem ele, vai para o tópico do ar."""
    if B.CFG.get("ac_ger_chat_id"):
        return B.CFG["ac_ger_chat_id"], (B.CFG.get("ac_ger_topico_id") or None)
    return destino()


async def avisar(bot, texto, para=None, **kw):
    chat, top = para or destino()
    if not chat:
        return None
    return await bot.send_message(chat, B.limpar_texto(texto), parse_mode=ParseMode.HTML,
                                  **({"message_thread_id": top} if top else {}), **kw)


def _ico(u):
    if str(u.get("erro", "0")) not in ("0", ""):
        return "🔴"
    return "🟢" if u.get("ligado") else "⚪"


# ------------------------------------------------------------------ telas
# ------------------------------------------------------------------ modo LIVRE (14/12, pedido do Pedro)
# Suspende TODAS as automações do ar (horários, períodos desligados, varredura, automático, alertas e
# conferências): os aparelhos ficam livres para qualquer mudança. Registra quem autorizou. Ao tocar em
# "Automático", tudo volta como estava configurado.
def livre() -> dict:
    return B.ler(_arq("ac_livre.json"), {}) if B else {}


def livre_ativo() -> bool:
    return bool(livre().get("ativo"))


def _botao_livre():
    if livre_ativo():
        return Bt("🤖 AUTOMÁTICO (voltar às regras)", callback_data="ac|lv|0")
    return Bt("🔓 LIVRE (suspender o robô)", callback_data="ac|lv|1")


def texto_livre() -> str:
    lv = livre()
    if not lv.get("ativo"):
        return ""
    return (f"🔓 <b>MODO LIVRE</b> desde {B.esc(lv.get('desde_txt', '?'))}, autorizado por "
            f"<b>{B.esc(lv.get('por', '?'))}</b>: o robô não liga, não desliga e não ajusta nada sozinho "
            "(só a varredura das 23:30).")


async def mudar_livre(bot, ligar: bool, quem: str, uid) -> str:
    lv = livre()
    agora = _agora()
    hist = lv.get("hist", [])[-30:]
    if ligar:
        lv = {"ativo": True, "por": quem, "uid": uid, "desde": agora.isoformat(),
              "desde_txt": agora.strftime("%d/%m %H:%M"), "hist": hist + [f"{agora:%d/%m %H:%M} LIVRE por {quem}"]}
        txt = (f"🔓 <b>Ar-condicionado em MODO LIVRE</b>\nAutorizado por <b>{B.esc(quem)}</b> às {agora:%H:%M}.\n"
               "Horários, períodos desligados, automático e alertas estão suspensos: os aparelhos "
               "ficam livres para qualquer mudança.\n🌙 A varredura das 23:30 continua valendo (segurança).\n"
               "Para voltar às regras: menu do ar → 🤖 AUTOMÁTICO.")
    else:
        dur = ""
        if lv.get("desde"):
            m = int((agora - datetime.fromisoformat(lv["desde"])).total_seconds() // 60)
            dur = f" (o livre durou {m // 60}h{m % 60:02d}, autorizado por {lv.get('por', '?')})"
        lv = {"ativo": False, "hist": hist + [f"{agora:%d/%m %H:%M} AUTOMÁTICO por {quem}"]}
        txt = (f"🤖 <b>Ar-condicionado de volta ao AUTOMÁTICO</b>\nPor <b>{B.esc(quem)}</b> às {agora:%H:%M}"
               f"{B.esc(dur)}.\nHorários, períodos desligados, varredura, automático e alertas voltaram a valer.")
    B.gravar(_arq("ac_livre.json"), lv)
    try:
        await avisar(bot, txt)
        g = B.CFG.get("gestor_chat_id")
        if g and str(g) != str(destino()[0]):
            await bot.send_message(g, B.limpar_texto(txt), parse_mode=ParseMode.HTML)
    except Exception:
        B.log.warning("AC: aviso do modo livre falhou", exc_info=True)
    return txt


def kb_menu():
    return Kb([[Bt("🔌 Ligar / desligar (áreas ou aparelhos)", callback_data="ac|m")],
               [Bt("🌡️ Temperatura", callback_data="ac|tm"), Bt("💨 Ventilador", callback_data="ac|vt")],
               [Bt("🏷️ Por área", callback_data="ac|a"), Bt("🔎 Quem está ligado", callback_data="ac|cfn")],
               [Bt("⏰ Horários", callback_data="ac|h"), Bt("📷 Ver imagem", callback_data="ac|img")],
               [Bt("🔓 Ligar fora do horário programado", callback_data="ac|lf")],
               [Bt("🧪 Testar equipamentos", callback_data="ac|tt"), Bt(f"🤖 Automático {AI._num(auto_cfg()['alvo'])}", callback_data="ac|au|v")],
               [Bt("🚀 Turbo 19°", callback_data="ac|tb"), Bt(f"🌿 Econômico {AI._num(ECO_TEMP)}", callback_data="ac|ec")],
               [Bt(_rotulo_pre(), callback_data="ac|pr|v")],
               [Bt(_rotulo_part(), callback_data="ac|pt|v")],
               [_botao_livre()],
               [Bt("📌 Fixar este menu aqui", callback_data="ac|fx|1")],
               [Bt("🔄 Atualizar", callback_data="ac|mr"), Bt("Fechar", callback_data="ac|x")]])


def kb_apos():
    """29/12: vai junto de todo pedido enviado, para não precisar procurar o menu no histórico."""
    return Kb([[Bt("☰ Menu do ar", callback_data="ac|menu")],
               [Bt("🔌 Ligar / desligar outro", callback_data="ac|m")]])


# ------------------------------------------------------------------ menu geral FIXADO (29/12, pedido do Pedro)
# Guardado em arquivo próprio (o ac_estado.json é regravado inteiro pelo vigiar). Um por conversa/tópico.
def menus_fixos() -> list[dict]:
    return B.ler(_arq("ac_menus.json"), {}).get("menus") or []


def _gravar_menus(lst):
    B.gravar(_arq("ac_menus.json"), {"menus": lst})


def _topico_de(m) -> int:
    return int(getattr(m, "message_thread_id", None) or 0) if getattr(m, "is_topic_message", None) else 0


def _mesma_msg(p, m) -> bool:
    return bool(p) and p.get("msg") == getattr(m, "message_id", None) and str(p.get("chat")) == str(m.chat.id)


def menu_fixo(ac) -> tuple[str, Kb, str]:
    """(texto, botões, assinatura) do menu fixado: os mesmos botões do menu, sem "Fechar"."""
    linhas = [list(x) for x in kb_menu().inline_keyboard][:-2]
    linhas.append([Bt("🔄 Atualizar", callback_data="ac|fx|r"), Bt("📌 Desafixar", callback_data="ac|fx|0")])
    lv = texto_livre()
    corpo = legenda(ac) + (f"\n{lv}" if lv else "")
    txt = (faixa_sem_dados(ac) + f"📌 <b>Menu do ar</b> · {_agora():%d/%m %H:%M}\n{corpo}\n\n"
           "Toque numa opção: ela abre no fim da conversa.")
    rot = "|".join(b.text for lin in linhas for b in lin)
    return txt, Kb(linhas), f"{corpo}|{rot}|{bool(ac.get('sem_dados'))}"


async def _atualizar_menu(bot, ac, p, forcar=False) -> bool:
    """False = a mensagem foi apagada (tirar da lista)."""
    txt, kb, assin = menu_fixo(ac)
    if not forcar and assin == p.get("assin") and time.time() - p.get("em", 0) < 15 * 60:
        return True
    try:
        await bot.edit_message_text(B.limpar_texto(txt), p["chat"], p["msg"], parse_mode=ParseMode.HTML,
                                    reply_markup=kb)
    except Exception as e:
        er = str(e).lower()
        if "not found" in er or "can't be edited" in er:
            return False
        if "not modified" not in er:
            B.log.warning("AC: não atualizei o menu fixado: %s", e)
            return True
    p.update(assin=assin, em=time.time())
    return True


async def menus_tick(bot, ac):
    lst = menus_fixos()
    if not lst:
        return
    ok = {(p["chat"], p["msg"]): p for p in lst if await _atualizar_menu(bot, ac, p)}
    vistos = {(p["chat"], p["msg"]) for p in lst}
    # relê antes de gravar: alguém pode ter fixado/desafixado enquanto atualizava
    _gravar_menus([ok.get((p["chat"], p["msg"]), p) for p in menus_fixos()
                   if (p["chat"], p["msg"]) in ok or (p["chat"], p["msg"]) not in vistos])


async def _tirar_menu(bot, p):
    for f in (bot.unpin_chat_message, bot.delete_message):
        try:
            await f(p["chat"], message_id=p["msg"])
        except Exception as e:
            B.log.info("AC: menu fixado antigo: %s", e)


async def fixar_menu(bot, msg, ac):
    """Manda o menu na conversa/tópico de "msg" e fixa. Se já havia um fixado ali, troca pelo novo."""
    txt, kb, assin = menu_fixo(ac)
    m = await msg.reply_text(B.limpar_texto(txt), parse_mode=ParseMode.HTML, reply_markup=kb)
    lst, top = menus_fixos(), _topico_de(m)
    velhos = [p for p in lst if str(p["chat"]) == str(m.chat.id) and int(p.get("top") or 0) == top]
    _gravar_menus([p for p in lst if p not in velhos]
                  + [{"chat": m.chat.id, "msg": m.message_id, "top": top, "assin": assin, "em": time.time()}])
    for p in velhos:
        await _tirar_menu(bot, p)
    try:
        await bot.pin_chat_message(m.chat.id, m.message_id, disable_notification=True)
    except Exception as e:
        B.log.warning("AC: não fixei o menu: %s", e)
        await msg.reply_text("O menu está pronto, mas não consegui fixar sozinho (o robô precisa ser administrador "
                             "com permissão de fixar mensagens). Fixe à mão: toque e segure no menu → Fixar.")


async def cmd_ac_fixar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not pode_mandar(update.effective_user.id):
        await update.effective_message.reply_text("Só o gestor pode fixar o menu do ar.")
        return
    await fixar_menu(context.bot, update.effective_message, await asyncio.to_thread(retrato_tela))


def kb_principal():
    return Kb([[Bt("🔌 Ligar / desligar (áreas ou aparelhos)", callback_data="ac|m")],
               [Bt("🌡️ Temperatura", callback_data="ac|tm"), Bt("💨 Ventilador", callback_data="ac|vt")],
               [Bt("🏷️ Por área", callback_data="ac|a"), Bt("⏰ Horários", callback_data="ac|h")],
               [Bt("🔎 Quem está ligado", callback_data="ac|cfn"), Bt("🔄 Atualizar", callback_data="ac|r")],
               [Bt("🔓 Ligar fora do horário programado", callback_data="ac|lf")],
               [Bt("🧪 Testar equipamentos", callback_data="ac|tt"), Bt(f"🤖 Automático {AI._num(auto_cfg()['alvo'])}", callback_data="ac|au|v")],
               [Bt("🚀 Turbo 19°", callback_data="ac|tb"), Bt(f"🌿 Econômico {AI._num(ECO_TEMP)}", callback_data="ac|ec")],
               [Bt(_rotulo_pre(), callback_data="ac|pr|v")],
               [Bt(_rotulo_part(), callback_data="ac|pt|v")],
               [_botao_livre()],
               [Bt("📌 Fixar este menu aqui", callback_data="ac|fx|1")]])


def legenda(ac) -> str:
    u = ac["unidades"]
    if not u:
        return "<b>Ar-condicionado</b>"
    lig = [x for x in u if x.get("ligado")]
    err = [x for x in u if str(x.get("erro", "0")) not in ("0", "")]
    L = [f"<b>Ar-condicionado</b>: {len(lig)} ligado(s) de {len(u)}"]
    for x in err:
        L.append(f"Erro em <b>{B.esc(x['nome'])}</b>: {AI.erro_txt(x['erro'])} 🚨")
    return "\n".join(L)


async def cmd_ac(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    ac = await asyncio.to_thread(retrato_tela)
    if ac.get("sem_dados"):  # 23/12: o menu completo abre sempre
        await msg.reply_text(B.limpar_texto(faixa_sem_dados(ac) + "O que você quer fazer?"), parse_mode=ParseMode.HTML,
                             reply_markup=kb_menu())
        return
    try:
        png = await asyncio.to_thread(AI.desenhar, ac["unidades"], ac.get("gerado"))
    except Exception as e:
        await msg.reply_text(f"Não consegui desenhar o painel agora: {str(e)[:150]}", reply_markup=kb_menu())
        return
    await msg.reply_photo(io.BytesIO(png), caption=legenda(ac), parse_mode=ParseMode.HTML,
                          reply_markup=kb_principal())


def _eh_painel(m) -> bool:
    """É mensagem que não pode ser trocada? Então a tela nova abre embaixo. Vale para o painel (e os extras),
    o menu fixado e um pedido que ainda espera a resposta do notebook (ela é escrita nessa mesma mensagem)."""
    est = B.ler(_arq("ac_estado.json"), {})
    fixas = [est.get("painel")] + list(est.get("paineis_extra") or []) + menus_fixos()
    fixas += list(B.ler(_arq("ac_pendentes.json"), {}).values())
    return any(_mesma_msg(p, m) for p in fixas)


def _volta_cb(volta: str) -> str:
    """'m' = lista geral; 'ar.2' = aparelhos da área 2; 'cf' = veio da conferência (só fecha)."""
    if volta in ("cf", "pn"):
        return "ac|x"
    if volta == "sel":
        return "ac|sk|ld|A|0|0"
    return "ac|ar|" + volta.split(".")[1] if volta.startswith("ar.") else "ac|m"


def kb_unidades(ac, area_i: int | None = None):
    u = ac["unidades"]
    if area_i is not None:
        u = [x for x in u if AI.area(x["nome"]) == AI.ORDEM[area_i]]
    u = sorted(u, key=lambda x: (AI.ORDEM.index(AI.area(x["nome"])), x["nome"]))
    volta = f"ar.{area_i}" if area_i is not None else "m"
    linhas, lin = [], []
    for x in u:
        lin.append(Bt(f"{_ico(x)} {x['nome'][:22]}", callback_data=f"ac|u|{x['id']}|{volta}"))
        if len(lin) == 2:
            linhas.append(lin)
            lin = []
    if lin:
        linhas.append(lin)
    on = sum(1 for x in u if x.get("ligado"))
    if area_i is not None:
        grupo = []
        if len(u) - on:
            grupo.append(Bt(f"🟢 Ligar todos ({len(u) - on})", callback_data=f"ac|c|1|a{area_i}|{volta}"))
        if on:
            grupo.append(Bt(f"⚪ Desligar todos ({on})", callback_data=f"ac|c|0|a{area_i}|{volta}"))
        if grupo:
            linhas.append(grupo)
        if len(u) > 1:  # 20/12: marcar vários aparelhos deste salão (☑️) e ligar/desligar só os marcados
            linhas.append([Bt("☑️ Escolher vários para ligar/desligar", callback_data=f"ac|sk|ld|U|{1 << area_i}|0")])
        linhas.append([Bt("⬅️ Áreas", callback_data="ac|a"), Bt("☰ Menu do ar", callback_data="ac|menu")])
    else:
        if on:
            linhas.append([Bt(f"⚪ Desligar TODOS os ligados ({on})", callback_data="ac|c|0|all|m")])
        linhas.append([Bt("☰ Menu do ar", callback_data="ac|menu"), Bt("Fechar", callback_data="ac|x")])
    return Kb(linhas)


def kb_areas(ac):
    linhas = []
    for i, a in enumerate(AI.ORDEM):
        lst = [x for x in ac["unidades"] if AI.area(x["nome"]) == a]
        if not lst:
            continue
        on = sum(1 for x in lst if x.get("ligado"))
        err = any(str(x.get("erro", "0")) not in ("0", "") for x in lst)
        linhas.append([Bt(f"{'🔴' if err else '🟢' if on else '⚪'} {a} · {on}/{len(lst)} ligados",
                          callback_data=f"ac|ar|{i}")])
    linhas.append([Bt("☰ Menu do ar", callback_data="ac|menu"), Bt("Fechar", callback_data="ac|x")])
    return Kb(linhas)


def alvos(ac, ligar: bool, quem: str) -> list[dict]:
    """Só os que precisam mudar."""
    u = ac["unidades"]
    if quem == "all":
        sel = u
    elif quem == "ev":
        sel = [x for x in u if evitar_bate(x["nome"])]
    elif quem.startswith("g"):  # todos de um alerta da gerência
        r = next((r for r in alertas_ger() if r["id"] == quem[1:]), None)
        sel = [x for x in u if r and _bate(x["nome"], r["filtro"])]
    elif quem.startswith("a"):
        a = AI.ORDEM[int(quem[1:])]
        sel = [x for x in u if AI.area(x["nome"]) == a]
    elif quem[:1] in ("m", "u"):  # 18/12: seleção com caixinhas
        sel = _alvos_teste(ac, quem)
    else:
        sel = [x for x in u if str(x["id"]) == quem]
    return [x for x in sel if bool(x.get("ligado")) != ligar]


def nome_alvo(quem: str, ac) -> str:
    if quem == "all":
        return "todos os aparelhos"
    if quem == "ev":
        return "os que não deveriam estar ligados"
    if quem.startswith("g"):
        r = next((r for r in alertas_ger() if r["id"] == quem[1:]), None)
        return r["filtro"] if r else "aparelhos"
    if quem.startswith("a"):
        return AI.ORDEM[int(quem[1:])]
    if quem.startswith("m"):
        return ", ".join(_areas_mask(int(quem[1:]))) or "nenhuma área"
    if quem.startswith("u"):
        us = _alvos_teste(ac, quem)
        return ", ".join(x["nome"] for x in us) if len(us) <= 3 else f"{len(us)} aparelhos escolhidos"
    x = next((x for x in ac["unidades"] if str(x["id"]) == quem), None)
    return x["nome"] if x else "aparelho"


async def botao(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    partes = q.data.split("|")
    acao = partes[1]
    if acao == "x":
        await q.answer()
        await q.message.delete()
        return
    ac = await asyncio.to_thread(retrato_tela)
    if ac.get("sem_dados"):
        if acao in MANDAM:
            await q.answer("Não mandei: a central do ar está sem resposta agora. Tente quando a leitura voltar, "
                           "ou use o controle/central na loja.", show_alert=True)
            return
        if acao in ("r", "pnr"):
            await q.answer("Ainda sem dados do ar: o que está na tela é a última leitura.", show_alert=True)
            return
        if not ac["unidades"] and acao not in ("lv", "menu", "h", "mr", "fx"):
            await q.answer("Ainda não tenho nenhuma leitura do ar guardada.", show_alert=True)
            return
    if acao == "r":
        png = await asyncio.to_thread(AI.desenhar, ac["unidades"], ac.get("gerado"))
        try:
            await q.edit_message_media(InputMediaPhoto(io.BytesIO(png), caption=legenda(ac),
                                                       parse_mode=ParseMode.HTML), reply_markup=kb_principal())
            await q.answer("Atualizado")
        except Exception:
            await q.answer("Já está atualizado")
        return
    async def tela(texto, kb):
        texto = faixa_sem_dados(ac) + texto
        # da imagem: menu novo embaixo; de um menu em texto: troca o próprio menu (navegação)
        if q.message.photo or _eh_painel(q.message):
            await q.message.reply_text(B.limpar_texto(texto), parse_mode=ParseMode.HTML, reply_markup=kb)
        else:
            await q.edit_message_text(B.limpar_texto(texto), parse_mode=ParseMode.HTML, reply_markup=kb)

    if acao == "fx":  # 29/12: menu geral fixado (1 = fixar aqui, 0 = desafixar, r = atualizar)
        op = partes[2]
        if op == "r":
            lst = menus_fixos()
            for p in lst:
                if _mesma_msg(p, q.message):
                    await _atualizar_menu(context.bot, ac, p, forcar=True)
            _gravar_menus(lst)
            await q.answer("Ainda sem dados do ar" if ac.get("sem_dados") else "Atualizado")
            return
        if not pode_mandar(q.from_user.id):
            await q.answer("Só o gestor fixa ou desafixa o menu.", show_alert=True)
            return
        if op == "1":
            await q.answer("Fixando o menu…")
            await fixar_menu(context.bot, q.message, ac)
        else:
            await q.answer("Menu desafixado")
            _gravar_menus([p for p in menus_fixos() if not _mesma_msg(p, q.message)])
            await _tirar_menu(context.bot, {"chat": q.message.chat.id, "msg": q.message.message_id})
        return
    if acao == "lv":  # modo LIVRE global (1 = suspender o robô, 0 = voltar ao automático)
        quer = partes[2] == "1"
        if not pode_operar(q.from_user.id, q.message.chat.id):
            await q.answer("Sem permissão para mudar o ar aqui.", show_alert=True)
            return
        nome = (getattr(q.from_user, "full_name", None) or getattr(q.from_user, "first_name", "") or "alguém")
        if len(partes) < 4:  # confirmação
            await q.answer()
            if quer:
                txt = ("🔓 <b>Modo LIVRE</b>\nSuspende as automações do ar: horários, períodos desligados, "
                       "automático e alertas. Os aparelhos ficam livres até alguém tocar em 🤖 AUTOMÁTICO.\n"
                       "🌙 A varredura das 23:30 continua valendo (segurança).\n\n"
                       f"Quem autoriza: <b>{B.esc(nome)}</b>. Confirma?")
            else:
                txt = (texto_livre() + "\n\n🤖 Voltar ao <b>automático</b>? As regras configuradas voltam a valer na "
                       f"hora.\nQuem autoriza: <b>{B.esc(nome)}</b>.")
            await tela(txt, Kb([[Bt("✅ Confirmar", callback_data=f"ac|lv|{partes[2]}|ok"),
                                 Bt("Cancelar", callback_data="ac|menu")]]))
            return
        if quer == livre_ativo():
            await q.answer("Já está assim.", show_alert=True)
            return
        await q.answer("Feito.")
        txt = await mudar_livre(context.bot, quer, nome, q.from_user.id)
        await tela(txt, kb_principal())
        return
    if acao == "au":  # controle automático (alvo 22° desde 21/12)
        op = partes[2]
        if op == "tp":
            await q.answer()
            await tela(texto_temperaturas(ac), Kb([[Bt("🔄 Atualizar", callback_data="ac|au|tp"),
                                                    Bt("⬅️ Voltar", callback_data="ac|au|v")]]))
            return
        if op in ("t21", "t22", "t23"):
            if not pode_mandar(q.from_user.id):
                await q.answer("Só o gestor muda o alvo do automático.", show_alert=True)
                return
            c = B.ler(_arq("ac_auto.json"), {})
            c["alvo"] = float(op[1:])
            B.gravar(_arq("ac_auto.json"), c)
            est = B.ler(_arq("ac_estado.json"), {})
            _auto_log(est.setdefault("auto", {}), f"alvo → {AI._num(c['alvo'])} por "
                      + (getattr(q.from_user, "first_name", "") or ""))
            B.gravar(_arq("ac_estado.json"), est)
            await q.answer(f"Alvo {AI._num(c['alvo'])} ✅ (os aparelhos ajustam em até 5 min)")
            txt, kb = texto_auto(ac, B.ler(_arq("ac_estado.json"), {}))
            await tela(txt, kb)
            return
        if op in ("p1", "p3", "ph", "r", "on", "off"):
            if not pode_mandar(q.from_user.id) and op in ("on", "off"):
                await q.answer("Só o gestor liga/desliga o automático.", show_alert=True)
                return
            c = B.ler(_arq("ac_auto.json"), {})
            if op in ("p1", "p3"):
                c["pausa_ate"] = time.time() + 3600 * int(op[1])
            elif op == "ph":  # livre até o desligamento da noite de hoje
                hj = _agora()
                h, m = map(int, _fim_noite(hj).split(":"))
                c["pausa_ate"] = max(hj.replace(hour=h, minute=m, second=0).timestamp(), time.time() + 3600)
            elif op == "r":
                c.pop("pausa_ate", None)
            else:
                c["ligado"] = op == "on"
            B.gravar(_arq("ac_auto.json"), c)
            nome = getattr(q.from_user, "first_name", "") or ""
            est = B.ler(_arq("ac_estado.json"), {})
            _auto_log(est.setdefault("auto", {}), {"p1": "livre por 1 h", "p3": "livre por 3 h",
                                                    "ph": "livre até fechar hoje", "r": "voltou ao automático",
                                                    "on": "automático ligado", "off": "automático desligado"}[op]
                      + f" por {nome}")
            B.gravar(_arq("ac_estado.json"), est)
        await q.answer()
        txt, kb = texto_auto(ac, B.ler(_arq("ac_estado.json"), {}))
        await tela(txt, kb)
        return
    if acao in ("pa", "pv"):  # abre uma área no painel / volta ao resumo
        est = B.ler(_arq("ac_estado.json"), {})
        vista = int(partes[2]) if acao == "pa" else None
        pn = est.get("painel") or {}
        if pn.get("msg") == q.message.message_id:
            pn.update(vista=vista, vista_em=time.time())
            await painel_tick(context.bot, ac, est, forcar=True)
            B.gravar(_arq("ac_estado.json"), est)
        else:
            txt, kb, _ = painel(ac, vista)
            try:
                await q.edit_message_text(B.limpar_texto(txt), parse_mode=ParseMode.HTML, reply_markup=kb)
            except Exception:
                pass
        await q.answer()
        return
    if acao == "pnr":
        est = B.ler(_arq("ac_estado.json"), {})
        if est.get("painel") and est["painel"].get("msg") == q.message.message_id:
            await painel_tick(context.bot, ac, est, forcar=True)
            B.gravar(_arq("ac_estado.json"), est)
        else:
            txt, kb, _ = painel(ac)
            try:
                await q.edit_message_text(B.limpar_texto(txt), parse_mode=ParseMode.HTML, reply_markup=kb)
            except Exception:
                pass
        await q.answer("Atualizado")
        return
    if acao == "mr":  # 17/12: atualizar o menu em texto (o "r" é o da imagem)
        try:
            await q.edit_message_text(B.limpar_texto(faixa_sem_dados(ac) + legenda(ac) + "\n\nO que você quer fazer?"),
                                      parse_mode=ParseMode.HTML, reply_markup=kb_menu())
            await q.answer("Ainda sem dados do ar" if ac.get("sem_dados") else "Atualizado")
        except Exception:
            await q.answer("Já está atualizado")
        return
    if acao == "menu":
        await q.answer()
        await tela(legenda(ac) + "\n\nO que você quer fazer?", kb_menu())
        return
    if acao == "h":
        await q.answer()
        t = tela_horarios()
        await tela(t["text"], t["reply_markup"])
        return
    if acao == "cfn":
        await q.answer()
        txt, kb = texto_conferencia(ac, _agora().strftime("%H:%M"))
        await tela(txt, kb or Kb([[Bt("☰ Menu do ar", callback_data="ac|menu")]]))
        return
    if acao == "img":
        await q.answer()
        png = await asyncio.to_thread(AI.desenhar, ac["unidades"], ac.get("gerado"))
        await q.message.reply_photo(io.BytesIO(png), caption=legenda(ac), parse_mode=ParseMode.HTML,
                                    reply_markup=kb_principal())
        return
    if not pode_operar(q.from_user.id, q.message.chat.id):
        await q.answer("Ligar/desligar o ar só pelo grupo do robô (no privado, só o gestor).", show_alert=True)
        return
    if acao == "vz":  # confirmação de comando de voz
        import voz
        await voz.confirmar(q, context, partes[2])
        return
    if acao in ("tp", "tn"):  # pergunta "ajustar para 23°?"
        await botao_ajuste(q, context, acao, partes[2], ac)
        return
    volta_pedida = partes[4] if acao == "c" and len(partes) > 4 else (partes[3] if acao == "u" and len(partes) > 3 else "")

    async def mostrar(texto, kb):
        texto = faixa_sem_dados(ac) + texto
        # a partir da imagem ou da conferência: manda um menu novo; dentro de um menu: troca o próprio menu
        if q.message.photo or volta_pedida in ("cf", "pn") or _eh_painel(q.message):
            await q.message.reply_text(B.limpar_texto(texto), parse_mode=ParseMode.HTML, reply_markup=kb)
        else:
            await q.edit_message_text(B.limpar_texto(texto), parse_mode=ParseMode.HTML, reply_markup=kb)

    LEG = "Toque no aparelho para ligar ou desligar só ele\nLegenda: 🟢 ligado · ⚪ desligado · 🔴 com erro"
    if acao == "m":  # 18/12: ligar/desligar com caixinhas (☑️)
        await q.answer()
        await mostrar(*tela_sel(ac, "ld", "A", 0, 0))
    elif acao == "sk":  # 18/12: tela de seleção (cada botão leva o estado seguinte)
        await q.answer()
        modo, nivel, am, um = partes[2], partes[3], int(partes[4]), int(partes[5] or "0", 16)
        if modo == "lf" and not bloqueios_ativos():
            await mostrar("🔓 Agora <b>não há período desligado</b> valendo: pode ligar normalmente.",
                          Kb([[Bt("⬅️ Voltar", callback_data="ac|menu")]]))
            return
        await mostrar(*tela_sel(ac, modo, nivel, am, um))
    elif acao == "a":
        await q.answer()
        await mostrar("Escolha a área. Dentro dela você liga/desliga um aparelho só ou a área inteira.",
                      kb_areas(ac))
    elif acao == "ar":
        i = int(partes[2])
        await q.answer()
        if len(partes) > 3 and partes[3] == "pn":  # veio do painel fixado: não mexe no painel, abre embaixo
            await q.message.reply_text(B.limpar_texto(f"<b>{AI.ORDEM[i]}</b>\n{LEG}"), parse_mode=ParseMode.HTML,
                                       reply_markup=kb_unidades(ac, i))
        else:
            await mostrar(f"<b>{AI.ORDEM[i]}</b>\n{LEG}", kb_unidades(ac, i))
    elif acao == "u":
        x = next((x for x in ac["unidades"] if str(x["id"]) == partes[2]), None)
        volta = partes[3] if len(partes) > 3 else "m"
        if not x:
            await q.answer("Aparelho não encontrado", show_alert=True)
            return
        await q.answer()
        ligar = not x.get("ligado")
        erro = str(x.get("erro", "0")) not in ("0", "")
        await mostrar(
            f"<b>{B.esc(x['nome'])}</b> está <b>{'ligado' if x.get('ligado') else 'desligado'}</b>"
            f" (ambiente {AI._num(x.get('temp'))}, ajuste {AI._num(x.get('alvo'))})."
            + (f"\nCom erro: {AI.erro_txt(x['erro'])}" if erro else "")
            + f"\n\n{'Ligar' if ligar else 'Desligar'} só este aparelho?",
            Kb([[Bt(f"✅ Sim, {'ligar' if ligar else 'desligar'}", callback_data=f"ac|s|{int(ligar)}|{x['id']}"),
                 Bt("Cancelar" if volta in ("cf", "pn") else "⬅️ Voltar", callback_data=_volta_cb(volta))]]
               + ([[Bt("🌡️ Ajustar a temperatura dele", callback_data=f"ac|tu|{x['id']}")]] if x.get("ligado") else [])))
    elif acao == "lf":  # ligar fora do horário programado: escolher o que liberar
        await q.answer()
        ativos = bloqueios_ativos()
        if not ativos:
            await mostrar("🔓 Agora <b>não há período desligado</b> valendo: pode ligar normalmente.\n"
                          + "Períodos programados: " + "; ".join(f"{r['inicio']}–{r['fim']}" for r in bloqueios()),
                          Kb([[Bt("☰ Menu do ar", callback_data="ac|menu")]]))
            return
        r = ativos[0]
        txt, kb = tela_sel(ac, "lf", "A", 0, 0)
        await mostrar(txt.replace("até o fim do período", f"até as <b>{r['fim']}</b> (fim do período desligado)"), kb)
    elif acao == "lfg":
        quem = partes[2]
        lst = _alvos_teste(ac, quem)
        liberar_no_bloqueio([x["id"] for x in lst])
        r = (bloqueios_ativos() or [{"fim": "o fim do período"}])[0]
        # também fora do automático 23° até o fim do período (senão ele trava em 23° e faz rodízio)
        try:
            hj = _agora()
            hh, mm = map(int, (r.get("fim") or "").split(":")) if ":" in str(r.get("fim")) else (hj.hour + 3, 0)
            ate = hj.replace(hour=min(hh, 23), minute=mm, second=0).timestamp()
            folga = B.ler(_arq("ac_folga.json"), {})  # arquivo próprio: o auto_tick junta com o "manual"
            for x in lst:
                folga[str(x["id"])] = max(folga.get(str(x["id"]), 0), ate)
            B.gravar(_arq("ac_folga.json"), folga)
        except Exception:
            B.log.warning("AC: não tirei do automático os liberados", exc_info=True)
        nome = getattr(q.from_user, "first_name", None) or "alguém"
        await q.answer("Liberado!")
        desl = [x for x in lst if not x.get("ligado")]
        kb = Kb([[Bt(f"🟢 Ligar agora os desligados ({len(desl)})", callback_data=f"ac|c|1|{quem}|cf")],
                 [Bt("☰ Menu do ar", callback_data="ac|menu")]]) if desl else kb_apos()
        txt = (f"🔓 <b>{B.esc(nome_alvo(quem, ac)[:1].upper() + nome_alvo(quem, ac)[1:])} liberado(s) até {r['fim']}</b> (por {B.esc(nome)}).\n"
               "O robô não vai desligar esses aparelhos até o fim do período. Pode ligar pelo controle, pela central "
               "ou aqui.")
        try:
            await q.message.reply_text(B.limpar_texto(txt), parse_mode=ParseMode.HTML, reply_markup=kb)
        except Exception:
            pass
    elif acao == "pt":  # 24/12: partida das 11h em turbo
        op = partes[2] if len(partes) > 2 else "v"
        c = part_cfg()
        if op == "go":
            if ac.get("sem_dados"):
                await q.answer("Não mandei: a central do ar está sem resposta agora.", show_alert=True)
                return
            await q.answer("Ligando…")
            try:
                await q.edit_message_reply_markup(None)
            except Exception:
                pass
            est = B.ler(_arq("ac_estado.json"), {})
            await part_iniciar(context.bot, ac, est, {"dia": _agora().date().isoformat()})
            B.gravar(_arq("ac_estado.json"), est)
            return
        if op in ("on", "off"):
            c["ativo"] = op == "on"
        elif op == "a":
            a = AI.ORDEM[int(partes[3])]
            c["areas"] = [x for x in c["areas"] if x != a] if a in c["areas"] else c["areas"] + [a]
        if op != "v":
            c["por"] = f"{q.from_user.first_name} em {_agora():%d/%m %H:%M}"
            B.gravar(_arq("ac_partida.json"), c)
        await q.answer("Pronto ✅" if op != "v" else None)
        await mostrar(*tela_part(ac))
    elif acao == "pr":  # 20/12: "Abertura de casa" (liga alguns aparelhos 8:30–10:00 a 22°)
        op = partes[2] if len(partes) > 2 else "v"
        c = pre_cfg()
        hoje = _agora().date()
        quem_ = q.from_user.first_name if q.from_user else "?"
        if op == "on":
            c.update({"ativo": True, "so_dia": None})
        elif op == "off":
            c.update({"ativo": False, "so_dia": None})
        elif op == "um":
            c.update({"so_dia": _pre_dia_unico().isoformat()})
        if op in ("on", "off", "um"):
            c["por"] = f"{quem_} em {_agora():%d/%m %H:%M}"
            B.gravar(_arq("ac_pre.json"), c)
            await q.answer("Pronto ✅")
        else:
            await q.answer()
        await mostrar(*tela_pre(ac))
    elif acao in ("tb", "ec"):  # 17/12 TURBO / ECONÔMICO: todos os aparelhos do salão ligados (áreas do automático)
        await q.answer()
        padrao = sum(1 << i for i, a in enumerate(AI.ORDEM) if a in AUTO_AREAS)
        mk = int(partes[2]) if len(partes) > 2 and partes[2].isdigit() else padrao
        areas_sel = _areas_mask(mk)
        us = [x for x in ac["unidades"] if AI.area(x["nome"]) in areas_sel]
        desl = [x for x in us if not x.get("ligado")]
        if acao == "tb":
            tt, cab = TURBO_TEMP, "🚀 <b>TURBO</b>"
        else:
            tt, cab = ECO_TEMP, "🌿 <b>MODO ECONÔMICO</b>"
        cab += f": <b>todos</b> os aparelhos das áreas marcadas ligados e ajustados em <b>{AI._num(tt)}</b>"
        cab += ", com o <b>ventilador no máximo</b>." if acao == "tb" else "."
        g, ic = ("tbg", "🚀") if acao == "tb" else ("ecg", "🌿")
        linhas, lin = [], []
        for i, a in enumerate(AI.ORDEM):  # 18/12: escolher as áreas com caixinhas (já vem com o salão marcado)
            n = sum(1 for x in ac["unidades"] if AI.area(x["nome"]) == a)
            if not n:
                continue
            lin.append(Bt(f"{'☑️' if mk & (1 << i) else '⬜'} {a.replace('Salão ', '')} ({n})",
                          callback_data=f"ac|{acao}|{mk ^ (1 << i)}"))
            if len(lin) == 2:
                linhas.append(lin)
                lin = []
        if lin:
            linhas.append(lin)
        if us:
            txt = (f"{cab}\nMarcadas: {B.esc(', '.join(a.replace('Salão ', '') for a in areas_sel))} · "
                   f"{len(us) - len(desl)} de {len(us)} ligados"
                   + (f" (vão ligar <b>{len(desl)}</b>)." if desl else " (já estão todos ligados).")
                   + "\nEnquanto valer, o robô <b>não desliga</b> nem muda esses aparelhos (sem rodízio do automático "
                   "e sem período desligado). O desligamento da noite e a varredura das 23:30 continuam valendo."
                   "\n\nToque nas áreas para marcar/desmarcar (☑️) e escolha <b>por quanto tempo</b>:")
            linhas += [[Bt(f"{ic} 1 hora", callback_data=f"ac|{g}|1|{mk}"),
                        Bt(f"{ic} 2 horas", callback_data=f"ac|{g}|2|{mk}")],
                       [Bt(f"{ic} Até fechar hoje", callback_data=f"ac|{g}|h|{mk}")]]
        else:
            txt = f"{cab}\n\nMarque pelo menos uma área (☑️)."
        linhas.append([Bt("⬅️ Voltar", callback_data="ac|menu")])
        await mostrar(txt, Kb(linhas))
    elif acao in ("tbg", "ecg"):
        eco = acao == "ecg"
        modo, ic = ("MODO ECONÔMICO", "🌿") if eco else ("TURBO", "🚀")
        tt = ECO_TEMP if eco else TURBO_TEMP
        areas_sel = _areas_mask(int(partes[3])) if len(partes) > 3 and partes[3].isdigit() else AUTO_AREAS
        us = [x for x in ac["unidades"] if AI.area(x["nome"]) in areas_sel]
        if not us:
            await q.answer("Marque pelo menos uma área.", show_alert=True)
            return
        desl = [x for x in us if not x.get("ligado")]
        hj = _agora()
        if partes[2] == "h":
            h, m = map(int, _fim_noite(hj).split(":"))
            ate = max(hj.replace(hour=h, minute=m, second=0).timestamp(), time.time() + 3600)
        else:
            ate = time.time() + 3600 * int(partes[2])
        ate_txt = datetime.fromtimestamp(ate, hj.tzinfo).strftime("%H:%M")
        nome = getattr(q.from_user, "first_name", None) or "alguém"
        try:
            folga = B.ler(_arq("ac_folga.json"), {})
            for x in us:
                folga[str(x["id"])] = max(folga.get(str(x["id"]), 0), ate)
            B.gravar(_arq("ac_folga.json"), folga)
            liberar_no_bloqueio([x["id"] for x in us])
            est = B.ler(_arq("ac_estado.json"), {})
            _auto_log(est.setdefault("auto", {}), f"{modo} até {ate_txt} por {nome}")
            B.gravar(_arq("ac_estado.json"), est)
        except Exception:
            B.log.warning("AC: %s não gravou a folga", modo, exc_info=True)
        await q.answer("Enviando…")
        orig = f"{'eco' if eco else 'turbo'}:{q.from_user.id}"
        lig_txt = (f"ligar {len(desl)} aparelho(s) ({B.esc(', '.join(x['nome'] for x in desl[:12]))}"
                   f"{' …' if len(desl) > 12 else ''})") if desl else ""
        if desl:
            txt = (f"⏳ {ic} <b>{modo} até {ate_txt}</b>: pedido para {lig_txt}, por {B.esc(nome)}, enviado ao "
                   "notebook da loja. O resultado aparece aqui em alguns minutos.")
            await pedir(context.bot, True, desl, orig, q.message.chat.id, q.message.message_id, txt, editar=True)
        if eco:
            vent_ate_agora([x["id"] for x in us])  # saiu do turbo: o ventilador já pode voltar
        else:
            vent_guardar(us, ate)
        vmax = None if eco else "MAX"
        if True:  # depois de ligar (o notebook faz os pedidos na ordem), ajusta a temperatura de todos
            t2 = (f"⏳ {ic} <b>{modo} até {ate_txt}</b>: ajuste de <b>{AI._num(tt)}</b>{'' if eco else ' e ventilador no máximo'} nos {len(us)} aparelhos "
                  f"do salão, por {B.esc(nome)}, enviado ao notebook da loja. O resultado aparece aqui em alguns minutos.")
            if desl:
                m2 = await q.message.reply_text(B.limpar_texto(t2), parse_mode=ParseMode.HTML, reply_markup=kb_apos())
                await pedir(context.bot, True, us, orig, m2.chat.id, m2.message_id, t2, editar=False, temp=tt,
                            vent=vmax)
            else:
                await pedir(context.bot, True, us, orig, q.message.chat.id, q.message.message_id, t2, editar=True,
                            temp=tt, vent=vmax)
    elif acao == "tt":  # testar equipamentos: escolher todos ou uma área
        await q.answer()
        est = B.ler(_arq("ac_estado.json"), {})
        if est.get("teste"):
            fim = datetime.fromisoformat(est["teste"]["fim"])
            await mostrar(f"🧪 Já tem um teste rodando (termina às {fim:%H:%M}).",
                          Kb([[Bt("☰ Menu do ar", callback_data="ac|menu")]]))
            return
        await mostrar(*tela_teste(ac, 0))
    elif acao == "tk":  # marca/desmarca uma área do teste
        await q.answer()
        mask = int(partes[2]) ^ (1 << int(partes[3]))
        await mostrar(*tela_teste(ac, mask))
    elif acao == "tc":  # confirmar
        quem = partes[2]
        lst = _alvos_teste(ac, quem)
        await q.answer()
        await mostrar(f"🧪 Testar <b>{len(lst)}</b> aparelho(s) de {B.esc(nome_alvo(quem, ac))}?\n"
                      f"Todos vão ligar em {TESTE_MIN} min a {TESTE_TEMP:g}° e depois voltam como estavam.",
                      Kb([[Bt("✅ Sim, começar o teste", callback_data=f"ac|tgo|{quem}"),
                           Bt("⬅️ Voltar", callback_data="ac|tt")]]))
    elif acao == "tgo":
        await q.answer("Começando o teste…")
        await iniciar_teste(context.bot, ac, partes[2], q)
    elif acao == "tm":  # 18/12: ajustar temperatura com caixinhas (☑️)
        lig = [x for x in ac["unidades"] if x.get("ligado")]
        await q.answer()
        if lig:
            await mostrar(*tela_sel(ac, "tp", "A", 0, 0))
            return
        if not lig:
            await mostrar("Nenhum aparelho ligado agora para ajustar a temperatura.",
                          Kb([[Bt("☰ Menu do ar", callback_data="ac|menu")]]))
            return
        linhas, lin = [], []
        for x in lig:
            lin.append(Bt(f"{x['nome'][:16]} ({AI._num(x.get('alvo'))})", callback_data=f"ac|tu|{x['id']}"))
            if len(lin) == 2:
                linhas.append(lin)
                lin = []
        if lin:
            linhas.append(lin)
        if len(lig) > 1:
            linhas.append([Bt(f"🌡️ Todos os ligados ({len(lig)})", callback_data="ac|tu|all")])
        linhas.append([Bt("☰ Menu do ar", callback_data="ac|menu")])
        await mostrar("<b>Ajustar temperatura</b>\nEscolha o aparelho (entre parênteses: o ajuste atual).",
                      Kb(linhas))
    elif acao == "vt":  # 24/12: ventilador
        await q.answer()
        if not any(x.get("ligado") for x in ac["unidades"]):
            await mostrar("Nenhum aparelho ligado agora para mudar o ventilador.",
                          Kb([[Bt("⬅️ Voltar", callback_data="ac|menu")]]))
            return
        await mostrar(*tela_sel(ac, "vt", "A", 0, 0))
    elif acao == "vu":
        lst = _alvos_temp(ac, partes[2])
        if not lst:
            await q.answer("Aparelho não encontrado ou desligado.", show_alert=True)
            return
        await q.answer()
        cont = {}
        for x in lst:
            cont[vent_txt(x.get("vent"))] = cont.get(vent_txt(x.get("vent")), 0) + 1
        bts = [Bt("🌪️ Máximo", callback_data=f"ac|vs|{partes[2]}|MAX")]
        bts += [Bt(vent_txt(v).capitalize(), callback_data=f"ac|vs|{partes[2]}|{v}") for v in vent_opcoes(ac)]
        linhas = [bts[i:i + 2] for i in range(0, len(bts), 2)] + [[Bt("⬅️ Voltar", callback_data="ac|vt")]]
        await mostrar(f"💨 <b>Ventilador de {len(lst)} aparelho(s)</b>\nAgora: "
                      + ", ".join(f"{n} em {B.esc(k)}" for k, n in cont.items()) + "\nEscolha a velocidade:", Kb(linhas))
    elif acao == "vs":
        lst, v = _alvos_temp(ac, partes[2]), partes[3]
        if not lst:
            await q.answer("Aparelho não encontrado ou desligado.", show_alert=True)
            return
        await q.answer("Enviando…")
        quem = getattr(q.from_user, "first_name", None) or "alguém"
        vent_esquecer([x["id"] for x in lst])  # escolha da pessoa: o fim do turbo não desfaz
        txt = (f"⏳ Ventilador em <b>{vent_txt(v)}</b> (pedido por {B.esc(quem)}): "
               + ", ".join(B.esc(x["nome"]) for x in lst) + ". O resultado aparece aqui em alguns minutos.")
        await pedir(context.bot, True, lst, f"vent:{q.from_user.id}", q.message.chat.id, q.message.message_id,
                    txt, editar=True, vent=v)
    elif acao == "tu":  # escolher a temperatura
        alvo = partes[2]
        lig = [x for x in ac["unidades"] if x.get("ligado")]
        lst = _alvos_temp(ac, alvo)
        if not lst:
            await q.answer("Aparelho não encontrado ou desligado.", show_alert=True)
            return
        await q.answer()
        nome = (f"todos os ligados ({len(lst)})" if alvo == "all" else
                f"{nome_alvo(alvo, ac)} ({len(lst)} ligado(s))" if alvo[:1] in ("m", "u") else lst[0]["nome"])
        atual = "" if alvo == "all" or alvo[:1] in ("m", "u") else f"\nAgora: ambiente {AI._num(lst[0].get('temp'))}, ajuste {AI._num(lst[0].get('alvo'))}."
        temps = [18, 20, 21, 22, 23, 24, 25, 26]
        linhas = [[Bt(f"{t}°", callback_data=f"ac|ts|{alvo}|{t}") for t in temps[:4]],
                  [Bt(f"{t}°", callback_data=f"ac|ts|{alvo}|{t}") for t in temps[4:]],
                  [Bt("⬅️ Voltar", callback_data="ac|tm")]]
        await mostrar(f"<b>Temperatura para {B.esc(nome)}</b>{atual}\nEscolha a nova temperatura:", Kb(linhas))
    elif acao == "ts":  # manda o ajuste
        alvo, temp = partes[2], float(partes[3])
        lst = _alvos_temp(ac, alvo)
        if not lst:
            await q.answer("Aparelho não encontrado.", show_alert=True)
            return
        await q.answer("Enviando…")
        quem = getattr(q.from_user, "first_name", None) or "alguém"
        txt = (f"⏳ Ajustando para <b>{AI._num(temp)}</b> (pedido por {B.esc(quem)}): "
               + ", ".join(B.esc(x["nome"]) for x in lst) + ". O resultado aparece aqui em alguns minutos.")
        await pedir(context.bot, True, lst, f"temp:{q.from_user.id}", q.message.chat.id, q.message.message_id,
                    txt, editar=True, temp=temp)
    elif acao == "c":
        ligar, quem = partes[2] == "1", partes[3]
        volta = partes[4] if len(partes) > 4 else "m"
        lst = alvos(ac, ligar, quem)
        if not lst:
            await q.answer(f"Nada a fazer: já está {'ligado' if ligar else 'desligado'}.", show_alert=True)
            return
        await q.answer()
        nomes = ", ".join(x["nome"] for x in lst[:12]) + (" …" if len(lst) > 12 else "")
        await mostrar(
            f"{'Ligar' if ligar else 'Desligar'} <b>{len(lst)}</b> aparelho(s) de {B.esc(nome_alvo(quem, ac))}?"
            f"\n{B.esc(nomes)}",
            Kb([[Bt(f"✅ Sim, {'ligar' if ligar else 'desligar'} {len(lst)}",
                    callback_data=f"ac|s|{partes[2]}|{quem}"),
                 Bt("Cancelar" if volta in ("cf", "pn") else "⬅️ Voltar", callback_data=_volta_cb(volta))]]))
    elif acao == "s":
        ligar, quem = partes[2] == "1", partes[3]
        lst = alvos(ac, ligar, quem)
        if not lst:
            await q.answer("Já está assim, nada a fazer.", show_alert=True)
            return
        await q.answer("Enviando…")
        if ligar:
            liberar_no_bloqueio([x["id"] for x in lst])
        txt = (f"⏳ Pedido para <b>{'ligar' if ligar else 'desligar'}</b> {B.esc(nome_alvo(quem, ac))}"
               f" ({len(lst)} aparelho(s)), pedido por {B.esc(getattr(q.from_user, 'first_name', None) or 'alguém')}, enviado ao notebook da loja. O resultado aparece aqui em alguns minutos.")
        await pedir(context.bot, ligar, lst, f"telegram:{q.from_user.id}", q.message.chat.id,
                    q.message.message_id, txt, editar=True)


_ULT_ERRO_PEDIDO = 0.0


# 23/12 (segurança): o robô nunca liga nem ajusta SOZINHO um aparelho com erro (desligar pode).
def _com_erro(u) -> bool:
    return str(u.get("erro", "0")) not in ("0", "")


def _origem_auto(origem) -> bool:
    return str(origem).split(":")[0] in ("horario", "pre", "bloqueio", "auto", "partida")


async def avisar_pulados(bot, pulados):
    """Diz no tópico do ar quais aparelhos ficaram de fora por erro (cada aparelho/código 1 vez por dia)."""
    st = B.ler(_arq("ac_pulados.json"), {})
    hoje = _agora().date().isoformat()
    if st.get("dia") != hoje:
        st = {"dia": hoje, "ja": []}
    novos = [u for u in pulados if f"{u['id']}|{u.get('erro')}" not in st["ja"]]
    if not novos:
        return
    st["ja"] += [f"{u['id']}|{u.get('erro')}" for u in novos]
    B.gravar(_arq("ac_pulados.json"), st)
    try:
        await avisar(bot, "🛑 <b>Não vou ligar nem ajustar sozinho (aparelho com erro)</b>\n"
                     + "\n".join(f"• {B.esc(u['nome'])}: {AI.erro_txt(u['erro'])}" for u in novos)
                     + "\nQuando o erro sumir, eles voltam às regras automáticas.")
    except Exception:
        B.log.warning("AC: aviso de aparelhos com erro falhou", exc_info=True)


async def sem_erro(bot, lst):
    """Tira da lista os aparelhos com erro (e avisa). Usar antes de ligar/ajustar automaticamente."""
    ruins = [u for u in lst if _com_erro(u)]
    if ruins:
        await avisar_pulados(bot, ruins)
    return [u for u in lst if not _com_erro(u)]


async def pedir(bot, ligar, lst, origem, chat, msg_id, texto, editar, temp=None, acompanhar=True, vent=None):
    import ac_local
    if (ligar or temp is not None or vent) and _origem_auto(origem):  # última barreira
        lst = await sem_erro(bot, lst)
        if not lst:
            return
    if temp is None and not vent:
        try:
            rel_marcar_origem(lst, origem)
        except Exception:
            B.log.warning("AC: não marquei a origem do pedido no relatório", exc_info=True)
    try:
        p = await asyncio.to_thread(ac_local.novo_pedido, ligar, lst, origem, temp, vent)
    except Exception as e:
        import re as _re
        curto = _re.sub(r"https?://\S+", "", str(e)).replace("For more information check:", "").strip()[:160]
        B.log.warning("AC: pedido %s não foi gravado: %s", origem, e)
        t = (f"⚠️ Não consegui mandar o pedido agora ({curto}).\n"
             "Costuma ser instabilidade passageira do GitHub: tente de novo em 1–2 minutos.")
        if editar:
            try:
                await bot.edit_message_text(t, chat, msg_id, reply_markup=kb_apos())
            except Exception:
                pass
            return
        # pedido automático (horário, rodízio, varredura…): avisa no máximo 1 vez a cada 30 min, no tópico certo
        global _ULT_ERRO_PEDIDO
        if time.time() - _ULT_ERRO_PEDIDO > 1800:
            _ULT_ERRO_PEDIDO = time.time()
            try:
                await avisar(bot, t + "\n(Era uma ação automática do robô: confira no painel se o aparelho ficou como devia.)")
            except Exception:
                pass
        return
    if editar:
        await bot.edit_message_text(B.limpar_texto(texto), chat, msg_id, parse_mode=ParseMode.HTML,
                                    reply_markup=kb_apos())
    if not acompanhar:
        return
    pend = B.ler(_arq("ac_pendentes.json"), {})
    pend[p["id"]] = {"chat": chat, "msg": msg_id, "texto": texto, "ts": time.time(), "ligar": ligar,
                     "nomes": [x["nome"] for x in lst]}
    B.gravar(_arq("ac_pendentes.json"), pend)


# ------------------------------------------------------------------ horários
def horarios() -> list[dict]:
    hs = B.ler(_arq("ac_horarios.json"), [])
    # 12/12 (pedido do Pedro): o "desligar todos" das 21:35 vale seg–qui; sex, sáb e dom passa para 22:05
    mudou = False
    for h in list(hs):
        if h.get("hora") == "21:35" and not h.get("ligar") and not h.get("dias"):
            h["dias"] = [0, 1, 2, 3]
            if not any(x.get("hora") == "22:05" and not x.get("ligar") and x.get("filtro", "") == h.get("filtro", "")
                       for x in hs):
                hs.append({**h, "hora": "22:05", "dias": [4, 5, 6]})
            mudou = True
    # 13/12 (pedido do Pedro): varredura às 23:30 todo dia, desliga o que ficou esquecido, sem aviso antes
    mig = B.ler(_arq("ac_migracoes.json"), {})
    if not mig.get("varredura_2330"):
        if not any(x.get("hora") == "23:30" and not x.get("ligar") and not x.get("filtro") for x in hs):
            hs.append({"hora": "23:30", "ligar": False, "filtro": "", "dias": [], "silencioso": True})
        mig["varredura_2330"] = True
        B.gravar(_arq("ac_migracoes.json"), mig)
        mudou = True
    if mudou:
        hs.sort(key=lambda x: (x["hora"], x.get("filtro", "")))
        B.gravar(_arq("ac_horarios.json"), hs)
    return hs


DIAS = ["seg", "ter", "qua", "qui", "sex", "sab", "dom"]


def dias_txt(dias) -> str:
    if not dias or len(dias) == 7:
        return "todo dia"
    if sorted(dias) == [0, 1, 2, 3, 4]:
        return "seg a sex"
    if sorted(dias) == [5, 6]:
        return "sáb e dom"
    return ", ".join(DIAS[d] for d in sorted(dias))


def tela_horarios() -> dict:
    hs = horarios()
    L = ["<b>Ar-condicionado: horários automáticos</b>", ""]
    kb = []
    if not hs:
        L.append("Nenhum horário cadastrado.")
    for i, h in enumerate(hs):
        quem = h.get("filtro") or "todos"
        L.append(f"• {h['hora']} {'🟢 ligar' if h.get('ligar') else '⚪ desligar'} {B.esc(quem)}"
                 f" ({dias_txt(h.get('dias'))})")
        kb.append([Bt(f"🗑️ {h['hora']} {'ligar' if h.get('ligar') else 'desligar'} {quem[:18]}",
                      callback_data=f"ach|d|{i}")])
    L += ["", "Para cadastrar (uma linha por horário, pode mandar várias de uma vez):",
          "/ac_horario 23:30 desligar todos", "/ac_horario 11:00 ligar JERI seg-sex",
          "/ac_horario 12:00 ligar EVENTOS sab dom",
          "Setores: JERI, CANOA, EVENTOS, RECEPÇÃO, BAR, APOIO (escritórios) ou o nome do aparelho."]
    kb.append([Bt("☰ Menu do ar", callback_data="ac|menu")])
    return {"text": "\n".join(L), "parse_mode": ParseMode.HTML, "reply_markup": Kb(kb)}


def ler_linha(linha: str) -> dict:
    """'11:00 ligar JERI seg-sex' -> {"hora","ligar","filtro","dias"}. Levanta ValueError se não entender."""
    import re
    toks = linha.replace(",", " ").split()
    if not toks:
        raise ValueError("linha vazia")
    m = re.fullmatch(r"(\d{1,2})[:h](\d{2})", toks[0].lower())
    if not m or int(m[1]) > 23 or int(m[2]) > 59:
        raise ValueError(f"horário inválido em “{linha}”")
    ligar, dias, filtro = False, set(), []
    for t in toks[1:]:
        n = B.normalizar(t).lower()
        if n in ("ligar", "liga"):
            ligar = True
        elif n in ("desligar", "desliga", "todos", "todo", "dia", "tudo"):
            continue
        elif re.fullmatch(r"(seg|ter|qua|qui|sex|sab|dom)-(seg|ter|qua|qui|sex|sab|dom)", n):
            i, j = (DIAS.index(x) for x in n.split("-"))
            dias |= set(range(i, j + 1)) if i <= j else set(range(i, 7)) | set(range(0, j + 1))
        elif n[:3] in DIAS and (len(n) == 3 or n.startswith(("segunda", "terca", "quarta", "quinta", "sexta",
                                                             "sabado", "domingo"))):
            dias.add(DIAS.index(n[:3]))
        else:
            filtro.append(t)
    return {"hora": f"{int(m[1]):02d}:{m[2]}", "ligar": ligar, "filtro": " ".join(filtro),
            "dias": sorted(dias) if dias and len(dias) < 7 else []}


async def cmd_ac_horario(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    texto = (msg.text or "").split(None, 1)
    corpo = texto[1] if len(texto) > 1 else ""
    if not corpo.strip():
        await msg.reply_text(**tela_horarios())
        return
    if not pode_mandar(update.effective_user.id):
        await msg.reply_text("Só o gestor pode cadastrar horários do ar.")
        return
    novos, erros = [], []
    for linha in corpo.splitlines():
        linha = linha.strip().removeprefix("/ac_horario").strip().lstrip("•-* ")
        if not linha:
            continue
        try:
            novos.append(ler_linha(linha))
        except ValueError as e:
            erros.append(str(e))
    hs = horarios() + novos
    hs.sort(key=lambda x: (x["hora"], x.get("filtro", "")))
    if novos:
        B.gravar(_arq("ac_horarios.json"), hs)
    L = []
    if novos:
        L.append(f"✅ {len(novos)} horário(s) cadastrado(s):")
        L += [f"• {h['hora']} {'ligar' if h['ligar'] else 'desligar'} {h['filtro'] or 'todos'} ({dias_txt(h['dias'])})"
              for h in novos]
    if erros:
        L.append("Não entendi: " + "; ".join(erros))
    L.append("Lista completa: /ac_horarios")
    await msg.reply_text("\n".join(L))


async def botao_horario(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    partes = q.data.split("|")
    if partes[1] == "bl":
        await botao_liberar(q, partes[2], partes[3])
        return
    if partes[1] in ("ba", "bk", "bm", "bt", "bv"):
        await botao_aviso_bloq(update, context, partes[1], partes[2], partes[3] if len(partes) > 3 else None)
        return
    if partes[1] == "tst":
        await q.answer("Isso é só um TESTE: nada foi adiado nem desligado. No aviso de verdade, este botão "
                       "funciona.", show_alert=True)
        return
    if partes[1] in ("ad", "ok", "mm", "mt", "mv"):
        await botao_aviso(update, context, partes[1], partes[2], partes[3] if len(partes) > 3 else None)
        return
    if not pode_mandar(q.from_user.id):
        await q.answer("Só o gestor pode mudar os horários.", show_alert=True)
        return
    i = int(q.data.split("|")[2])
    hs = horarios()
    if 0 <= i < len(hs):
        hs.pop(i)
        B.gravar(_arq("ac_horarios.json"), hs)
    await q.answer("Apagado")
    t = tela_horarios()
    await q.edit_message_text(t["text"], parse_mode=ParseMode.HTML, reply_markup=t["reply_markup"])


def _bate(nome: str, filtro: str) -> bool:
    if not filtro:
        return True
    n = B.normalizar(nome).upper()
    a = B.normalizar(AI.area(nome)).upper()  # "APOIO", "ESCRITORIOS", "SALAO" também valem
    return any(B.normalizar(p).upper() in n or B.normalizar(p).upper() in a for p in filtro.replace(",", " ").split())


# ------------------------------------------------------------------ vigia (a cada 30 s)
async def vigiar(context: ContextTypes.DEFAULT_TYPE):
    bot = context.bot
    est = B.ler(_arq("ac_estado.json"), {})
    try:
        ac = await asyncio.to_thread(retrato)
    except Exception as e:
        txt = str(e)
        try:
            await part_sem_leitura(bot, est, txt)
            B.gravar(_arq("ac_estado.json"), est)
        except Exception:
            B.log.exception("AC: aviso da partida falhou")
        # notebook parado já é avisado pela Tagme; aqui só o caso da central em si
        if "central" in txt:
            # falha passageira (internet da loja, central derruba a sessão) não vira alerta: só depois de 10 min
            est["falhas_seg"] = est.get("falhas_seg", 0) + 1
            agora_ts = _agora().timestamp()
            est.setdefault("falha_desde", agora_ts)
            minutos = int((agora_ts - est["falha_desde"]) // 60)
            if est["falhas_seg"] >= 3 and minutos >= 10 and not est.get("falha"):
                import re
                curto = re.sub(r"https?://\S+", "", txt).split("\n")[0][:200]
                est["falha"] = curto
                await avisar(bot, f"<b>Não consegui ler a central do ar</b> ⚠️\n"
                                  f"Há {minutos} minutos sem leitura: {B.esc(curto)}")
            B.gravar(_arq("ac_estado.json"), est)
        return
    est["falhas_seg"] = 0
    est.pop("falha_desde", None)
    B.gravar(_arq("ac_ultimo.json"), {"gerado": ac.get("gerado"), "unidades": ac["unidades"]})
    if est.get("falha"):
        est["falha"] = None
        await avisar(bot, "A leitura da central do ar voltou a funcionar ✅")

    # 1) respostas dos pedidos
    pend = B.ler(_arq("ac_pendentes.json"), {})
    feitos = ac.get("feitos") or {}
    mudou = False
    for pid, p in list(pend.items()):
        f = feitos.get(pid)
        if not f and time.time() - p["ts"] < 30 * 60:
            continue
        if f:
            ok = f.get("ok") and f.get("msg", "").startswith("confirmado")
            res = f"Resultado: {f.get('msg', '')} " + ("✅" if ok else "⚠️")
        else:
            res = "O notebook da loja não respondeu em 30 minutos. O pedido não foi feito ⚠️"
        txt = f"{p['texto'].replace('⏳ ', '')}\n\n{B.esc(res)}"
        try:
            if p.get("msg"):
                await bot.edit_message_text(B.limpar_texto(txt), p["chat"], p["msg"], parse_mode=ParseMode.HTML,
                                            reply_markup=kb_apos())
            else:
                await bot.send_message(p["chat"], B.limpar_texto(txt), parse_mode=ParseMode.HTML,
                                       reply_markup=kb_apos(),
                                       **({"message_thread_id": p["top"]} if p.get("top") else {}))
        except Exception:
            B.log.exception("AC: não consegui responder o pedido")
        pend.pop(pid)
        mudou = True
    if mudou:
        B.gravar(_arq("ac_pendentes.json"), pend)

    # 2) erros novos / resolvidos
    antes = est.get("erros")
    agora = {str(u["id"]): str(u.get("erro", "0")) for u in ac["unidades"]}
    nomes = {str(u["id"]): u["nome"] for u in ac["unidades"]}
    if antes is not None:
        novos = [k for k, v in agora.items() if v not in ("0", "") and antes.get(k) != v]
        sanados = [k for k, v in antes.items() if v not in ("0", "") and agora.get(k, "0") in ("0", "")]
        if novos:
            L = ["<b>Ar-condicionado com erro</b> 🚨", ""]
            L += [f"• <b>{B.esc(nomes.get(k, k))}</b>: {AI.erro_txt(agora[k])}" for k in novos]
            await avisar(bot, "\n".join(L))
        if sanados:
            L = ["<b>Ar-condicionado voltou ao normal</b> ✅", ""]
            L += [f"• {B.esc(nomes.get(k, k))}" for k in sanados]
            await avisar(bot, "\n".join(L))
    else:
        com = [k for k, v in agora.items() if v not in ("0", "")]
        if com:  # primeira vez: mostra o que já está com erro
            L = ["<b>Ar-condicionado: aparelhos com erro agora</b> 🚨", ""]
            L += [f"• <b>{B.esc(nomes.get(k, k))}</b>: {AI.erro_txt(agora[k])}" for k in com]
            await avisar(bot, "\n".join(L))
    est["erros"] = agora

    # 3) horários automáticos (desligar: aviso N min antes, com botão de adiar)
    solto = livre_ativo()  # modo LIVRE: nenhuma automação mexe nos aparelhos (menos a varredura das 23:30)
    try:
        await part_tick(bot, ac, est)
    except Exception:
        B.log.exception("AC: partida das 11h falhou")
    if not solto:
        try:
            await vent_tick(bot, ac)
        except Exception:
            B.log.exception("AC: volta do ventilador falhou")
    await horarios_tick(bot, ac, est, so_varredura=solto)
    if not solto:
        await conferencias_tick(bot, ac, est)
        await temperatura_tick(bot, ac, est)
    await teste_tick(bot, ac, est)
    try:
        if not solto:
            await auto_tick(bot, ac, est)
    except Exception:
        B.log.exception("AC: controle automático falhou")
    if not solto:
        try:
            await pre_tick(bot, ac, est)
        except Exception:
            B.log.exception("AC: abertura de casa falhou")
        await bloqueio_tick(bot, ac, est)
        await alertas_tick(bot, ac, est)
    await painel_tick(bot, ac, est)
    try:
        await menus_tick(bot, ac)
    except Exception:
        B.log.exception("AC: menu fixado falhou")
    try:
        await rel_tick(bot, ac, est)
    except Exception:
        B.log.exception("AC: relatório falhou")
    B.gravar(_arq("ac_estado.json"), est)


def _cfg_ac():
    return B.CFG.get("ac_smart") or {}


AVISO_MIN = lambda: int(_cfg_ac().get("aviso_desligar_min", 5))
ADIAR_MIN = lambda: int(_cfg_ac().get("adiar_min", 30))


def kb_aviso(k):
    return Kb([[Bt(f"⏸️ Adiar {ADIAR_MIN()} min", callback_data=f"ach|ad|{k}"),
                Bt("Pode desligar agora", callback_data=f"ach|ok|{k}")],
               [Bt("✋ Manter alguns ligados", callback_data=f"ach|mm|{k}")]])


def texto_aviso(it, lst) -> str:
    prazo = datetime.fromisoformat(it["prazo"])
    manter = set(it.get("manter") or [])
    sai = [u for u in lst if str(u["id"]) not in manter]
    fica = [u for u in lst if str(u["id"]) in manter]
    L = [f"<b>Ar-condicionado vai desligar às {prazo:%H:%M}</b> ⏰"]
    L.append(f"Vão desligar ({len(sai)}): " + (", ".join(B.esc(u["nome"]) for u in sai) or "nenhum"))
    if fica:
        L.append(f"Ficam ligados ({len(fica)}): " + ", ".join(B.esc(u["nome"]) for u in fica))
    L += ["", f"Ainda precisa? <b>Adiar {ADIAR_MIN()} min</b> adia todos; "
              "<b>Manter alguns ligados</b> escolhe quais não desligar."]
    return "\n".join(L)


def kb_manter(k, it, lst):
    manter = set(it.get("manter") or [])
    linhas, lin = [], []
    for u in lst:
        fica = str(u["id"]) in manter
        lin.append(Bt(f"{'✅ fica' if fica else '⚪ desliga'} · {u['nome'][:18]}",
                      callback_data=f"ach|mt|{k}|{u['id']}"))
        if len(lin) == 2:
            linhas.append(lin)
            lin = []
    if lin:
        linhas.append(lin)
    linhas.append([Bt("⬅️ Pronto", callback_data=f"ach|mv|{k}")])
    return Kb(linhas)


def _lst_item(ac, it):
    return [u for u in ac["unidades"] if _bate(u["nome"], it["filtro"]) and bool(u.get("ligado")) != it["ligar"]]


# 14/12: noites em que a loja funciona depois das 23:30 – a varredura não roda (24→25/12 e 31/12→01/01)
VARREDURA_EXCECOES = ("12-24", "12-31")


async def horarios_tick(bot, ac, est, so_varredura=False):
    """so_varredura=True (modo LIVRE): só a varredura das 23:30, que é a segurança de que tudo desliga."""
    import hashlib
    hj = _agora()
    hoje = hj.date().isoformat()
    ag = {k: v for k, v in (est.get("agenda") or {}).items() if v.get("dia") == hoje}
    for h in horarios():
        if h.get("dias") and hj.weekday() not in h["dias"]:
            continue
        if so_varredura and not h.get("silencioso"):
            continue
        if h.get("silencioso") and hj.strftime("%m-%d") in VARREDURA_EXCECOES:
            continue  # Natal / Réveillon: a loja fica aberta depois das 23:30
        ligar = bool(h.get("ligar"))
        chave = f"{hoje}|{h['hora']}|{h.get('filtro', '')}|{int(ligar)}"
        k = hashlib.md5(chave.encode()).hexdigest()[:10]
        hh, mm = map(int, h["hora"].split(":"))
        it = ag.setdefault(k, {"dia": hoje, "hora": h["hora"], "filtro": h.get("filtro", ""), "ligar": ligar,
                               "prazo": hj.replace(hour=hh, minute=mm, second=0, microsecond=0).isoformat()})
        if it.get("feito"):
            continue
        prazo = datetime.fromisoformat(it["prazo"])
        if hj >= prazo + timedelta(minutes=40):  # robô ficou parado e passou muito do horário: não faz atrasado
            it["feito"] = True
            continue
        quem = it["filtro"] or "todos"
        lst = [u for u in ac["unidades"] if _bate(u["nome"], it["filtro"]) and bool(u.get("ligado")) != ligar]
        # aviso antes de desligar (a varredura "silenciosa" das 23:30 não avisa antes)
        if not ligar and not h.get("silencioso") and not it.get("avisado") \
                and hj >= prazo - timedelta(minutes=AVISO_MIN()):
            it["avisado"] = True
            if not lst:
                it["feito"] = True
                continue
            m = await avisar(bot, texto_aviso(it, lst), reply_markup=kb_aviso(k))
            it["msg"] = m.message_id if m else None
            continue
        if hj < prazo:
            continue
        it["feito"] = True
        if it.get("msg"):  # tira os botões do aviso
            try:
                chat, _ = destino()
                await bot.edit_message_reply_markup(chat, it["msg"], reply_markup=None)
            except Exception:
                pass
        mantidos = [u for u in lst if str(u["id"]) in set(it.get("manter") or [])]
        lst = [u for u in lst if str(u["id"]) not in set(it.get("manter") or [])]
        if ligar:
            antes_ = len(lst)
            lst = await sem_erro(bot, lst)
            if antes_ and not lst:
                await avisar(bot, f"{h['hora']}: não liguei nada ({B.esc(quem)}): os desligados estão com erro.")
                continue
        if not lst:
            if ligar:
                await avisar(bot, f"{h['hora']}: nada a ligar ({B.esc(quem)} já ligados).")
            elif mantidos:
                await avisar(bot, f"{prazo:%H:%M}: nada desligado, os ligados foram mantidos: "
                                  + ", ".join(B.esc(u["nome"]) for u in mantidos))
            continue
        if h.get("silencioso"):
            texto = (f"🌙 <b>Varredura das {prazo:%H:%M}</b>: desligando {len(lst)} esquecido(s): "
                     + ", ".join(B.esc(u["nome"]) for u in lst[:15]))
            m = await avisar(bot, texto)
            chat, top = destino()
            await pedir(bot, ligar, lst, f"horario:{h['hora']}", chat, m.message_id if m else None, texto,
                        editar=False)
            continue
        texto = (f"⏰ <b>{'Ligamento' if ligar else 'Desligamento'} automático das {prazo:%H:%M}</b>: "
                 f"{'ligando' if ligar else 'desligando'} {len(lst)} aparelho(s) ({B.esc(quem)}).\n"
                 + ", ".join(B.esc(u["nome"]) for u in lst[:15])
                 + (f"\nMantidos ligados: " + ", ".join(B.esc(u["nome"]) for u in mantidos) if mantidos else ""))
        m = await avisar(bot, texto, reply_markup=kb_apos())
        chat, top = destino()
        await pedir(bot, ligar, lst, f"horario:{h['hora']}", chat, m.message_id if m else None, texto,
                    editar=False)
    est["agenda"] = ag


async def botao_aviso(update, context, acao, k, extra=None):
    """Botões do aviso "vai desligar": adiar (qualquer pessoa do grupo) ou desligar já (gestor)."""
    q = update.callback_query
    est = B.ler(_arq("ac_estado.json"), {})
    it = (est.get("agenda") or {}).get(k)
    if not it or it.get("feito"):
        await q.answer("Esse desligamento já aconteceu.", show_alert=True)
        try:
            await q.edit_message_reply_markup(reply_markup=None)
        except Exception:
            pass
        return
    quem = q.from_user.first_name or "alguém"
    if acao in ("mm", "mt", "mv"):
        try:
            ac = await asyncio.to_thread(retrato)
        except Exception as e:
            await q.answer(f"Sem dados do ar: {str(e)[:150]}", show_alert=True)
            return
        lst = _lst_item(ac, it)
        if acao == "mt":
            m = set(it.get("manter") or [])
            m ^= {str(extra)}
            it["manter"] = sorted(m)
            B.gravar(_arq("ac_estado.json"), est)
        await q.answer()
        kb = kb_aviso(k) if acao == "mv" else kb_manter(k, it, lst)
        try:
            await q.edit_message_text(B.limpar_texto(texto_aviso(it, lst)), parse_mode=ParseMode.HTML, reply_markup=kb)
        except Exception:
            pass
        return
    if acao == "ad":
        novo = max(datetime.fromisoformat(it["prazo"]), _agora()) + timedelta(minutes=ADIAR_MIN())
        it["prazo"] = novo.isoformat()
        it["avisado"] = False  # avisa de novo 5 min antes do novo horário
        it["msg"] = None
        B.gravar(_arq("ac_estado.json"), est)
        await q.answer(f"Adiado para {novo:%H:%M}")
        await q.edit_message_text(
            B.limpar_texto(f"<b>Desligamento do ar adiado para {novo:%H:%M}</b> ⏸️\n"
                           f"Adiado por {B.esc(quem)}. Aviso de novo {AVISO_MIN()} min antes."),
            parse_mode=ParseMode.HTML, reply_markup=kb_apos())
    else:
        if not pode_operar(q.from_user.id, q.message.chat.id):
            await q.answer("Só pessoas do grupo podem antecipar o desligamento.",
                           show_alert=True)
            return
        it["prazo"] = _agora().isoformat()
        B.gravar(_arq("ac_estado.json"), est)
        await q.answer("Desligando…")
        await q.edit_message_reply_markup(reply_markup=None)
        await vigiar(context)


async def cmd_ac_teste_aviso(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Manda no tópico do ar um exemplo do aviso de desligamento (os botões não fazem nada)."""
    msg = update.effective_message
    if not pode_mandar(update.effective_user.id):
        await msg.reply_text("Só o gestor pode mandar o teste.")
        return
    try:
        ac = await asyncio.to_thread(retrato)
        lst = [u for u in ac["unidades"] if u.get("ligado")]
    except Exception:
        lst = []
    hora = (_agora() + timedelta(minutes=AVISO_MIN())).strftime("%H:%M")
    nomes = ", ".join(B.esc(u["nome"]) for u in lst[:15]) or "JERI 02, CANOA 02"
    txt = (f"<b>TESTE – Ar-condicionado vai desligar às {hora}</b> ⏰\n"
           f"{len(lst) or 2} aparelho(s) ligado(s) (todos): {nomes}"
           f"\n\nAinda precisa? Toque em <b>Adiar {ADIAR_MIN()} min</b>.\n(Isto é só um teste: nada será desligado.)")
    kb = Kb([[Bt(f"⏸️ Adiar {ADIAR_MIN()} min", callback_data="ach|tst"),
              Bt("Pode desligar agora", callback_data="ach|tst")]])
    m = await avisar(context.bot, txt, reply_markup=kb)
    chat, _ = destino()
    if str(chat) != str(update.effective_chat.id) or m is None:
        await msg.reply_text("✅ Teste enviado no tópico do ar." if m else
                             "Não sei para onde mandar: use /configurar_ac dentro do tópico do ar.")


# ------------------------------------------------------------------ temperatura: alerta e ajuste
def regras() -> dict:
    r = {"limite": 25.0, "ajuste_min": 18.0, "ajuste_para": 23.0,  # 12/12: sugestão passou de 24° para 23°
         # salas que podem ficar em 18° (pedido do Pedro, 08/12): não entram na pergunta do ajuste
         "ajuste_excecoes": ["DIRETORIA DE COMPRAS", "DELIVERY", "GERÊNCIA", "CAIXA", "PORCIONAMENTO"]}
    r.update(B.ler(_arq("ac_regras.json"), {}))
    if float(r.get("ajuste_para") or 0) == 24.0:  # valor antigo guardado: agora é 23°
        r["ajuste_para"] = 23.0
    return r


def _nome_bate_frase(nome: str, frases) -> bool:
    """Compara pela FRASE inteira (ex.: "DIRETORIA DE COMPRAS" não pega a "DIRETORIA")."""
    n = " ".join(B.normalizar(nome).upper().split())
    for f in frases or []:
        f = " ".join(B.normalizar(f).upper().split())
        if f and (n == f or n.startswith(f + " ") or n.startswith(f + "-") or (" " in f and f in n)):
            return True
    return False


def _ligados(ac):
    return [u for u in ac["unidades"] if u.get("ligado")]


async def temperatura_tick(bot, ac, est):
    r = regras()
    hoje = _agora().date().isoformat()
    # 1) ambiente acima do limite (só aparelhos ligados: desligado esquenta mesmo)
    quente = est.get("quente") or {}
    novos, voltou = [], []
    testando = em_teste(est)
    for u in [u for u in ac["unidades"] if str(u["id"]) not in testando]:
        k, t = str(u["id"]), u.get("temp")
        if u.get("ligado") and t is not None and t > r["limite"]:
            if k not in quente:
                quente[k] = t
                novos.append(u)
        elif k in quente and (not u.get("ligado") or (t is not None and t <= r["limite"] - 1)):
            quente.pop(k)
            if u.get("ligado"):
                voltou.append(u)
    est["quente"] = quente
    if novos:
        L = [f"<b>Temperatura acima de {AI._num(r['limite'])}</b> 🌡️", ""]
        L += [f"• <b>{B.esc(u['nome'])}</b>: ambiente {AI._num(u.get('temp'))} (ajuste {AI._num(u.get('alvo'))}"
              + (f", erro {AI.erro_txt(u['erro'])}" if str(u.get('erro', '0')) not in ('0', '') else "") + ")"
              for u in novos]
        await avisar(bot, "\n".join(L))
    if voltou:
        await avisar(bot, f"Temperatura voltou a {AI._num(r['limite'])} ou menos ✅\n"
                          + ", ".join(B.esc(u["nome"]) for u in voltou))
    # 2) ajuste muito baixo (ex.: 18°): pergunta se quer subir para 23°
    perg = est.get("perg_ajuste") or {}
    if perg.get("dia") != hoje:
        perg = {"dia": hoje, "ids": [], "grupos": {}}
    baixos = [u for u in _ligados(ac) if u.get("alvo") is not None and u["alvo"] <= r["ajuste_min"]
              and str(u["id"]) not in perg["ids"] and not _nome_bate_frase(u["nome"], r.get("ajuste_excecoes"))
              and str(u["id"]) not in testando and not auto_gere(u, est)]
    if baixos:
        g = uuid4_curto()
        perg["grupos"][g] = [str(u["id"]) for u in baixos]
        perg["ids"] += [str(u["id"]) for u in baixos]
        para = AI._num(r["ajuste_para"])
        L = [f"<b>Ar com ajuste em {AI._num(r['ajuste_min'])} ou menos</b> ❄️",
             f"Quer que eu ajuste para <b>{para}</b>?", ""]
        L += [f"• {B.esc(u['nome'])}: ajuste {AI._num(u.get('alvo'))}, ambiente {AI._num(u.get('temp'))}" for u in baixos]
        linhas = [[Bt(f"✅ Ajustar {'todos ' if len(baixos) > 1 else ''}para {para}", callback_data=f"ac|tp|{g}")]]
        if len(baixos) > 1:
            lin = []
            for u in baixos:
                lin.append(Bt(f"{para} só {u['nome'][:16]}", callback_data=f"ac|tp|{g}.{u['id']}"))
                if len(lin) == 2:
                    linhas.append(lin)
                    lin = []
            if lin:
                linhas.append(lin)
        linhas.append([Bt("Não, deixar assim", callback_data=f"ac|tn|{g}")])
        await avisar(bot, "\n".join(L), reply_markup=Kb(linhas))
    est["perg_ajuste"] = perg


def uuid4_curto():
    import uuid
    return uuid.uuid4().hex[:8]


async def botao_ajuste(q, context, acao, ref, ac):
    est = B.ler(_arq("ac_estado.json"), {})
    perg = est.get("perg_ajuste") or {}
    g, _, so = ref.partition(".")
    ids = (perg.get("grupos") or {}).get(g)
    if ids is None:
        await q.answer("Essa pergunta é de outro dia. Use /ac para ajustar.", show_alert=True)
        return
    if acao == "tn":
        await q.answer("Ok, deixei como está.")
        await q.edit_message_reply_markup(reply_markup=None)
        return
    alvo_ids = [so] if so else ids
    para = regras()["ajuste_para"]
    lst = [u for u in ac["unidades"] if str(u["id"]) in alvo_ids]
    if not lst:
        await q.answer("Aparelho não encontrado.", show_alert=True)
        return
    await q.answer("Enviando…")
    txt = (f"⏳ Ajustando para <b>{AI._num(para)}</b> (pedido por {B.esc(getattr(q.from_user, 'first_name', None) or 'alguém')}): "
           + ", ".join(B.esc(u["nome"]) for u in lst)
           + ". O resultado aparece aqui em alguns minutos.")
    if so and len(ids) > 1:  # ajustou só um: mantém a pergunta para os outros e responde à parte
        m = await q.message.reply_text(B.limpar_texto(txt), parse_mode=ParseMode.HTML, reply_markup=kb_apos())
        await pedir(context.bot, True, lst, f"ajuste:{q.from_user.id}", m.chat.id, m.message_id, txt,
                    editar=False, temp=para)
    else:
        await pedir(context.bot, True, lst, f"ajuste:{q.from_user.id}", q.message.chat.id,
                    q.message.message_id, txt, editar=True, temp=para)


async def cmd_ac_regras(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/ac_limite 25  ·  /ac_ajuste 18 23"""
    msg = update.effective_message
    cmd = (msg.text or "").split()[0].split("@")[0].lower()
    r = regras()
    nums = []
    for a in context.args:
        try:
            nums.append(float(a.replace(",", ".").rstrip("°")))
        except ValueError:
            pass
    if nums and not pode_mandar(update.effective_user.id):
        await msg.reply_text("Só o gestor pode mudar isso.")
        return
    if cmd == "/ac_limite" and nums:
        r["limite"] = nums[0]
    elif cmd == "/ac_ajuste" and len(nums) >= 2:
        r["ajuste_min"], r["ajuste_para"] = nums[0], nums[1]
    elif nums:
        await msg.reply_text("Use: /ac_limite 25   ou   /ac_ajuste 18 23")
        return
    if nums:
        B.gravar(_arq("ac_regras.json"), r)
    await msg.reply_text(
        f"{'✅ Salvo. ' if nums else ''}Regras do ar:\n"
        f"• Alerta quando um aparelho LIGADO passar de {AI._num(r['limite'])} no ambiente (/ac_limite 25)\n"
        f"• Pergunta se pode ajustar para {AI._num(r['ajuste_para'])} quando o ajuste estiver em "
        f"{AI._num(r['ajuste_min'])} ou menos (/ac_ajuste 18 23)")


# ------------------------------------------------------------------ teste dos equipamentos
TESTE_MIN = 30  # 14/12: 15 min era pouco para as máquinas gelarem
TESTE_TEMP = 18.0
TESTE_QUEDA_OK = 1.0   # caiu pelo menos isso no teste = está gelando


def em_teste(est) -> set:
    """Aparelhos no teste (e até 10 min depois, enquanto voltam ao normal): sem alertas nem bloqueio."""
    t = est.get("teste") or {}
    ids = set(t.get("ids") or [])
    pos = est.get("teste_pos") or {}
    if pos and time.time() < pos.get("ate", 0):
        ids |= set(pos.get("ids") or [])
    return ids


def tela_teste(ac, mask: int):
    """Escolha das áreas do teste: toque para marcar/desmarcar várias (☑️), depois "Testar"."""
    linhas, lin = [], []
    for i, a in enumerate(AI.ORDEM):
        n = sum(1 for x in ac["unidades"] if AI.area(x["nome"]) == a)
        if not n:
            continue
        marcado = mask & (1 << i)
        lin.append(Bt(f"{'☑️' if marcado else '⬜'} {a.replace('Salão ', '')} ({n})",
                      callback_data=f"ac|tk|{mask}|{i}"))
        if len(lin) == 2:
            linhas.append(lin)
            lin = []
    if lin:
        linhas.append(lin)
    sel = _alvos_teste(ac, f"m{mask}") if mask else []
    if sel:
        linhas.append([Bt(f"🧪 Testar os marcados ({len(sel)})", callback_data=f"ac|tc|m{mask}")])
    linhas.append([Bt(f"🧪 Testar TODOS ({len(ac['unidades'])})", callback_data="ac|tc|all")])
    linhas.append([Bt("☰ Menu do ar", callback_data="ac|menu")])
    txt = (f"<b>Testar equipamentos</b>\nLiga os aparelhos em <b>{TESTE_TEMP:g}°</b> por <b>{TESTE_MIN} min</b>, "
           "mede se a temperatura caiu e depois <b>volta cada um como estava</b> (ligado/desligado e temperatura)."
           "\n\n<b>Quais áreas testar?</b> Toque para marcar uma ou várias (☑️) e depois em <b>Testar os marcados</b>.")
    return txt, Kb(linhas)


def _areas_mask(mask: int) -> list[str]:
    return [a for i, a in enumerate(AI.ORDEM) if mask & (1 << i)]


# ------------------------------------------------------------------ 18/12: seleção com caixinhas (☑️)
SEL_MODOS = {
    "ld": ("🔌 Ligar / desligar", "Marque as áreas (ou toque em <b>Escolher aparelho por aparelho</b>) e depois "
                                 "escolha <b>Ligar</b> ou <b>Desligar</b>."),
    "tp": ("🌡️ Ajustar temperatura", "Marque as áreas ou os aparelhos <b>ligados</b> e depois escolha a temperatura."),
    "vt": ("💨 Ventilador", "Marque as áreas ou os aparelhos <b>ligados</b> e depois escolha a velocidade."),
    "lf": ("🔓 Ligar fora do horário programado", "Marque o que liberar. Liberando, o robô <b>não desliga</b> esses "
                                                 "aparelhos até o fim do período (nem mexe com o automático 23°)."),
}


def _alvos_temp(ac, alvo) -> list[dict]:
    """Aparelhos LIGADOS do alvo (all, área marcada m…, aparelhos marcados u…) ou o aparelho do id."""
    if alvo == "all":
        return [x for x in ac["unidades"] if x.get("ligado")]
    if alvo[:1] in ("m", "u"):
        return [x for x in _alvos_teste(ac, alvo) if x.get("ligado")]
    return [x for x in ac["unidades"] if str(x["id"]) == alvo]


def _ordem_unidades(ac) -> list[dict]:
    return sorted(ac["unidades"], key=lambda x: (AI.ORDEM.index(AI.area(x["nome"])) if AI.area(x["nome"]) in AI.ORDEM
                                                 else 99, x["nome"]))


def _unidades_umask(ac, umask: int) -> list[dict]:
    return [x for j, x in enumerate(_ordem_unidades(ac)) if umask & (1 << j)]


def _sel_filtro(modo, x) -> bool:
    return bool(x.get("ligado")) if modo in ("tp", "vt") else True


def tela_sel(ac, modo: str, nivel: str, amask: int, umask: int):
    """Tela de seleção: nível 'A' = áreas (☑️ várias), nível 'U' = aparelho por aparelho.
    Cada botão já leva o estado seguinte no callback (ac|sk|modo|nivel|amask|uhex)."""
    titulo, ajuda = SEL_MODOS[modo]
    todas = _ordem_unidades(ac)
    cb = lambda nv, am, um: f"ac|sk|{modo}|{nv}|{am}|{um:x}"
    linhas, lin = [], []
    if nivel == "A":
        for i, a in enumerate(AI.ORDEM):
            us = [x for x in todas if AI.area(x["nome"]) == a]
            if not us:
                continue
            on = sum(1 for x in us if x.get("ligado"))
            marc = amask & (1 << i)
            info = f"{on} lig." if modo in ("tp", "vt") else f"{on}/{len(us)}"
            if modo in ("tp", "vt") and not on:
                continue
            lin.append(Bt(f"{'☑️' if marc else '⬜'} {a.replace('Salão ', '')} ({info})",
                          callback_data=cb("A", amask ^ (1 << i), 0)))
            if len(lin) == 2:
                linhas.append(lin)
                lin = []
        if lin:
            linhas.append(lin)
        areas = _areas_mask(amask)
        sel = [x for x in todas if AI.area(x["nome"]) in areas and _sel_filtro(modo, x)]
        quem = f"m{amask}"
        # aparelho por aparelho: já entra com os das áreas marcadas pré-marcados
        um0 = sum(1 << j for j, x in enumerate(todas) if AI.area(x["nome"]) in areas and _sel_filtro(modo, x))
        tudo = sum(1 << i for i, a in enumerate(AI.ORDEM) if any(AI.area(x["nome"]) == a and _sel_filtro(modo, x)
                                                                  for x in todas))
        extra = [Bt("🔧 Escolher aparelho por aparelho", callback_data=cb("U", amask, um0))]
        linhas.append([Bt("☑️ Marcar todas" if amask != tudo else "⬜ Desmarcar todas",
                          callback_data=cb("A", tudo if amask != tudo else 0, 0))])
    else:
        areas = _areas_mask(amask)
        vis = [(j, x) for j, x in enumerate(todas) if _sel_filtro(modo, x) and (not areas or AI.area(x["nome"]) in areas)]
        if not vis:
            vis = [(j, x) for j, x in enumerate(todas) if _sel_filtro(modo, x)]
        for j, x in vis:
            marc = umask & (1 << j)
            rot = f"{'☑️' if marc else '⬜'} {_ico(x)} {x['nome'][:15]}"
            if modo == "tp":
                rot += f" {AI._num(x.get('alvo'))}"
            elif modo == "vt":
                rot += f" {vent_txt(x.get('vent'))}"
            lin.append(Bt(rot, callback_data=cb("U", amask, umask ^ (1 << j))))
            if len(lin) == 2:
                linhas.append(lin)
                lin = []
        if lin:
            linhas.append(lin)
        sel = _unidades_umask(ac, umask)
        quem = f"u{umask:x}"
        todos_vis = sum(1 << j for j, _ in vis)
        linhas.append([Bt("☑️ Marcar todos" if (umask & todos_vis) != todos_vis else "⬜ Desmarcar todos",
                          callback_data=cb("U", amask, umask | todos_vis if (umask & todos_vis) != todos_vis
                                           else umask & ~todos_vis))])
        extra = []
    # ações
    if sel:
        if modo == "ld":
            n_lig = sum(1 for x in sel if not x.get("ligado"))
            n_des = sum(1 for x in sel if x.get("ligado"))
            acoes = []
            if n_lig:
                acoes.append(Bt(f"🟢 Ligar ({n_lig})", callback_data=f"ac|c|1|{quem}|sel"))
            if n_des:
                acoes.append(Bt(f"⚪ Desligar ({n_des})", callback_data=f"ac|c|0|{quem}|sel"))
            if acoes:
                linhas.append(acoes)
        elif modo == "tp":
            linhas.append([Bt(f"🌡️ Escolher a temperatura ({len(sel)})", callback_data=f"ac|tu|{quem}")])
        elif modo == "vt":
            linhas.append([Bt(f"💨 Escolher a velocidade ({len(sel)})", callback_data=f"ac|vu|{quem}")])
        elif modo == "lf":
            linhas.append([Bt(f"🔓 Liberar os marcados ({len(sel)})", callback_data=f"ac|lfg|{quem}")])
    if extra:
        linhas.append(extra)
    if nivel == "U":
        so_uma = [i for i in range(len(AI.ORDEM)) if amask == (1 << i)]
        if so_uma and modo == "ld":  # veio do painel de um salão: volta para ele
            linhas.append([Bt(f"⬅️ Voltar ao {AI.ORDEM[so_uma[0]].replace('Salão ', '')}",
                              callback_data=f"ac|ar|{so_uma[0]}"),
                           Bt("☰ Menu do ar", callback_data="ac|menu")])
        else:
            linhas.append([Bt("⬅️ Voltar às áreas", callback_data=cb("A", amask, 0)),
                           Bt("☰ Menu do ar", callback_data="ac|menu")])
    else:
        linhas.append([Bt("⬅️ Voltar", callback_data="ac|menu")])
    if nivel == "U" and modo == "ld" and any(amask == (1 << i) for i in range(len(AI.ORDEM))):
        titulo = f"🔌 {_areas_mask(amask)[0]}"
        ajuda = "Toque nos aparelhos para marcar (☑️) e depois escolha <b>Ligar</b> ou <b>Desligar</b> os marcados."
    legenda_ = "\nLegenda: 🟢 ligado · ⚪ desligado · 🔴 com erro" if nivel == "U" else ""
    marcados = f"\n\nMarcados: <b>{len(sel)}</b> aparelho(s)." if sel else ""
    return f"<b>{titulo}</b>\n{ajuda}{legenda_}{marcados}", Kb(linhas)


def _alvos_teste(ac, quem):
    u = ac["unidades"]
    if quem == "all":
        return list(u)
    if quem.startswith("u"):  # 18/12: aparelhos marcados um a um (máscara em hexadecimal)
        return _unidades_umask(ac, int(quem[1:] or "0", 16))
    if quem.startswith("m"):
        areas = _areas_mask(int(quem[1:]))
        return [x for x in u if AI.area(x["nome"]) in areas]
    if quem.startswith("a"):
        return [x for x in u if AI.area(x["nome"]) == AI.ORDEM[int(quem[1:])]]
    return [x for x in u if str(x["id"]) == quem]


async def iniciar_teste(bot, ac, quem, q):
    lst = _alvos_teste(ac, quem)
    est = B.ler(_arq("ac_estado.json"), {})
    if est.get("teste") or not lst:
        await q.edit_message_text("Já tem um teste rodando ou não há aparelhos para testar.")
        return
    agora = _agora()
    nome = getattr(q.from_user, "first_name", None) or "alguém"
    est["teste"] = {
        "inicio": agora.isoformat(), "fim": (agora + timedelta(minutes=TESTE_MIN + 2)).isoformat(),
        "ids": [str(x["id"]) for x in lst], "quem": nome, "chat": q.message.chat.id, "msg": q.message.message_id,
        "antes": {str(x["id"]): {"ligado": bool(x.get("ligado")), "alvo": x.get("alvo"), "temp": x.get("temp"),
                                 "modo": x.get("modo")} for x in lst},
        "ok_ligar": False,
    }
    B.gravar(_arq("ac_estado.json"), est)
    liberar_no_bloqueio([x["id"] for x in lst])  # a pausa/bloqueio não desliga no meio do teste
    desl = [x for x in lst if not x.get("ligado")]
    if desl:
        await pedir(bot, True, desl, f"teste:{nome}", q.message.chat.id, None, "", editar=False, acompanhar=False)
    await pedir(bot, True, lst, f"teste:{nome}", q.message.chat.id, None, "", editar=False, temp=TESTE_TEMP,
                acompanhar=False)
    fim = agora + timedelta(minutes=TESTE_MIN + 2)
    txt = (f"🧪 <b>Teste dos equipamentos começou</b> (pedido por {B.esc(nome)})\n"
           f"{len(lst)} aparelho(s) ligando em {TESTE_TEMP:g}°. Resultado por volta das <b>{fim:%H:%M}</b>, "
           "e depois cada um volta como estava.")
    try:
        await q.edit_message_text(B.limpar_texto(txt), parse_mode=ParseMode.HTML, reply_markup=kb_apos())
    except Exception:
        pass


async def teste_tick(bot, ac, est):
    t = est.get("teste")
    if not t:
        return
    hj = _agora()
    ini = datetime.fromisoformat(t["inicio"])
    por_id = {str(u["id"]): u for u in ac["unidades"]}
    # a temperatura "de partida" é medida quando o aparelho aparece ligado (a central demora 1-2 min)
    for i in t["ids"]:
        u = por_id.get(i)
        if u and u.get("ligado") and "partida" not in t["antes"][i]:
            t["antes"][i]["partida"] = u.get("temp")
    if hj < datetime.fromisoformat(t["fim"]):
        return
    # resultado
    bons, ruins, erros, desligados = [], [], [], []
    for i in t["ids"]:
        u = por_id.get(i)
        a = t["antes"][i]
        if not u:
            continue
        if str(u.get("erro", "0")) not in ("0", ""):
            erros.append(f"🔴 <b>{B.esc(u['nome'])}</b>: erro {AI.erro_txt(u['erro'])}")
            continue
        if not u.get("ligado"):
            desligados.append(f"⚪ <b>{B.esc(u['nome'])}</b>: não ligou")
            continue
        t0 = a.get("partida", a.get("temp"))
        t1 = u.get("temp")
        if t0 is None or t1 is None:
            ruins.append(f"⚠️ <b>{B.esc(u['nome'])}</b>: sem leitura de temperatura")
            continue
        queda = t0 - t1
        modo = str(u.get("modo") or "").upper()
        extra = f" · modo {AI.MODOS.get(modo, modo.title())}" if modo and modo != "COOL" else ""
        linha = f"<b>{B.esc(u['nome'])}</b>: {AI._num(t0)} → {AI._num(t1)} ({'−' if queda >= 0 else '+'}{f"{abs(queda):.1f}".replace(".", ",")}°){extra}"
        (bons if queda >= TESTE_QUEDA_OK and not extra else ruins).append(
            ("✅ " if queda >= TESTE_QUEDA_OK and not extra else "⚠️ ") + linha
            + ("" if queda >= TESTE_QUEDA_OK and not extra else " – <b>não está gelando bem</b>"))
    L = [f"🧪 <b>Resultado do teste dos equipamentos</b> ({TESTE_MIN} min a {TESTE_TEMP:g}°, pedido por {B.esc(t['quem'])})",
         f"✅ {len(bons)} gelando · ⚠️ {len(ruins)} com problema · 🔴 {len(erros)} com erro"
         + (f" · ⚪ {len(desligados)} não ligaram" if desligados else ""), ""]
    L += ruins + erros + desligados + ([""] if (ruins or erros or desligados) and bons else []) + bons
    L += ["", f"Critério: a temperatura do ambiente tem que cair pelo menos {TESTE_QUEDA_OK:g}° em {TESTE_MIN} min. "
              "Ambiente com porta aberta ou muita gente pode cair menos.",
          "Agora cada aparelho volta como estava antes do teste."]
    await bot.send_message(t["chat"], "\n".join(L), parse_mode=ParseMode.HTML, reply_markup=kb_apos())
    # volta como estava: temperatura de antes (agrupada) e desliga os que estavam desligados
    por_temp = {}
    for i in t["ids"]:
        a, u = t["antes"][i], por_id.get(i)
        if u and a.get("alvo") is not None and a["alvo"] != TESTE_TEMP:
            por_temp.setdefault(a["alvo"], []).append(u)
    for alvo, lst in por_temp.items():
        await pedir(bot, True, lst, "teste:volta", t["chat"], None, "", editar=False, temp=alvo, acompanhar=False)
    desl = [por_id[i] for i in t["ids"] if i in por_id and not t["antes"][i]["ligado"]]
    if desl:
        await pedir(bot, False, desl, "teste:volta", t["chat"], None, "", editar=False, acompanhar=False)
    est["teste_pos"] = {"ids": t["ids"], "ate": time.time() + 10 * 60}
    est["teste"] = None


# ------------------------------------------------------------------ 20/12: "Abertura de casa" (pré-resfriamento da manhã)
# Liga alguns aparelhos a 22° das 8:30 às 10:00: a equipe trabalha sem calor e ajuda a secar o chão.
PRE_PADRAO = {"ativo": False, "so_dia": None, "inicio": "08:30", "fim": "10:00", "temp": 22,
              "aparelhos": ["JERI 01", "JERI 03", "BAR", "CANOA 01", "CANOA 04"]}


def pre_cfg() -> dict:
    return {**PRE_PADRAO, **(B.ler(_arq("ac_pre.json"), {}) or {})}


def _pre_hm(txt):
    h, m = map(int, txt.split(":"))
    return _agora().replace(hour=h, minute=m, second=0, microsecond=0)


def _pre_dia_unico():
    """"Só uma vez": hoje, se ainda dá tempo (antes do fim); senão amanhã."""
    c = pre_cfg()
    return _agora().date() if _agora() < _pre_hm(c["fim"]) else _agora().date() + timedelta(days=1)


def pre_vale(dia) -> bool:
    c = pre_cfg()
    return bool(c.get("ativo")) or c.get("so_dia") == dia.isoformat()


def pre_alvos(ac) -> list[dict]:
    """Nome com número (JERI 01) = só aquele aparelho; sem número (BAR) = todos daquele setor."""
    import re
    out = []
    for item in pre_cfg()["aparelhos"]:
        alvo = B.normalizar(item).upper().strip()
        for u in ac["unidades"]:
            n = B.normalizar(u["nome"]).upper().strip()
            ok = (n == alvo) if re.search(r"\d", alvo) else _bate(u["nome"], item)
            if ok and u not in out:
                out.append(u)
    return out


def _rotulo_pre() -> str:
    c = pre_cfg()
    if c.get("ativo"):
        return f"🏠 Abertura de casa {c['inicio']}–{c['fim']}: todo dia ✅"
    if c.get("so_dia"):
        return f"🏠 Abertura de casa {c['inicio']}–{c['fim']}: só {date.fromisoformat(c['so_dia']):%d/%m}"
    return f"🏠 Abertura de casa ({c['inicio']}–{c['fim']})"


def tela_pre(ac):
    c = pre_cfg()
    alvos_ = pre_alvos(ac)
    if c.get("ativo"):
        st = "✅ <b>Ligado todo dia</b>"
    elif c.get("so_dia"):
        st = f"✅ <b>Programado só para {date.fromisoformat(c['so_dia']):%d/%m}</b>"
    else:
        st = "⚪ <b>Desligado</b>"
    L = [f"🏠 <b>Abertura de casa</b> ({c['inicio']} às {c['fim']}, {AI._num(c['temp'])})", "",
         f"Às <b>{c['inicio']}</b> o robô liga só estes aparelhos em <b>{AI._num(c['temp'])}</b> (mesmo no período "
         f"desligado da manhã), para a equipe trabalhar sem calor e ajudar a secar o chão. Às <b>{c['fim']}</b> "
         "desliga de novo e eles voltam a ligar no horário já programado:",
         ", ".join(f"{_ico(u)} {B.esc(u['nome'])}" for u in alvos_) or "(nenhum aparelho encontrado)",
         "", f"Situação: {st}"]
    if c.get("por"):
        L.append(f"<i>Última mudança: {B.esc(c['por'])}</i>")
    un = _pre_dia_unico()
    kb = [[Bt("✅ Ligar todo dia", callback_data="ac|pr|on")] if not c.get("ativo") else
          [Bt("⛔ Desligar (não fazer mais)", callback_data="ac|pr|off")]]
    if not c.get("ativo"):
        kb.append([Bt(f"▶️ Só {'hoje' if un == _agora().date() else 'amanhã'} ({un:%d/%m})", callback_data="ac|pr|um")])
        if c.get("so_dia"):
            kb.append([Bt("⛔ Cancelar", callback_data="ac|pr|off")])
    kb.append([Bt("⬅️ Voltar", callback_data="ac|menu")])
    return "\n".join(L), Kb(kb)


async def pre_tick(bot, ac, est):
    hj = _agora()
    if not pre_vale(hj.date()):
        return
    c = pre_cfg()
    ini, fim = _pre_hm(c["inicio"]), _pre_hm(c["fim"])
    st = est.get("pre") or {}
    if st.get("dia") != hj.date().isoformat():
        st = {"dia": hj.date().isoformat()}
    alvos_ = pre_alvos(ac)
    chat, top = destino()
    if ini <= hj < fim - timedelta(minutes=5) and not st.get("ligou"):
        st["ligou"] = True
        est["pre"] = st
        ids = {str(u["id"]) for u in alvos_}  # o período desligado da manhã não derruba eles
        for v in (est.get("bloq") or {}).values():
            if v.get("inicio_feito") and not v.get("fim_feito"):
                v["libera"] = sorted(set(v.get("libera") or []) | ids)
        alvos_ = await sem_erro(bot, alvos_)
        lst = [u for u in alvos_ if not u.get("ligado")]
        if not alvos_:
            await avisar(bot, "🏠 <b>Abertura de casa</b>: não liguei nada, todos os aparelhos dela estão com erro.")
            return
        texto = (f"🏠 <b>Abertura de casa</b> ({c['inicio']}–{c['fim']}): ligando em {AI._num(c['temp'])} "
                 + (", ".join(B.esc(u["nome"]) for u in lst) if lst else "(já estavam ligados; só ajusto a temperatura)")
                 + f". Às {c['fim']} desligo de novo.")
        m = await avisar(bot, texto)
        if lst:
            await pedir(bot, True, lst, "pre", chat, m.message_id if m else None, texto, editar=False)
        if alvos_:  # depois de ligar (o notebook faz os pedidos na ordem), ajusta a temperatura
            await pedir(bot, True, alvos_, "pre", chat, None, f"🏠 Abertura de casa: ajuste de {AI._num(c['temp'])}",
                        editar=False, temp=float(c["temp"]), acompanhar=False)
    elif hj >= fim and st.get("ligou") and not st.get("desligou"):
        st["desligou"] = True
        est["pre"] = st
        if hj > fim + timedelta(minutes=60):
            return  # robô ficou parado: o período desligado/horários cuidam
        for v in (est.get("bloq") or {}).values():  # mantém o estado em memória igual ao gravado
            v["libera"] = [i for i in (v.get("libera") or []) if i not in {str(u["id"]) for u in alvos_}]
        lst = [u for u in alvos_ if u.get("ligado")]
        if lst:
            texto = (f"🏠 <b>Abertura de casa</b>: fim às {c['fim']}, desligando "
                     + ", ".join(B.esc(u["nome"]) for u in lst) + ". Voltam no horário programado.")
            m = await avisar(bot, texto)
            await pedir(bot, False, lst, "pre", chat, m.message_id if m else None, texto, editar=False)
    est["pre"] = st
    if c.get("so_dia") and c["so_dia"] < hj.date().isoformat():
        c["so_dia"] = None
        B.gravar(_arq("ac_pre.json"), c)


# ------------------------------------------------------------------ 24/12: ventilador (pedido do Pedro)
# No turbo o ventilador vai ao máximo; quando o turbo acaba, volta para a velocidade que estava antes.
VENT_TXT = {"MAX": "máximo", "POWER": "potência máxima", "SUPER_HIGH": "super alta", "SUPERHIGH": "super alta",
            "HIGH": "alta", "MID": "média", "MED": "média", "MIDDLE": "média", "LOW": "baixa", "SLOW": "mínima",
            "AUTO": "automática"}
VENT_FORTES = ("POWER", "SUPER_HIGH", "SUPERHIGH", "HIGH")


def vent_txt(v) -> str:
    return VENT_TXT.get(str(v or "").upper(), str(v or "—").lower())


def vent_opcoes(ac) -> list[str]:
    """Velocidades informadas pelo notebook (as que a central mostra); sem elas, só as básicas."""
    return [v for v in (ac.get("velocidades") or ["HIGH", "AUTO"]) if v in VENT_TXT]


def vent_guardar(us, ate):
    g = B.ler(_arq("ac_vent_antes.json"), {})
    for u in us:
        k = str(u["id"])
        antes = g[k]["vent"] if k in g else (str(u.get("vent") or "").upper() or "AUTO")
        g[k] = {"vent": antes, "ate": max(ate, (g.get(k) or {}).get("ate", 0)), "n": 0}
    B.gravar(_arq("ac_vent_antes.json"), g)


def vent_esquecer(ids):
    g = B.ler(_arq("ac_vent_antes.json"), {})
    if any([g.pop(str(i), None) for i in ids]):  # lista: tira todos, não só o primeiro
        B.gravar(_arq("ac_vent_antes.json"), g)


def vent_ate_agora(ids):
    g = B.ler(_arq("ac_vent_antes.json"), {})
    for i in ids:
        if str(i) in g:
            g[str(i)]["ate"] = time.time()
    B.gravar(_arq("ac_vent_antes.json"), g)


async def vent_tick(bot, ac):
    """Fim do turbo: devolve a velocidade de antes (até 3 tentativas). Aparelho desligado espera religar."""
    g = B.ler(_arq("ac_vent_antes.json"), {})
    if not g:
        return
    agora, por_id, mudou, voltar = time.time(), {str(u["id"]): u for u in ac["unidades"]}, False, {}
    for k, r in list(g.items()):
        if agora < r["ate"]:
            continue
        u = por_id.get(k)
        atual = str((u or {}).get("vent") or "").upper()
        # já voltou, mexeram nele, ou antes do turbo já estava forte: nada a fazer
        if not u or atual not in VENT_FORTES or atual == r["vent"] or r["n"] >= 3 or agora > r["ate"] + 24 * 3600:
            g.pop(k)
            mudou = True
        elif u.get("ligado") and not _com_erro(u) and agora - r.get("ts", 0) > 6 * 60:
            r["n"], r["ts"] = r["n"] + 1, agora
            voltar.setdefault(r["vent"], []).append(u)
            mudou = True
    if mudou:
        B.gravar(_arq("ac_vent_antes.json"), g)
    for v, lst in voltar.items():
        await pedir(bot, None, lst, "auto:vent", destino()[0], None, "", editar=False, acompanhar=False, vent=v)


# ------------------------------------------------------------------ 24/12: partida das 11h (pedido do Pedro)
# Às 11:00 liga os salões em TURBO (19°) por 30 min e depois devolve ao controle normal (alvo do automático).
PART_PADRAO = {"ativo": True, "inicio": "11:00", "minutos": 30, "areas": ["Salão Jeri", "Salão Canoa", "Recepção", "Bar"]}
PART_JANELA = 60  # se a central voltar atrasada, ainda liga até 60 min depois
PART_PERGUNTA = ("12-25", "01-01")  # pode estar fechado: não liga sozinho, pergunta com um botão


def part_cfg() -> dict:
    return {**PART_PADRAO, **(B.ler(_arq("ac_partida.json"), {}) or {})}


def _rotulo_part() -> str:
    c = part_cfg()
    return f"⏱️ Partida das {c['inicio']} (turbo {c['minutos']} min)" + ("" if c["ativo"] else " · desligada")


def part_alvos(ac) -> list[dict]:
    """Áreas marcadas + o que já houver em horário de LIGAR nessa mesma hora."""
    c, wd = part_cfg(), _agora().weekday()
    fs = [h.get("filtro", "") for h in horarios() if h.get("ligar") and h.get("hora") == c["inicio"]
          and (not h.get("dias") or wd in h["dias"])]
    return [u for u in ac["unidades"] if AI.area(u["nome"]) in c["areas"] or any(_bate(u["nome"], f) for f in fs)]


def tela_part(ac):
    c = part_cfg()
    us = part_alvos(ac)
    L = [f"⏱️ <b>Partida das {c['inicio']}</b>: " + ("✅ ligada, todo dia" if c["ativo"] else "⛔ desligada"), "",
         f"O robô liga os aparelhos das áreas marcadas em <b>{AI._num(TURBO_TEMP)}</b>, com o ventilador no máximo, por <b>{c['minutos']} min</b>. "
         f"Depois volta para <b>{AI._num(auto_cfg()['alvo'])}</b> e o controle automático assume.",
         f"Aparelhos: <b>{len(us)}</b> (os com erro ficam de fora).",
         "No modo LIVRE ela não liga. Em 25/12 e 01/01 ele pergunta antes."]
    if c.get("por"):
        L.append(f"<i>Última mudança: {B.esc(c['por'])}</i>")
    linhas, lin = [], []
    for i, a in enumerate(AI.ORDEM):
        if a in AUTO_AREAS:
            lin.append(Bt(f"{'☑️' if a in c['areas'] else '⬜'} {a.replace('Salão ', '')}", callback_data=f"ac|pt|a|{i}"))
            if len(lin) == 2:
                linhas.append(lin)
                lin = []
    if lin:
        linhas.append(lin)
    linhas.append([Bt("⛔ Desligar a partida", callback_data="ac|pt|off") if c["ativo"] else
                   Bt("✅ Ligar a partida", callback_data="ac|pt|on")])
    linhas.append([Bt("⬅️ Voltar", callback_data="ac|menu")])
    return "\n".join(L), Kb(linhas)


def _part_marcar_horarios(est):
    """O horário comum de LIGAR das 11:00 fica como feito: a partida já liga esses aparelhos."""
    import hashlib
    hj, c = _agora(), part_cfg()
    hoje = hj.date().isoformat()
    ag = est.setdefault("agenda", {})
    for h in horarios():
        if h.get("ligar") and h.get("hora") == c["inicio"]:
            k = hashlib.md5(f"{hoje}|{h['hora']}|{h.get('filtro', '')}|1".encode()).hexdigest()[:10]
            ag[k] = {"dia": hoje, "hora": h["hora"], "filtro": h.get("filtro", ""), "ligar": True, "feito": True,
                     "prazo": _pre_hm(c["inicio"]).isoformat()}


async def part_iniciar(bot, ac, est, st):
    c, hj = part_cfg(), _agora()
    us = await sem_erro(bot, part_alvos(ac))
    st["feito"] = True
    est["part"] = st
    if not us:
        await avisar(bot, f"⏱️ <b>Partida das {c['inicio']}</b>: não liguei nada, nenhum aparelho disponível sem erro.")
        return
    ate = time.time() + c["minutos"] * 60
    st.update(ate=ate, ids=[str(u["id"]) for u in us])
    folga = B.ler(_arq("ac_folga.json"), {})  # durante o turbo o automático não mexe
    for u in us:
        folga[str(u["id"])] = max(folga.get(str(u["id"]), 0), ate)
    B.gravar(_arq("ac_folga.json"), folga)
    vent_guardar(us, ate)
    desl = [u for u in us if not u.get("ligado")]
    texto = (f"⏱️ <b>Partida das {c['inicio']}</b>: "
             + (f"ligando {len(desl)} aparelho(s)" if desl else "já estavam todos ligados")
             + f" em <b>turbo {AI._num(TURBO_TEMP)}</b>, ventilador no máximo, até {hj + timedelta(minutes=c['minutos']):%H:%M}. "
             f"Depois volto para {AI._num(auto_cfg()['alvo'])}.\n" + ", ".join(B.esc(u["nome"]) for u in us[:25]))
    m = await avisar(bot, texto)
    chat, _ = destino()
    if desl:
        await pedir(bot, True, desl, "partida", chat, m.message_id if m else None, texto, editar=False)
    await pedir(bot, True, us, "partida", chat, None, "", editar=False, temp=TURBO_TEMP, acompanhar=False,
                vent="MAX")


async def part_tick(bot, ac, est):
    c, hj = part_cfg(), _agora()
    hoje = hj.date().isoformat()
    st = est.get("part") or {}
    if st.get("dia") != hoje:
        st = {"dia": hoje}
    est["part"] = st
    ini = _pre_hm(c["inicio"])
    if c["ativo"] and not st.get("feito") and ini <= hj < ini + timedelta(minutes=PART_JANELA):
        if livre_ativo():
            st["feito"] = True
            await avisar(bot, f"⏱️ {c['inicio']}: <b>não liguei o ar porque o modo LIVRE está ativo</b> (por "
                              f"{B.esc(livre().get('por', '?'))}, desde {B.esc(livre().get('desde_txt', '?'))}). "
                              "Para o robô voltar a cuidar, toque em AUTOMÁTICO.",
                         reply_markup=Kb([[Bt("🚀 Ligar em turbo agora", callback_data="ac|pt|go")], [_botao_livre()]]))
        elif hj.strftime("%m-%d") in PART_PERGUNTA:
            st["feito"] = True
            await avisar(bot, f"⏱️ {c['inicio']}: hoje é feriado e <b>não liguei o ar</b>. A loja abre?",
                         reply_markup=Kb([[Bt("🚀 Sim, ligar em turbo agora", callback_data="ac|pt|go")]]))
        else:
            _part_marcar_horarios(est)
            await part_iniciar(bot, ac, est, st)
        return
    # fim do turbo: volta ao normal. Quem está no automático é ajustado por ele; os outros, aqui (3 tentativas)
    if st.get("ate") and time.time() >= st["ate"] and not st.get("fim") and not livre_ativo():
        alvo = float(auto_cfg()["alvo"])
        lst = [u for u in ac["unidades"] if str(u["id"]) in st["ids"] and u.get("ligado") and not _com_erro(u)
               and u.get("alvo") is not None and abs(u["alvo"] - TURBO_TEMP) < 0.5 and not auto_gere(u, est)]
        if not st.get("avisou_fim"):
            st["avisou_fim"] = True
            await avisar(bot, f"⏱️ Fim do turbo da partida: voltando para <b>{AI._num(alvo)}</b>.")
        if not lst:
            if time.time() > st["ate"] + 25 * 60:
                st["fim"] = True
        elif time.time() - st.get("volta_ts", 0) > 6 * 60:
            if st.get("volta_n", 0) >= 3:
                st["fim"] = True
                await avisar(bot, f"⚠️ <b>Continuam em {AI._num(TURBO_TEMP)}</b> depois de 3 tentativas: "
                             + ", ".join(B.esc(u["nome"]) for u in lst) + ". Ajustem na central ou no controle.")
            else:
                st["volta_n"], st["volta_ts"] = st.get("volta_n", 0) + 1, time.time()
                await pedir(bot, None, lst, "partida", destino()[0], None, "", editar=False, temp=alvo, acompanhar=False)


async def part_sem_leitura(bot, est, motivo):
    """Chegou a hora de ligar e o robô está sem ler a central: avisa logo, para ligarem na mão."""
    c, hj = part_cfg(), _agora()
    hoje = hj.date().isoformat()
    ini = _pre_hm(c["inicio"])
    st = est.get("part") or {}
    if st.get("dia") != hoje:
        st = {"dia": hoje}
    est["part"] = st
    if (c["ativo"] and not livre_ativo() and not st.get("feito") and not st.get("avisou_cego")
            and ini + timedelta(minutes=3) <= hj < ini + timedelta(minutes=PART_JANELA)):
        st["avisou_cego"] = True
        await avisar(bot, f"🚨 <b>{c['inicio']}: não consegui ligar o ar</b>, estou sem a leitura da central.\n"
                          "<b>Liguem na central LG ou no controle.</b> Se a leitura voltar até "
                          f"{ini + timedelta(minutes=PART_JANELA):%H:%M}, eu ligo o que faltar.\n"
                          f"<i>{B.esc(motivo[:150])}</i>")


# ------------------------------------------------------------------ bloqueios (períodos em que o ar fica desligado)
BLOQ_PADRAO = [  # pedido do Pedro (08/12): salões, recepção, bar e WC
    {"id": "manha", "inicio": "07:00", "fim": "11:00", "filtro": "JERI CANOA RECEPÇÃO BAR WC", "religar": False},
    # 09/12: passou para 14:30, com aviso 5 min antes (adiar / manter alguns / desligar agora), como o das 21:35
    # 12/12: só de segunda a quinta (sexta, sábado e domingo a loja não fecha à tarde: ar fica livre)
    {"id": "tarde", "inicio": "14:30", "fim": "17:30", "filtro": "JERI CANOA RECEPÇÃO BAR WC", "religar": True,
     "aviso": True, "dias": [0, 1, 2, 3]},
]


def bloqueios() -> list[dict]:
    lst = B.ler(_arq("ac_bloqueios.json"), BLOQ_PADRAO)
    for r in lst:  # configurações antigas guardadas sem dias: a tarde passa a valer só seg–qui
        if r.get("id") == "tarde" and "dias" not in r:
            r["dias"] = [0, 1, 2, 3]
    return lst


def _bloq_txt(r) -> str:
    return (f"{r['inicio']}–{r['fim']}: desligados {r['filtro']}"
            + (" (religa às " + r["fim"] + " os que estavam ligados)" if r.get("religar") else "")
            + (f" ({dias_txt(r.get('dias'))})" if r.get("dias") else ""))


async def bloqueio_tick(bot, ac, est):
    import hashlib
    hj = _agora()
    hoje = hj.date().isoformat()
    todos = {k: v for k, v in (est.get("bloq") or {}).items() if v.get("dia") == hoje}
    for r in bloqueios():
        if r.get("dias") and hj.weekday() not in r["dias"]:
            continue
        h1, m1 = map(int, r["inicio"].split(":"))
        h2, m2 = map(int, r["fim"].split(":"))
        ini = hj.replace(hour=h1, minute=m1, second=0, microsecond=0)
        fim = hj.replace(hour=h2, minute=m2, second=0, microsecond=0)
        k = hashlib.md5(f"{hoje}|{r['id']}".encode()).hexdigest()[:8]
        st = todos.setdefault(k, {"dia": hoje, "id": r["id"], "ped": {}, "libera": []})
        if st.get("ini_adiado"):
            ini = min(datetime.fromisoformat(st["ini_adiado"]), fim)
        bate = [u for u in ac["unidades"] if _bate(u["nome"], r["filtro"])]
        # aviso antes de desligar (com botões), igual ao horário das 21:35
        if r.get("aviso") and not st.get("inicio_feito") and not st.get("avisado") \
                and ini - timedelta(minutes=AVISO_MIN()) <= hj < ini:
            st["avisado"] = True
            lig = [u for u in bate if u.get("ligado")]
            if lig:
                m = await avisar(bot, texto_aviso_bloq(r, st, lig, ini), reply_markup=kb_aviso_bloq(k))
                st["msg"] = m.message_id if m else None
            continue
        if ini <= hj < fim:
            agora_ts = time.time()
            lig = [u for u in bate if u.get("ligado") and str(u["id"]) not in st["libera"]
                   and str(u["id"]) not in em_teste(est)
                   and agora_ts - st["ped"].get(str(u["id"]), 0) > 6 * 60]
            if not st.get("inicio_feito"):
                st["inicio_feito"] = True
                if st.get("msg"):  # tira os botões do aviso
                    try:
                        chat, _ = destino()
                        await bot.edit_message_reply_markup(chat, st["msg"], reply_markup=None)
                    except Exception:
                        pass
                if r.get("religar"):
                    st["religar"] = [str(u["id"]) for u in lig]
                if not lig:
                    continue
                for u in lig:
                    st["ped"][str(u["id"])] = agora_ts
                texto = (f"⏸️ <b>Ar desligado das {ini:%H:%M} às {r['fim']}</b>: desligando {len(lig)} aparelho(s)"
                         + (f". Voltam a ligar às {r['fim']}." if r.get("religar") else ".") + "\n"
                         + ", ".join(B.esc(u["nome"]) for u in lig))
                m = await avisar(bot, texto, reply_markup=kb_apos())
                chat, _ = destino()
                await pedir(bot, False, lig, f"bloqueio:{r['id']}", chat, m.message_id if m else None, texto,
                            editar=False)
                continue
            if lig:  # ligaram durante o bloqueio: desliga de novo e avisa (com opção de liberar)
                for u in lig:
                    st["ped"][str(u["id"])] = agora_ts
                texto = (f"<b>Ligaram o ar durante o período desligado ({r['inicio']}–{r['fim']})</b> ⚠️\n"
                         "Desligando de novo: " + ", ".join(B.esc(u["nome"]) for u in lig))
                linhas = [[Bt(f"✅ Liberar {u['nome'][:16]} até {r['fim']}", callback_data=f"ach|bl|{k}|{u['id']}")]
                          for u in lig[:6]]
                linhas.insert(0, [Bt(f"🔓 Liberar TODOS até {r['fim']}", callback_data="ac|lfg|all")])
                m = await avisar(bot, texto, reply_markup=Kb(linhas))
                chat, _ = destino()
                await pedir(bot, False, lig, f"bloqueio:{r['id']}", chat, None, texto, editar=False,
                            acompanhar=False)  # o próprio vigia confere no minuto seguinte
        elif hj >= fim and st.get("inicio_feito") and not st.get("fim_feito"):
            st["fim_feito"] = True
            if not r.get("religar") or hj >= fim + timedelta(minutes=40):
                continue
            ids = set(st.get("religar") or [])
            lst = [u for u in bate if str(u["id"]) in ids and not u.get("ligado")]
            lst = await sem_erro(bot, lst)
            if not lst:
                continue
            texto = (f"▶️ <b>{r['fim']}: religando o ar</b> que foi desligado na pausa ({len(lst)}):\n"
                     + ", ".join(B.esc(u["nome"]) for u in lst))
            m = await avisar(bot, texto)
            chat, _ = destino()
            await pedir(bot, True, lst, f"bloqueio:{r['id']}", chat, m.message_id if m else None, texto,
                        editar=False)
    est["bloq"] = todos


def texto_aviso_bloq(r, st, lig, ini) -> str:
    fica = [u for u in lig if str(u["id"]) in st["libera"]]
    sai = [u for u in lig if str(u["id"]) not in st["libera"]]
    L = [f"<b>Ar-condicionado vai desligar às {ini:%H:%M}</b> ⏰ (pausa até {r['fim']}"
         + (", depois religa sozinho)" if r.get("religar") else ")"),
         f"Vão desligar ({len(sai)}): " + (", ".join(B.esc(u["nome"]) for u in sai) or "nenhum")]
    if fica:
        L.append(f"Ficam ligados ({len(fica)}): " + ", ".join(B.esc(u["nome"]) for u in fica))
    L += ["", f"Ainda precisa? <b>Adiar {ADIAR_MIN()} min</b> adia todos; "
              "<b>Manter alguns ligados</b> escolhe quais não desligar."]
    return "\n".join(L)


def kb_aviso_bloq(k):
    return Kb([[Bt(f"⏸️ Adiar {ADIAR_MIN()} min", callback_data=f"ach|ba|{k}"),
                Bt("Pode desligar agora", callback_data=f"ach|bk|{k}")],
               [Bt("✋ Manter alguns ligados", callback_data=f"ach|bm|{k}")]])


async def botao_aviso_bloq(update, context, acao, k, extra=None):
    q = update.callback_query
    est = B.ler(_arq("ac_estado.json"), {})
    st = (est.get("bloq") or {}).get(k)
    r = next((r for r in bloqueios() if st and r["id"] == st.get("id")), None)
    if not st or not r or st.get("inicio_feito"):
        await q.answer("Esse desligamento já aconteceu.", show_alert=True)
        try:
            await q.edit_message_reply_markup(reply_markup=None)
        except Exception:
            pass
        return
    if not pode_operar(q.from_user.id, q.message.chat.id):
        await q.answer("Só pessoas do grupo podem mexer nisso.", show_alert=True)
        return
    hj = _agora()
    h1, m1 = map(int, r["inicio"].split(":"))
    ini = datetime.fromisoformat(st["ini_adiado"]) if st.get("ini_adiado") else \
        hj.replace(hour=h1, minute=m1, second=0, microsecond=0)
    quem = getattr(q.from_user, "first_name", None) or "alguém"
    try:
        ac = await asyncio.to_thread(retrato)
        lig = [u for u in ac["unidades"] if u.get("ligado") and _bate(u["nome"], r["filtro"])]
    except Exception as e:
        await q.answer(f"Sem dados do ar: {str(e)[:150]}", show_alert=True)
        return
    if acao == "ba":
        novo = max(ini, hj) + timedelta(minutes=ADIAR_MIN())
        st["ini_adiado"] = novo.isoformat()
        st["avisado"] = False
        st["msg"] = None
        B.gravar(_arq("ac_estado.json"), est)
        await q.answer(f"Adiado para {novo:%H:%M}")
        await q.edit_message_text(B.limpar_texto(f"<b>Desligamento do ar adiado para {novo:%H:%M}</b> ⏸️\n"
                                                 f"Adiado por {B.esc(quem)}. Aviso de novo {AVISO_MIN()} min antes."),
                                  parse_mode=ParseMode.HTML, reply_markup=kb_apos())
    elif acao == "bk":
        st["ini_adiado"] = hj.isoformat()
        B.gravar(_arq("ac_estado.json"), est)
        await q.answer("Desligando…")
        await q.edit_message_reply_markup(reply_markup=None)
        await vigiar(context)
    else:  # bm (menu), bt (troca), bv (voltar)
        if acao == "bt":
            i = str(extra)
            if i in st["libera"]:
                st["libera"].remove(i)
            else:
                st["libera"].append(i)
            B.gravar(_arq("ac_estado.json"), est)
        await q.answer()
        if acao == "bv":
            kb = kb_aviso_bloq(k)
        else:
            linhas, lin = [], []
            for u in lig:
                fica = str(u["id"]) in st["libera"]
                lin.append(Bt(f"{'✅ fica' if fica else '⚪ desliga'} · {u['nome'][:18]}",
                              callback_data=f"ach|bt|{k}|{u['id']}"))
                if len(lin) == 2:
                    linhas.append(lin)
                    lin = []
            if lin:
                linhas.append(lin)
            linhas.append([Bt("⬅️ Pronto", callback_data=f"ach|bv|{k}")])
            kb = Kb(linhas)
        try:
            await q.edit_message_text(B.limpar_texto(texto_aviso_bloq(r, st, lig, ini)), parse_mode=ParseMode.HTML,
                                      reply_markup=kb)
        except Exception:
            pass


async def botao_liberar(q, k, uid):
    est = B.ler(_arq("ac_estado.json"), {})
    st = (est.get("bloq") or {}).get(k)
    if not st:
        await q.answer("Esse período já terminou.", show_alert=True)
        return
    if not pode_operar(q.from_user.id, q.message.chat.id):
        await q.answer("Só pessoas do grupo podem liberar.", show_alert=True)
        return
    if uid not in st["libera"]:
        st["libera"].append(uid)
    B.gravar(_arq("ac_estado.json"), est)
    nome = getattr(q.from_user, "first_name", None) or "alguém"
    await q.answer("Liberado até o fim do período. Pode ligar de novo.", show_alert=True)
    try:
        await q.message.reply_text(f"✅ Aparelho liberado por {nome} até o fim do período. Pode ligar de novo "
                                   "(pelo controle ou pelo painel).")
    except Exception:
        pass


def bloqueios_ativos() -> list[dict]:
    """Períodos desligados valendo agora (considerando adiamentos de hoje)."""
    hj = _agora()
    est = B.ler(_arq("ac_estado.json"), {})
    sts = {v.get("id"): v for v in (est.get("bloq") or {}).values() if v.get("dia") == hj.date().isoformat()}
    out = []
    for r in bloqueios():
        if r.get("dias") and hj.weekday() not in r["dias"]:
            continue
        h1, m1 = map(int, r["inicio"].split(":"))
        h2, m2 = map(int, r["fim"].split(":"))
        ini = hj.replace(hour=h1, minute=m1, second=0, microsecond=0)
        st = sts.get(r["id"]) or {}
        if st.get("ini_adiado"):
            ini = datetime.fromisoformat(st["ini_adiado"])
        if ini <= hj < hj.replace(hour=h2, minute=m2, second=0, microsecond=0):
            out.append(r)
    return out


def liberar_no_bloqueio(ids):
    """Quem LIGA pelo robô durante um período desligado libera o aparelho até o fim do período."""
    est = B.ler(_arq("ac_estado.json"), {})
    mudou = False
    for st in (est.get("bloq") or {}).values():
        if st.get("inicio_feito") and not st.get("fim_feito"):
            for i in ids:
                if str(i) not in st["libera"]:
                    st["libera"].append(str(i))
                    mudou = True
    if mudou:
        B.gravar(_arq("ac_estado.json"), est)


async def cmd_ac_bloqueios(update: Update, context: ContextTypes.DEFAULT_TYPE):
    L = ["<b>Períodos com o ar desligado</b>", ""]
    L += [f"• {B.esc(_bloq_txt(r))}" for r in bloqueios()] or ["Nenhum."]
    L += ["", "Se alguém ligar nesse período, o robô desliga de novo e avisa (com botão para liberar).",
          "Para mudar os horários ou setores, fale com quem configura o robô."]
    await update.effective_message.reply_text("\n".join(L), parse_mode=ParseMode.HTML)


# ------------------------------------------------------------------ alertas para a gerência
ALERTAS_PADRAO = [  # pedido do Pedro (08/12): seg a qui a loja fecha das 15:30 às 17:30
    {"id": "fechado", "inicio": "15:30", "fim": "17:30", "dias": [0, 1, 2, 3], "filtro": "JERI CANOA RECEPÇÃO BAR",
     "motivo": "loja fechada"},
]


def alertas_ger() -> list[dict]:
    return B.ler(_arq("ac_alertas_ger.json"), ALERTAS_PADRAO)


async def alertas_tick(bot, ac, est):
    """Aparelhos ligados num período em que não deveriam: avisa a gerência (de novo a cada 30 min se continuarem)."""
    hj = _agora()
    hoje = hj.date().isoformat()
    todos = {k: v for k, v in (est.get("alertas_ger") or {}).items() if k.startswith(hoje)}
    for r in alertas_ger():
        if r.get("dias") and hj.weekday() not in r["dias"]:
            continue
        h1, m1 = map(int, r["inicio"].split(":"))
        h2, m2 = map(int, r["fim"].split(":"))
        if not (hj.replace(hour=h1, minute=m1, second=0) <= hj < hj.replace(hour=h2, minute=m2, second=0)):
            continue
        k = f"{hoje}|{r['id']}"
        st = todos.setdefault(k, {})
        lig = [u for u in ac["unidades"] if u.get("ligado") and _bate(u["nome"], r["filtro"])
               and str(u["id"]) not in em_teste(est)]
        novos = [u for u in lig if time.time() - st.get(str(u["id"]), 0) > 30 * 60]
        if not novos:
            continue
        for u in novos:
            st[str(u["id"])] = time.time()
        L = [f"<b>Ar-condicionado ligado: {B.esc(r.get('motivo', 'área sem uso'))} ({r['inicio']}–{r['fim']})</b> ⚠️",
             f"Não precisa ficar ligado. Ligados agora ({len(lig)}):"]
        L += [f"• {B.esc(u['nome'])} – ambiente {AI._num(u.get('temp'))}" for u in lig]
        linhas, lin = [], []
        for u in lig[:12]:
            lin.append(Bt(f"⚪ Desligar {u['nome'][:16]}", callback_data=f"ac|u|{u['id']}|cf"))
            if len(lin) == 2:
                linhas.append(lin)
                lin = []
        if lin:
            linhas.append(lin)
        if len(lig) > 1:
            linhas.append([Bt(f"⚪ Desligar todos ({len(lig)})", callback_data=f"ac|c|0|g{r['id']}|cf")])
        await avisar(bot, "\n".join(L), para=destino_gerencia(), reply_markup=Kb(linhas))
    est["alertas_ger"] = todos


async def cmd_configurar_gerencia(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if update.effective_chat.type == "private":
        await msg.reply_text("Envie este comando DENTRO do grupo (ou tópico) da gerência.")
        return
    if str(update.effective_user.id) != str(B.CFG.get("gestor_chat_id")):
        await msg.reply_text("Só o gestor pode configurar.")
        return
    topico = msg.message_thread_id if msg.is_topic_message else 0
    B.salvar_ajuste(ac_ger_chat_id=update.effective_chat.id, ac_ger_topico_id=topico)
    L = ["✅ Pronto! Os alertas do ar para a gerência vão chegar aqui:"]
    L += [f"• {r['inicio']}–{r['fim']} ({dias_txt(r.get('dias'))}): {r['filtro']} ligado → alerta" for r in alertas_ger()]
    await msg.reply_text("\n".join(L))


# ------------------------------------------------------------------ controle automático 23° (salões)
# 13/12 (pedido do Pedro): com a loja aberta, segurar o AMBIENTE dos salões em ~23°:
#  1) trava o ajuste dos aparelhos ligados em 23° (corrige quem colocar 18°);
#  2) se a média do ambiente da área cair a 22,5° ou menos, desliga 1 aparelho (rodízio);
#     se subir a 23,5° ou mais, religa 1 dos que o ROBÔ desligou.
#  Proteções: cada aparelho fica no mínimo 15 min ligado/desligado; 1 ação por área a cada 10 min;
#  sempre fica pelo menos 1 ligado na área; quem religar na mão um aparelho que o robô desligou
#  tem 1 h de folga (o robô não mexe nele); teste de equipamentos e períodos desligados têm prioridade.
ECO_TEMP = 22.0  # 23/12: modo econômico em 22° (antes 23,5°; ambiente muito quente). Todos ligados
TURBO_TEMP = 19.0  # 17/12: turbo (todos ligados, ajuste 19°)
AUTO_AREAS = ["Salão Jeri", "Salão Canoa", "Eventos", "Recepção", "Bar"]
# 21/12: clientes reclamando de calor → alvo 22° (antes 23°). Decide pela MÉDIA do ambiente de todos os
# aparelhos do salão; todos entram no rodízio (desliga o que está ligado há mais tempo, religa o que está
# desligado há mais tempo e, com a média na faixa, troca um pelo outro a cada 30 min); nunca menos de 50% ligados.
AUTO_PADRAO = {"ligado": True, "alvo": 22.0, "banda": 0.5, "min_ciclo": 15, "passo_min": 10,
               "abre": "11:00", "folga_manual_min": 60, "min_ligados": 0.5, "troca_min": 30}
AUTO_ALVOS = [21.0, 22.0, 23.0]


def auto_cfg() -> dict:
    c = dict(AUTO_PADRAO)
    c.update(B.ler(_arq("ac_auto.json"), {}))
    return c


def _fim_noite(hj) -> str:
    """Hora do "desligar todos" da noite de hoje (21:35 seg–qui, 22:05 sex–dom...)."""
    hs = [h["hora"] for h in horarios() if not h.get("ligar") and not h.get("filtro")
          and (not h.get("dias") or hj.weekday() in h["dias"]) and "18:00" <= h["hora"] < "23:59"
          and not h.get("silencioso")]
    return min(hs) if hs else "22:00"


def auto_janela(hj=None) -> bool:
    """Loja aberta: da abertura até o desligamento da noite (os períodos desligados contam à parte)."""
    hj = hj or _agora()
    c = auto_cfg()
    return c["abre"] <= hj.strftime("%H:%M") < _fim_noite(hj)


def _bloqueado_agora(nome, ativos) -> bool:
    return any(_bate(nome, r.get("filtro", "")) for r in ativos)


def auto_gere(u, est, ativos=None, hj=None) -> bool:
    """Este aparelho está sob o controle automático agora?"""
    c = auto_cfg()
    if not c.get("ligado") or (c.get("pausa_ate") and time.time() < c["pausa_ate"]):
        return False
    if AI.area(u["nome"]) not in AUTO_AREAS or not auto_janela(hj):
        return False
    if str(u["id"]) in em_teste(est):
        return False
    ativos = bloqueios_ativos() if ativos is None else ativos
    return not _bloqueado_agora(u["nome"], ativos)


def _auto_log(a, txt):
    a.setdefault("log", []).append(f"{_agora():%d/%m %H:%M} {txt}")
    a["log"] = a["log"][-40:]


async def auto_tick(bot, ac, est):
    c = auto_cfg()
    a = est.setdefault("auto", {})
    agora = time.time()
    vis, off_robo, manual = a.setdefault("vis", {}), a.setdefault("off_robo", {}), a.setdefault("manual", {})
    # acompanha há quanto tempo cada aparelho está ligado/desligado
    for u in ac["unidades"]:
        k, lig = str(u["id"]), bool(u.get("ligado"))
        if k not in vis or vis[k][0] != lig:
            if lig and k in off_robo and not a.get("ligando", {}).get(k):  # religaram na mão
                manual[k] = agora + c["folga_manual_min"] * 60
                off_robo.pop(k, None)
                _auto_log(a, f"{u['nome']} religado na mão: folga de {c['folga_manual_min']} min")
            vis[k] = [lig, agora]
            a.get("ligando", {}).pop(k, None)
    for k, t in (B.ler(_arq("ac_folga.json"), {}) or {}).items():  # liberados pelo "Ligar fora do horário"
        if t > agora:
            manual[k] = max(manual.get(k, 0), t)
    for k in [k for k, t in manual.items() if t < agora]:
        manual.pop(k)
    ativos = bloqueios_ativos()
    hj = _agora()
    if not auto_janela(hj):
        off_robo.clear()  # loja fechada: o que o robô desligou fica desligado e sai do rodízio
        return
    if not c.get("ligado") or (c.get("pausa_ate") and agora < c["pausa_ate"]):
        return
    gerir = [u for u in ac["unidades"] if auto_gere(u, est, ativos, hj)]
    if not gerir:
        return
    chat = destino()[0]
    alvo, banda = float(c["alvo"]), float(c["banda"])
    # 1) trava o ajuste em 23°
    sp = a.setdefault("sp", {})
    tent = a.setdefault("tent", {})  # 23/12: no máximo 3 tentativas de ajuste por aparelho/alvo/dia
    dia_ = hj.date().isoformat()
    for u in gerir:
        k = str(u["id"])
        if k in tent and (tent[k].get("dia") != dia_ or tent[k].get("alvo") != alvo
                          or (u.get("alvo") is not None and abs(u["alvo"] - alvo) < 0.5)):
            tent.pop(k)
    corrigir = [u for u in gerir if u.get("ligado") and u.get("alvo") is not None and abs(u["alvo"] - alvo) >= 0.5
                and str(u["id"]) not in manual and agora - sp.get(str(u["id"]), 0) > 5 * 60 and not _com_erro(u)]
    desistir = [u for u in corrigir if tent.get(str(u["id"]), {}).get("n", 0) >= 3]
    corrigir = [u for u in corrigir if u not in desistir]
    novos_ = [u for u in desistir if not tent[str(u["id"])].get("avisado")]
    if novos_:
        for u in novos_:
            tent[str(u["id"])]["avisado"] = True
        await avisar(bot, f"⚠️ <b>A central não aceitou o ajuste de {AI._num(alvo)}</b> (3 tentativas). Parei de insistir em:\n"
                     + "\n".join(f"• {B.esc(u['nome'])}: continua em {AI._num(u.get('alvo'))}" for u in novos_)
                     + "\nConfira na central LG se a temperatura desses aparelhos está travada.")
    if corrigir:
        await pedir(bot, None, corrigir, "auto:ajuste", chat, None, "", False, temp=alvo, acompanhar=False)
        for u in corrigir:
            k = str(u["id"])
            sp[k] = agora
            tent[k] = {"dia": dia_, "alvo": alvo, "n": tent.get(k, {}).get("n", 0) + 1}
        _auto_log(a, "ajuste → " + AI._num(alvo) + ": " + ", ".join(
            f"{u['nome']} (estava {AI._num(u.get('alvo'))})" for u in corrigir))
    # 2) rodízio por área pela média do ambiente
    ult = a.setdefault("ult_acao", {})
    for area in AUTO_AREAS:
        us = [u for u in gerir if AI.area(u["nome"]) == area]
        temps = [u["temp"] for u in us if u.get("temp") is not None]
        if not us or not temps or agora - ult.get(area, 0) < c["passo_min"] * 60:
            continue
        media = sum(temps) / len(temps)

        def tempo_estado(u):
            return agora - vis.get(str(u["id"]), [None, agora])[1]
        livres = [u for u in us if str(u["id"]) not in manual and str(u.get("erro", "0")) in ("0", "")]
        on_ = sum(1 for u in us if u.get("ligado"))
        minimo = max(1, math.ceil(len(us) * float(c.get("min_ligados", 0.5))))
        lig = [u for u in livres if u.get("ligado") and tempo_estado(u) >= c["min_ciclo"] * 60]
        des = [u for u in livres if not u.get("ligado") and str(u["id"]) in off_robo
               and tempo_estado(u) >= c["min_ciclo"] * 60]
        if media <= alvo - banda and on_ - 1 >= minimo and lig:
            x = max(lig, key=tempo_estado)  # o que está ligado há mais tempo descansa
            await pedir(bot, False, [x], "auto:rodizio", chat, None, "", False, acompanhar=False)
            off_robo[str(x["id"])] = agora
            ult[area] = agora
            _auto_log(a, f"{area}: média {AI._num(media)} → desliguei {x['nome']}")
        elif (media >= alvo + banda or on_ < minimo) and des:
            x = max(des, key=tempo_estado)  # o que está desligado há mais tempo volta
            a.setdefault("ligando", {})[str(x["id"])] = True
            await pedir(bot, True, [x], "auto:rodizio", chat, None, "", False, acompanhar=False)
            off_robo.pop(str(x["id"]), None)
            ult[area] = agora
            _auto_log(a, f"{area}: média {AI._num(media)} → religuei {x['nome']}")
        elif des and lig and alvo - banda < media < alvo + banda:
            # média na faixa: troca (religa o que descansou mais, desliga o que trabalhou mais) para todos girarem
            x = max(des, key=tempo_estado)
            y = max(lig, key=tempo_estado)
            if tempo_estado(x) >= float(c.get("troca_min", 30)) * 60 and tempo_estado(y) >= float(c.get("troca_min", 30)) * 60:
                a.setdefault("ligando", {})[str(x["id"])] = True
                await pedir(bot, True, [x], "auto:rodizio", chat, None, "", False, acompanhar=False)
                off_robo.pop(str(x["id"]), None)
                await pedir(bot, False, [y], "auto:rodizio", chat, None, "", False, acompanhar=False)
                off_robo[str(y["id"])] = agora
                ult[area] = agora
                _auto_log(a, f"{area}: média {AI._num(media)} → troca: liguei {x['nome']}, desliguei {y['nome']}")


def texto_temperaturas(ac) -> str:
    """21/12: ambiente lido por cada aparelho do salão (o sensor fica no próprio aparelho, perto do teto)."""
    c = auto_cfg()
    alvo = float(c["alvo"])
    L = [f"🌡️ <b>Temperatura de cada aparelho</b> (alvo {AI._num(alvo)})",
         "<i>🟢 ligado · ⚪ desligado · 🔥 2° ou mais acima do alvo · (ajuste)</i>", ""]
    for area in AUTO_AREAS + [a for a in AI.ORDEM if a not in AUTO_AREAS]:
        us = [u for u in _ordem_unidades(ac) if AI.area(u["nome"]) == area]
        if not us:
            continue
        temps = [u["temp"] for u in us if u.get("temp") is not None]
        media = f" · média {AI._num(sum(temps) / len(temps))}" if temps else ""
        L.append(f"<b>{B.esc(area)}</b>{media}")
        for u in sorted(us, key=lambda x: -(x.get("temp") if x.get("temp") is not None else -99)):
            t = u.get("temp")
            fogo = " 🔥" if t is not None and t >= alvo + 2 else ""
            aj = f" ({AI._num(u['alvo'])})" if u.get("alvo") is not None and u.get("ligado") else ""
            L.append(f"{_ico(u)} {B.esc(u['nome'])}: <b>{AI._num(t) if t is not None else '—'}</b>{aj}{fogo}")
        L.append("")
    return "\n".join(L).rstrip()


def texto_auto(ac, est) -> tuple[str, Kb]:
    c = auto_cfg()
    a = est.get("auto") or {}
    hj = _agora()
    pausado = c.get("pausa_ate") and time.time() < c["pausa_ate"]
    if not c.get("ligado"):
        st = "⛔ desligado"
    elif pausado:
        st = f"⏸️ pausado até {datetime.fromtimestamp(c['pausa_ate'], B.FUSO):%H:%M}"
    elif not auto_janela(hj):
        st = f"🌙 fora do horário (age das {c['abre']} às {_fim_noite(hj)})"
    else:
        st = "✅ funcionando"
    L = [f"<b>🤖 Controle automático {AI._num(c['alvo'])}</b> – {st}",
         f"Ajuste travado em {AI._num(c['alvo'])}. Pela <b>média do ambiente de todos os aparelhos</b> de cada salão: "
         f"com {AI._num(c['alvo'] - c['banda'])} ou menos desliga 1 (o que está ligado há mais tempo); com "
         f"{AI._num(c['alvo'] + c['banda'])} ou mais religa 1 (o que descansou mais); na faixa, troca um pelo outro a "
         f"cada {int(c.get('troca_min', 30))} min para todos girarem. Nunca menos de "
         f"{int(float(c.get('min_ligados', 0.5)) * 100)}% ligados por salão.", ""]
    ativos = bloqueios_ativos()
    for area in AUTO_AREAS:
        us = [u for u in ac["unidades"] if AI.area(u["nome"]) == area]
        temps = [u["temp"] for u in us if u.get("temp") is not None]
        if not us:
            continue
        on = sum(1 for u in us if u.get("ligado"))
        rob = sum(1 for u in us if str(u["id"]) in (a.get("off_robo") or {}))
        bl = " (período desligado)" if any(_bloqueado_agora(u["nome"], ativos) for u in us) else ""
        L.append(f"• <b>{area}</b>: média {AI._num(sum(temps) / len(temps)) if temps else '—'} · {on}/{len(us)} "
                 f"ligados" + (f" · {rob} em rodízio" if rob else "") + bl)
    if a.get("log"):
        L += ["", "<b>Últimas ações</b>"] + [B.esc(x) for x in a["log"][-8:]]
    if pausado:
        kb = [[Bt("▶️ Voltar ao automático agora", callback_data="ac|au|r")]]
    else:
        kb = [[Bt("🔓 Livre por 1 h", callback_data="ac|au|p1"), Bt("🔓 Livre por 3 h", callback_data="ac|au|p3")],
              [Bt("🔓 Livre até fechar hoje", callback_data="ac|au|ph")]]
    kb.append([Bt(("✅ " if abs(float(c["alvo"]) - t) < 0.1 else "") + f"Alvo {AI._num(t)}", callback_data=f"ac|au|t{int(t)}")
               for t in AUTO_ALVOS])
    kb.append([Bt("🌡️ Temperatura de cada aparelho", callback_data="ac|au|tp")])
    kb.append([Bt("⛔ Desligar o automático (de vez)" if c.get("ligado") else "✅ Ligar o automático",
                  callback_data="ac|au|" + ("off" if c.get("ligado") else "on"))])
    kb.append([Bt("🔄 Atualizar", callback_data="ac|au|v"), Bt("☰ Menu do ar", callback_data="ac|menu")])
    return "\n".join(L), Kb(kb)


async def cmd_ac_auto(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    try:
        ac = await asyncio.to_thread(retrato)
    except Exception as e:
        await msg.reply_text(f"Sem dados do ar agora: {e}")
        return
    txt, kb = texto_auto(ac, B.ler(_arq("ac_estado.json"), {}))
    await msg.reply_text(B.limpar_texto(txt), parse_mode=ParseMode.HTML, reply_markup=kb)


# ------------------------------------------------------------------ relatório do dia (privado do gestor)
# 13/12 (pedido do Pedro): quem ligou/desligou, tempo de uso de cada aparelho, média do ambiente dos salões
# e um resumo no fim do dia (23:50), com a planilha detalhada.
REL_HORA = "23:50"
ORIGEM_NOME = {"pre": "Abertura de casa", "partida": "Partida das 11h (turbo)", "auto": "Automático", "horario": "Horários", "bloqueio": "Períodos desligados",
               "teste": "Teste de equipamentos", "turbo": "Turbo (salão todo)", "eco": "Modo econômico", "telegram": "Pessoas pelo Telegram",
               "manual": "Na central / controle remoto"}


def _rel_arq():
    return _arq("ac_rel_dia.json")


def rel_marcar_origem(lst, origem):
    o = B.ler(_arq("ac_rel_origens.json"), {})
    tipo = origem.split(":")[0]
    if origem.startswith("horario:23:30"):
        tipo = "varredura"
    for u in lst:
        o[str(u["id"])] = [tipo, time.time()]
    agora = time.time()
    o = {k: v for k, v in o.items() if agora - v[1] < 3600}
    B.gravar(_arq("ac_rel_origens.json"), o)


def _novo_dia(dia):
    return {"dia": dia, "u": {}, "areas": {}, "mud": {}, "erros": {}, "est": {}, "ult_ts": None}


def rel_tick_dados(ac, est):
    """Chamado a cada leitura (~1 min): acumula tempo ligado, liga/desliga e temperaturas do dia."""
    hj = _agora()
    dia = hj.date().isoformat()
    r = B.ler(_rel_arq(), None) or _novo_dia(dia)
    if r.get("dia") != dia:
        hist = B.ler(_arq("ac_rel_hist.json"), {})
        hist[r["dia"]] = r
        hist = dict(sorted(hist.items())[-31:])
        B.gravar(_arq("ac_rel_hist.json"), hist)
        r = _novo_dia(dia) | {"est": r.get("est", {})}
    agora = time.time()
    dt = agora - r["ult_ts"] if r.get("ult_ts") else 0
    if dt > 300:  # ficou sem leitura (notebook parado etc.): não conta esse buraco
        dt = 0
    origens = B.ler(_arq("ac_rel_origens.json"), {})
    aberto = auto_janela(hj)
    por_area = {}
    for u in ac["unidades"]:
        k, lig = str(u["id"]), bool(u.get("ligado"))
        x = r["u"].setdefault(k, {"nome": u["nome"], "area": AI.area(u["nome"]), "seg": 0, "liga": 0,
                                  "desl": 0, "prim": None, "ult_off": None, "ts": 0, "tn": 0})
        if lig and dt:
            x["seg"] += dt
            if u.get("temp") is not None:
                x["ts"] += u["temp"]
                x["tn"] += 1
        antes = r["est"].get(k)
        if antes is not None and antes != lig:
            o = origens.get(k)
            tipo = o[0] if o and agora - o[1] < 15 * 60 else "manual"
            chave = ("liga" if lig else "desl")
            x[chave] += 1
            r["mud"][tipo] = r["mud"].get(tipo, 0) + 1
            if lig and not x["prim"]:
                x["prim"] = hj.strftime("%H:%M")
            if not lig:
                x["ult_off"] = hj.strftime("%H:%M")
        elif antes is None and lig and not x["prim"]:
            x["prim"] = hj.strftime("%H:%M")
        r["est"][k] = lig
        cod = str(u.get("erro", "0"))
        if cod not in ("0", "") and k + cod not in r["erros"]:
            r["erros"][k + cod] = {"nome": u["nome"], "cod": cod, "desde": hj.strftime("%H:%M")}
        if aberto and u.get("temp") is not None:
            por_area.setdefault(AI.area(u["nome"]), []).append(u["temp"])
    for a, ts in por_area.items():
        m = round(sum(ts) / len(ts) + 1e-9, 1)
        z = r["areas"].setdefault(a, {"s": 0, "n": 0, "min": m, "max": m})
        z["s"] += m
        z["n"] += 1
        z["min"], z["max"] = min(z["min"], m), max(z["max"], m)
    r["ult_ts"] = agora
    B.gravar(_rel_arq(), r)
    return r


def _h(seg):
    m = int(seg // 60)
    return f"{m // 60}h{m % 60:02d}"


def texto_relatorio(r, titulo="Resumo do ar-condicionado") -> str:
    dia = datetime.fromisoformat(r["dia"])
    nomes_dia = ["seg", "ter", "qua", "qui", "sex", "sáb", "dom"]
    us = list(r["u"].values())
    total = sum(x["seg"] for x in us)
    hist = B.ler(_arq("ac_rel_hist.json"), {})
    ant = [sum(x["seg"] for x in h["u"].values()) for d, h in sorted(hist.items())[-7:] if d < r["dia"]]
    L = [f"<b>📊 {titulo} – {nomes_dia[dia.weekday()]} {dia:%d/%m}</b>", "",
         f"⏱️ <b>{total / 3600:.0f} h</b> de aparelho ligado no total"
         + (f" (média dos últimos {len(ant)} dias: {sum(ant) / len(ant) / 3600:.0f} h)" if ant else "")]
    L += ["", "<b>Por área</b> (horas ligado · ambiente médio com a loja aberta, mín–máx)"]
    for a in AI.ORDEM:
        xs = [x for x in us if x["area"] == a]
        if not xs:
            continue
        z = r["areas"].get(a)
        temp = (f" · {AI._num(z['s'] / z['n'])} ({AI._num(z['min'])}–{AI._num(z['max'])})" if z and z["n"] else "")
        usados = sum(1 for x in xs if x["seg"] >= 60)
        L.append(f"• <b>{CURTO_AREA.get(a, a)}</b>: {_h(sum(x['seg'] for x in xs))} · {usados}/{len(xs)} usados{temp}")
    top = sorted(us, key=lambda x: -x["seg"])[:5]
    if top and top[0]["seg"] > 0:
        L += ["", "🔝 <b>Mais tempo ligados</b>: " + ", ".join(f"{B.esc(x['nome'])} {_h(x['seg'])}"
                                                            for x in top if x["seg"] > 0)]
    liga, desl = sum(x["liga"] for x in us), sum(x["desl"] for x in us)
    L += ["", f"🔁 <b>{liga}</b> ligamentos e <b>{desl}</b> desligamentos"]
    if r["mud"]:
        nomes = dict(ORIGEM_NOME, varredura="Varredura das 23:30")
        L.append("   " + " · ".join(f"{nomes.get(k, k)}: {v}" for k, v in
                                    sorted(r["mud"].items(), key=lambda kv: -kv[1])))
    if r["erros"]:
        L += ["", "🔴 <b>Erros no dia</b>: " + ", ".join(f"{B.esc(e['nome'])} ({e['cod']}, desde {e['desde']})"
                                                       for e in r["erros"].values())]
    L += ["", "A planilha tem o detalhe de cada aparelho."]
    return "\n".join(L)


def planilha_relatorio(r) -> bytes:
    import io as _io
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    wb = Workbook()
    ws = wb.active
    ws.title = "Aparelhos"
    cab = ["Aparelho", "Área", "Horas ligado", "Ligou (vezes)", "Desligou (vezes)", "Primeira vez ligado",
           "Último desligamento", "Ambiente médio ligado (°C)"]
    ws.append(cab)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF", name="Arial")
        c.fill = PatternFill("solid", fgColor="1F4E78")
    for x in sorted(r["u"].values(), key=lambda x: (AI.ORDEM.index(x["area"]) if x["area"] in AI.ORDEM else 99,
                                                    x["nome"])):
        ws.append([x["nome"], x["area"], round(x["seg"] / 3600, 2), x["liga"], x["desl"], x["prim"] or "",
                   x["ult_off"] or "", round(x["ts"] / x["tn"], 1) if x["tn"] else None])
    for col, w in zip("ABCDEFGH", (24, 20, 13, 13, 15, 18, 18, 24)):
        ws.column_dimensions[col].width = w
    ws2 = wb.create_sheet("Áreas")
    ws2.append(["Área", "Horas ligado", "Ambiente médio (loja aberta)", "Mínimo", "Máximo"])
    for c in ws2[1]:
        c.font = Font(bold=True, name="Arial")
    for a in AI.ORDEM:
        xs = [x for x in r["u"].values() if x["area"] == a]
        if not xs:
            continue
        z = r["areas"].get(a) or {}
        ws2.append([a, round(sum(x["seg"] for x in xs) / 3600, 2),
                    round(z["s"] / z["n"], 1) if z.get("n") else None,
                    round(z["min"], 1) if z.get("n") else None, round(z["max"], 1) if z.get("n") else None])
    ws2.column_dimensions["A"].width = 22
    ws3 = wb.create_sheet("Quem ligou-desligou")
    ws3.append(["Origem", "Mudanças"])
    for k, v in sorted(r["mud"].items(), key=lambda kv: -kv[1]):
        ws3.append([dict(ORIGEM_NOME, varredura="Varredura das 23:30").get(k, k), v])
    ws3.column_dimensions["A"].width = 32
    buf = _io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


async def enviar_relatorio(bot, r, chat, titulo="Resumo do ar-condicionado", thread=None):
    kw = {"message_thread_id": thread} if thread else {}
    await bot.send_message(chat, B.limpar_texto(texto_relatorio(r, titulo)), parse_mode=ParseMode.HTML, **kw)
    await bot.send_document(chat, io.BytesIO(planilha_relatorio(r)), filename=f"ar_condicionado_{r['dia']}.xlsx",
                            **kw)


async def rel_tick(bot, ac, est):
    r = rel_tick_dados(ac, est)
    hj = _agora()
    if hj.strftime("%H:%M") >= REL_HORA and est.get("rel_enviado") != r["dia"] and B.CFG.get("gestor_chat_id"):
        est["rel_enviado"] = r["dia"]
        try:
            await enviar_relatorio(bot, r, B.CFG["gestor_chat_id"])
        except Exception:
            B.log.exception("AC: relatório do dia falhou")


async def cmd_ac_relatorio(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/ac_relatorio = hoje até agora · /ac_relatorio ontem · /ac_relatorio 12/12"""
    msg = update.effective_message
    if not pode_mandar(update.effective_user.id):
        await msg.reply_text("O relatório do ar é só para o gestor.")
        return
    arg = (context.args[0].lower() if context.args else "")
    hj = _agora().date()
    if arg in ("", "hoje"):
        r, tit = B.ler(_rel_arq(), None), "Ar-condicionado hoje até agora"
    else:
        if arg == "ontem":
            d = hj - timedelta(days=1)
        else:
            try:
                dd, mm = map(int, arg.split("/")[:2])
                d = date(hj.year if mm <= hj.month else hj.year - 1, mm, dd)
            except Exception:
                await msg.reply_text("Use: /ac_relatorio, /ac_relatorio ontem ou /ac_relatorio 12/12")
                return
        r, tit = B.ler(_arq("ac_rel_hist.json"), {}).get(d.isoformat()), "Resumo do ar-condicionado"
    if not r or not r.get("u"):
        await msg.reply_text("Ainda não tenho dados desse dia (o relatório começou a ser montado em 13/12).")
        return
    await enviar_relatorio(context.bot, r, update.effective_chat.id, tit,
                           msg.message_thread_id if msg.is_topic_message else None)


# ------------------------------------------------------------------ painel fixo (botões de todos os aparelhos)
CURTO_AREA = {"Salão Jeri": "Jeri", "Salão Canoa": "Canoa", "Apoio e escritórios": "Apoio"}


def painel(ac, vista: int | None = None) -> tuple[str, Kb, str]:
    """(texto, botões, assinatura). Resumo por área; tocando na área, o painel mostra os aparelhos dela.
    A assinatura muda quando algum aparelho liga/desliga/entra em erro."""
    u = ac["unidades"]
    lig = sum(1 for x in u if x.get("ligado"))
    com_erro = [x for x in u if str(x.get("erro", "0")) not in ("0", "")]
    hora = _agora().strftime("%d/%m %H:%M")
    L = [f"<b>❄️ Painel do ar</b> · {hora}",
         f"🟢 {lig} ligados · ⚪ {len(u) - lig} desligados" + (f" · 🔴 {len(com_erro)} com erro" if com_erro else "")]
    if com_erro:
        L.append("🔴 " + ", ".join(B.esc(x["nome"]) for x in com_erro[:6]))
    linhas = []
    if vista is None:
        L.append("\nToque na área para ver e ligar/desligar os aparelhos.")
        lin = []
        for i, a in enumerate(AI.ORDEM):
            lst = [x for x in u if AI.area(x["nome"]) == a]
            if not lst:
                continue
            on = sum(1 for x in lst if x.get("ligado"))
            err = sum(1 for x in lst if x in com_erro)
            ico = "🔴" if err else ("🟢" if on else "⚪")
            lin.append(Bt(f"{ico} {CURTO_AREA.get(a, a)} {on}/{len(lst)}", callback_data=f"ac|pa|{i}"))
            if len(lin) == 2:
                linhas.append(lin)
                lin = []
        if lin:
            linhas.append(lin)
    else:
        a = AI.ORDEM[vista]
        lst = sorted([x for x in u if AI.area(x["nome"]) == a], key=lambda x: x["nome"])
        on = sum(1 for x in lst if x.get("ligado"))
        L.append(f"\n<b>{B.esc(a)}</b> ({on}/{len(lst)} ligados) · toque no aparelho para ligar ou desligar")
        lin = []
        for x in lst:
            lin.append(Bt(f"{_ico(x)} {x['nome'][:14]}", callback_data=f"ac|u|{x['id']}|pn"))
            if len(lin) == 3:
                linhas.append(lin)
                lin = []
        if lin:
            linhas.append(lin)
        linhas.append([Bt("🟢 Ligar a área", callback_data=f"ac|c|1|a{vista}|pn"),
                       Bt("⚪ Desligar a área", callback_data=f"ac|c|0|a{vista}|pn")])
        linhas.append([Bt("⬅️ Voltar ao resumo", callback_data="ac|pv")])
    linhas.append([Bt("🌡️ Temperatura", callback_data="ac|tm"), Bt("🧪 Testar", callback_data="ac|tt"),
                   Bt("🔄", callback_data="ac|pnr")])
    c = auto_cfg()
    pausa = c.get("pausa_ate") and time.time() < c["pausa_ate"]
    rot = ("🔓 Livre (auto 23° pausado)" if pausa else "🤖 Auto 23° ligado") if c.get("ligado") else "🤖 Auto 23° desligado"
    if livre_ativo():
        L.insert(1, texto_livre())
        rot = "🔓 MODO LIVRE"
    linhas.append([Bt(rot, callback_data="ac|au|v"), _botao_livre()])
    linhas.append([Bt("🔓 Ligar fora do horário", callback_data="ac|lf"), Bt("🚀 Turbo 19°", callback_data="ac|tb")])
    linhas.append([Bt(f"🌿 Econômico {AI._num(ECO_TEMP)}", callback_data="ac|ec")])
    linhas.append([Bt("☰ Menu completo do ar", callback_data="ac|menu")])
    assin = "|".join(f"{x['id']}:{int(bool(x.get('ligado')))}:{x.get('erro', '0')}" for x in sorted(u, key=lambda x: x["id"]))
    return "\n".join(L), Kb(linhas), f"{vista}|{rot}|{assin}"


def _vista_painel(pn) -> int | None:
    """A área aberta no painel volta para o resumo depois de 3 min sem mexer."""
    if pn and pn.get("vista") is not None and time.time() - pn.get("vista_em", 0) < 180:
        return pn["vista"]
    return None


async def painel_tick(bot, ac, est, forcar=False):
    await _painel_um(bot, ac, est, est.get("painel"), "painel", forcar)
    for pn in list(est.get("paineis_extra") or []):  # painéis adicionais (/ac_painel tambem)
        if await _painel_um(bot, ac, est, pn, None, forcar) == "apagado":
            est["paineis_extra"] = [p for p in est.get("paineis_extra") or [] if p is not pn]


async def _painel_um(bot, ac, est, pn, chave, forcar):
    if not pn:
        return
    txt, kb, assin = painel(ac, _vista_painel(pn))
    velho = time.time() - pn.get("em", 0) > 15 * 60
    if not forcar and assin == pn.get("assin") and not velho:
        return
    try:
        await bot.edit_message_text(B.limpar_texto(txt), pn["chat"], pn["msg"], parse_mode=ParseMode.HTML,
                                    reply_markup=kb)
    except Exception as e:
        if "not modified" not in str(e).lower():
            if "not found" in str(e).lower() or "can't be edited" in str(e).lower():
                if chave:
                    est[chave] = None  # apagaram o painel
                return "apagado"
            B.log.warning("AC: não atualizei o painel: %s", e)
    pn.update(assin=assin, em=time.time())


async def cmd_ac_painel(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Cria o painel no tópico/conversa onde o comando foi mandado (e tenta fixar)."""
    msg = update.effective_message
    if not pode_mandar(update.effective_user.id):
        await msg.reply_text("Só o gestor pode criar o painel.")
        return
    try:
        ac = await asyncio.to_thread(retrato)
    except Exception as e:
        await msg.reply_text(f"Sem dados do ar agora: {e}")
        return
    txt, kb, assin = painel(ac)
    if context.args and context.args[0].lower() in ("teste", "ver", "previa", "prévia"):
        # só mostra uma cópia aqui, sem trocar o painel fixado no grupo
        await msg.reply_text(B.limpar_texto(txt), parse_mode=ParseMode.HTML, reply_markup=kb)
        await msg.reply_text("☝️ Prévia do painel. O painel fixado do grupo não mudou (ele se atualiza sozinho).")
        return
    if context.args and context.args[0].lower() in ("tambem", "também", "extra", "mais"):
        # painel ADICIONAL: o principal continua onde está e os dois se atualizam sozinhos
        m = await context.bot.send_message(update.effective_chat.id, B.limpar_texto(txt), parse_mode=ParseMode.HTML,
                                           reply_markup=kb, **({"message_thread_id": msg.message_thread_id}
                                                               if msg.is_topic_message else {}))
        est = B.ler(_arq("ac_estado.json"), {})
        extras = [p for p in (est.get("paineis_extra") or []) if not (
            p.get("chat") == m.chat.id and int(p.get("thread") or 0) == int(msg.message_thread_id or 0))]
        extras.append({"chat": m.chat.id, "msg": m.message_id, "thread": msg.message_thread_id if msg.is_topic_message
                       else 0, "assin": assin, "em": time.time()})
        est["paineis_extra"] = extras
        B.gravar(_arq("ac_estado.json"), est)
        try:
            await context.bot.pin_chat_message(m.chat.id, m.message_id, disable_notification=True)
        except Exception:
            await msg.reply_text("Painel extra criado. Para fixar: toque e segure → Fixar.")
        return
    m = await context.bot.send_message(update.effective_chat.id, B.limpar_texto(txt), parse_mode=ParseMode.HTML,
                                       reply_markup=kb,
                                       **({"message_thread_id": msg.message_thread_id} if msg.is_topic_message else {}))
    est = B.ler(_arq("ac_estado.json"), {})
    est["painel"] = {"chat": m.chat.id, "msg": m.message_id, "assin": assin, "em": time.time()}
    B.gravar(_arq("ac_estado.json"), est)
    try:
        await context.bot.pin_chat_message(m.chat.id, m.message_id, disable_notification=True)
    except Exception:
        await msg.reply_text("Painel criado. Não consegui fixar sozinho (o robô precisa ser administrador com "
                             "permissão de fixar). Fixe manualmente: toque e segure no painel → Fixar.")


# ------------------------------------------------------------------ conferência (12:30 e 18:30)
def conferencias() -> list[str]:
    return B.ler(_arq("ac_conferencias.json"), ["12:30", "18:30"])


def evitar() -> list[str]:
    """Aparelhos que normalmente não deveriam ficar ligados (ex.: WC)."""
    return B.ler(_arq("ac_evitar.json"), [])


def evitar_bate(nome) -> bool:
    return any(_bate(nome, f) for f in evitar())


def texto_conferencia(ac, hora) -> tuple[str, Kb | None]:
    lig = sorted([u for u in ac["unidades"] if u.get("ligado")],
                 key=lambda u: (not evitar_bate(u["nome"]), AI.ORDEM.index(AI.area(u["nome"])), u["nome"]))
    if not lig:
        return f"<b>Conferência do ar – {hora}</b>\nNenhum aparelho ligado ✅", None
    ev = [u for u in lig if evitar_bate(u["nome"])]
    L = [f"<b>Conferência do ar – {hora}</b> 🔎", f"{len(lig)} aparelho(s) ligado(s) agora:"]
    for u in lig:
        L.append(f"• {B.esc(u['nome'])} – ambiente {AI._num(u.get('temp'))}, ajuste {AI._num(u.get('alvo'))}"
                 + (" – <b>não deveria estar ligado</b> ⚠️" if evitar_bate(u["nome"]) else ""))
    L += ["", "Toque para desligar o que não precisa:"]
    linhas, lin = [], []
    for u in lig:
        lin.append(Bt(f"⚪ Desligar {u['nome'][:18]}", callback_data=f"ac|u|{u['id']}|cf"))
        if len(lin) == 2:
            linhas.append(lin)
            lin = []
    if lin:
        linhas.append(lin)
    if ev:
        linhas.append([Bt(f"⚠️ Desligar os que não deveriam ({len(ev)})", callback_data="ac|c|0|ev|cf")])
    linhas.append([Bt(f"⚪ Desligar TODOS ({len(lig)})", callback_data="ac|c|0|all|cf")])
    linhas.append([Bt("☰ Menu do ar", callback_data="ac|menu")])
    return "\n".join(L), Kb(linhas)


async def conferencias_tick(bot, ac, est):
    hj = _agora()
    hoje = hj.date().isoformat()
    feitas = {k: v for k, v in (est.get("conf_feitas") or {}).items() if k.startswith(hoje)}
    for hora in conferencias():
        hh, mm = map(int, hora.split(":"))
        alvo = hj.replace(hour=hh, minute=mm, second=0, microsecond=0)
        k = f"{hoje}|{hora}"
        if k in feitas or not (alvo <= hj < alvo + timedelta(minutes=40)):
            continue
        feitas[k] = True
        txt, kb = texto_conferencia(ac, hora)
        await avisar(bot, txt, reply_markup=kb)
    est["conf_feitas"] = feitas


async def cmd_ac_conferencia(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/ac_conferencia 12:30 18:30 – horários da lista de aparelhos ligados. Sem horário: manda uma agora."""
    msg = update.effective_message
    if not pode_mandar(update.effective_user.id):
        await msg.reply_text("Só o gestor pode mudar isso.")
        return
    import re
    hs = []
    for a in context.args:
        m = re.fullmatch(r"(\d{1,2})[:h](\d{2})", a.lower())
        if m and int(m[1]) < 24 and int(m[2]) < 60:
            hs.append(f"{int(m[1]):02d}:{m[2]}")
    if context.args and B.normalizar(context.args[0]).lower() in ("nenhum", "nenhuma", "desligar"):
        B.gravar(_arq("ac_conferencias.json"), [])
        await msg.reply_text("✅ Conferências desligadas.")
        return
    if hs:
        B.gravar(_arq("ac_conferencias.json"), sorted(set(hs)))
        await msg.reply_text(f"✅ Lista de aparelhos ligados todo dia às {', '.join(sorted(set(hs)))} no tópico do ar.")
        return
    try:
        ac = await asyncio.to_thread(retrato)
    except Exception as e:
        await msg.reply_text(f"Sem dados do ar agora: {e}")
        return
    txt, kb = texto_conferencia(ac, _agora().strftime("%H:%M"))
    await msg.reply_text(B.limpar_texto(txt + f"\n\nHorários automáticos: {', '.join(conferencias()) or 'nenhum'}"
                                        " (mude com /ac_conferencia 12:30 18:30)"),
                         parse_mode=ParseMode.HTML, reply_markup=kb)


async def cmd_ac_evitar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/ac_evitar WC – marca aparelhos que não deveriam ficar ligados (aparecem com ⚠️ na conferência)."""
    msg = update.effective_message
    if not context.args:
        ev = evitar()
        await msg.reply_text("Aparelhos que não deveriam ficar ligados: " + (", ".join(ev) or "nenhum") +
                             "\nPara mudar: /ac_evitar WC DIRETORIA   ·   para limpar: /ac_evitar nenhum")
        return
    if not pode_mandar(update.effective_user.id):
        await msg.reply_text("Só o gestor pode mudar isso.")
        return
    if B.normalizar(context.args[0]).lower() == "nenhum":
        B.gravar(_arq("ac_evitar.json"), [])
        await msg.reply_text("✅ Lista limpa.")
        return
    B.gravar(_arq("ac_evitar.json"), [a.strip(",") for a in context.args])
    await msg.reply_text("✅ Na conferência, estes aparecem como “não deveria estar ligado”: " + " ".join(context.args))


async def cmd_configurar_ac(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if update.effective_chat.type == "private":
        await msg.reply_text("Envie este comando DENTRO do tópico do grupo que vai receber os avisos do ar.")
        return
    if str(update.effective_user.id) != str(B.CFG.get("gestor_chat_id")):
        await msg.reply_text("Só o gestor pode configurar.")
        return
    topico = msg.message_thread_id if msg.is_topic_message else 0
    arg = (context.args[0].lower() if context.args else "")
    extras = [list(x) for x in (B.CFG.get("ac_extras") or [])]
    aqui = [update.effective_chat.id, topico]
    if arg.startswith(("tambem", "também", "adicion")):
        if aqui not in extras:
            extras.append(aqui)
        B.salvar_ajuste(ac_extras=extras)
        await msg.reply_text("✅ Pronto! Neste tópico também dá para operar o ar: /ac (menu), comandos de voz e "
                             "botões. Os avisos automáticos continuam no tópico principal.\n"
                             "Quer o painel fixo aqui também? Mande: /ac_painel tambem\n"
                             "Para tirar daqui: /configurar_ac parar")
        return
    if arg.startswith(("parar", "remov")):
        B.salvar_ajuste(ac_extras=[x for x in extras if x != aqui])
        est = B.ler(_arq("ac_estado.json"), {})
        est["paineis_extra"] = [p for p in (est.get("paineis_extra") or []) if p.get("chat") != aqui[0]
                                or int(p.get("thread") or 0) != int(topico or 0)]
        B.gravar(_arq("ac_estado.json"), est)
        await msg.reply_text("✅ Ok, este tópico não opera mais o ar (o painel extra daqui, se tinha, parou de "
                             "atualizar – pode apagar).")
        return
    B.salvar_ajuste(ac_grupo_chat_id=update.effective_chat.id, ac_topico_id=topico)
    await msg.reply_text("✅ Pronto! Os avisos do ar-condicionado (erros e horários automáticos) vão chegar aqui.\n"
                         "Para também operar o ar em OUTRO tópico, mande lá: /configurar_ac tambem")


def registrar_handlers(app):
    app.add_handler(CommandHandler(["ac", "ar"], cmd_ac))
    app.add_handler(CommandHandler("ac_horario", cmd_ac_horario))
    app.add_handler(CommandHandler(["ac_auto", "ac_automatico"], cmd_ac_auto))
    app.add_handler(CommandHandler(["ac_relatorio", "ac_resumo"], cmd_ac_relatorio))
    app.add_handler(CommandHandler("ac_horarios", cmd_ac_horario))
    app.add_handler(CommandHandler("configurar_ac", cmd_configurar_ac))
    app.add_handler(CommandHandler(["ac_teste_aviso", "ac_testar_aviso"], cmd_ac_teste_aviso))
    app.add_handler(CommandHandler(["ac_conferencia", "ac_ligados"], cmd_ac_conferencia))
    app.add_handler(CommandHandler("ac_evitar", cmd_ac_evitar))
    app.add_handler(CommandHandler("ac_painel", cmd_ac_painel))
    app.add_handler(CommandHandler(["ac_fixar", "ac_menu_fixo"], cmd_ac_fixar))
    app.add_handler(CommandHandler("ac_bloqueios", cmd_ac_bloqueios))
    app.add_handler(CommandHandler("configurar_gerencia", cmd_configurar_gerencia))
    app.add_handler(CommandHandler(["ac_limite", "ac_ajuste", "ac_regras"], cmd_ac_regras))
    app.add_handler(CallbackQueryHandler(botao, pattern=r"^ac\|"))
    app.add_handler(CallbackQueryHandler(botao_horario, pattern=r"^ach\|"))
    if app.job_queue:
        app.job_queue.run_repeating(vigiar, interval=30, first=45, name="ac_vigiar")
