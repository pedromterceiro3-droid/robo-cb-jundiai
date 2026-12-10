"""/plano_manutencao – monta o Plano de Manutenção (GIA) do mês pelo Telegram (privado do gestor).

1. /plano_manutencao → o robô pede a planilha do Contas a Pagar (.xlsx);
2. escolhe o mês (pelo "Mês Despesado");
3. pergunta só o que não dá para deduzir (ex.: equipamento do contrato da Débora/Helplar);
4. pede o faturamento do mês (responder a mensagem, ou "Pular");
5. devolve a planilha pronta + resumo. Fornecedores novos dá para revisar e gerar de novo.
"""
from __future__ import annotations

import asyncio
import calendar
import io
from datetime import date, datetime, timedelta

from telegram import ForceReply, InlineKeyboardButton as Bt, InlineKeyboardMarkup as Kb, Update
from telegram.constants import ParseMode
from telegram.ext import CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters

import plano_manut as P

B = None
MESES_NOME = ["janeiro", "fevereiro", "março", "abril", "maio", "junho", "julho", "agosto", "setembro",
              "outubro", "novembro", "dezembro"]
OPCOES_PREV = ["Contrato de manutenção preventiva geral da loja",
               "Contrato de manutenção preventiva equipamentos de refrigeração",
               "Contrato de manutenção preventiva de equipamentos de exaustão e insuflamento",
               "Contrato de manutenção preventiva equipamentos a gás em geral",
               "Contrato de manutenção preventiva de proteção da cozinha (saponificante,co2, dampers)",
               "Contrato de manutenção preventiva da central de alarme de incêndio",
               "Ar condicionado", "Outros"]
CURTO = {o: o.replace("Contrato de manutenção preventiva ", "Contrato ") for o in OPCOES_PREV}


def setup(m):
    global B
    B = m


def _arq(n):
    return B.DADOS / n


def est() -> dict:
    return B.ler(_arq("plano_estado.json"), {})


def gravar(d):
    B.gravar(_arq("plano_estado.json"), d)


def memoria() -> dict:
    m = P.memoria_inicial()
    m.update(B.ler(_arq("plano_memoria.json"), {}))
    return m


def gravar_memoria(m):
    B.gravar(_arq("plano_memoria.json"), m)


def _ser(v):
    return {"__d": v.isoformat()} if isinstance(v, datetime) else v


def _des(v):
    return datetime.fromisoformat(v["__d"]) if isinstance(v, dict) and "__d" in v else v


def gestor(uid) -> bool:
    return str(uid) == str(B.CFG.get("gestor_chat_id"))


def brl(v) -> str:
    return f"R$ {v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


# ------------------------------------------------------------------ passo 1: comando e arquivo
async def cmd_plano(update: Update, context: ContextTypes.DEFAULT_TYPE):
    m = update.effective_message
    if update.effective_chat.type != "private" or not gestor(update.effective_user.id):
        await m.reply_text("O plano de manutenção só funciona no meu privado, para o gestor.")
        return
    d = est()
    d["aguardando_arquivo"] = True
    gravar(d)
    linhas = d.get("linhas")
    kb = None
    if linhas:
        ms = sorted({int(r[-1]) for r in linhas if r[-1]})
        kb = Kb([[Bt(f"Usar a planilha que já mandei ({', '.join(MESES_NOME[x - 1] for x in ms[-3:])})",
                     callback_data="pm|usar")]])
    await m.reply_text("📋 <b>Plano de manutenção do mês</b>\nMande aqui a planilha do <b>Contas a Pagar</b> (.xlsx). "
                       "Eu copio as linhas do mês para a BD, classifico e devolvo o plano pronto.",
                       parse_mode=ParseMode.HTML, reply_markup=kb)


async def receber_arquivo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    m = update.effective_message
    doc = m.document
    d = est()
    if not d.get("aguardando_arquivo") or not doc or not gestor(update.effective_user.id):
        return
    if not (doc.file_name or "").lower().endswith((".xlsx", ".xlsm")):
        return
    aviso = await m.reply_text("⏳ Lendo o Contas a Pagar…")
    try:
        f = await context.bot.get_file(doc.file_id)
        bruto = bytes(await f.download_as_bytearray())
        linhas = await asyncio.to_thread(P.ler_contas_a_pagar, bruto)
    except Exception as e:
        if "Contas a Pagar" not in str(e) and "FORNECEDOR" not in str(e):
            B.log.exception("Plano: erro ao ler o contas a pagar")
        await aviso.edit_text(f"Não consegui ler essa planilha: {e}")
        return
    d.update(aguardando_arquivo=False, linhas=[[_ser(v) for v in r] for r in linhas], arquivo=doc.file_name)
    gravar(d)
    await aviso.edit_text(f"✅ Li {len(linhas)} lançamentos de água, gás, energia, manutenção, frete e reinvestimento.")
    await escolher_mes(m)


async def escolher_mes(m):
    d = est()
    ms = sorted({int(r[-1]) for r in d.get("linhas", []) if r[-1]})
    if not ms:
        await m.reply_text("Não achei nenhum mês (coluna Mês Despesado) nessa planilha.")
        return
    linhas = [[Bt(MESES_NOME[x - 1].capitalize(), callback_data=f"pm|m|{x}") for x in ms[-4:]]]
    await m.reply_text("De qual mês é o plano?", reply_markup=Kb(linhas))


# ------------------------------------------------------------------ passo 2/3: mês e perguntas
def _linhas_mes(d, mes):
    return [tuple(_des(v) for v in r) for r in d.get("linhas", []) if r[-1] and int(r[-1]) == mes]


async def iniciar_mes(q, mes):
    d = est()
    lm = _linhas_mes(d, mes)
    mem = memoria()
    cls = [list(P.classificar(r, mem)) for r in lm]
    hoje = datetime.now(B.FUSO)
    ano = hoje.year if mes <= hoje.month else hoje.year - 1
    d.update(mes=mes, ano=ano, classes=cls, faturamento=None, fase="perguntas")
    gravar(d)
    await q.edit_message_text(f"📋 Plano de <b>{MESES_NOME[mes - 1]}/{ano}</b>: {len(lm)} lançamentos.",
                              parse_mode=ParseMode.HTML)
    await proxima_pergunta(q.message)


async def proxima_pergunta(m):
    d = est()
    lm = _linhas_mes(d, d["mes"])
    for i, (r, c) in enumerate(zip(lm, d["classes"])):
        if c[1] == "?":
            linhas = [[Bt(CURTO[o][:60], callback_data=f"pm|q|{i}|{k}")] for k, o in enumerate(OPCOES_PREV)]
            await m.reply_text(
                B.limpar_texto(f"❓ <b>{B.esc(r[2])}</b> – {brl(P._num(r[9]))}\n{B.esc(r[3] or '')}\n\n"
                               "É manutenção preventiva. Qual contrato/equipamento?"),
                parse_mode=ParseMode.HTML, reply_markup=Kb(linhas))
            return
    await pedir_faturamento(m)


async def pedir_faturamento(m):
    d = est()
    d["fase"] = "faturamento"
    r = await m.reply_text(
        f"💰 Qual foi o <b>faturamento de {MESES_NOME[d['mes'] - 1]}</b>? (aba Indiretos, item 1.1.4)\n"
        "<b>Responda esta mensagem</b> com o valor, ex.: 1.957.704,04",
        parse_mode=ParseMode.HTML, reply_markup=ForceReply(selective=True))
    d["msg_fat"] = r.message_id
    gravar(d)
    await m.reply_text("Ou, se preferir preencher depois na planilha:",
                       reply_markup=Kb([[Bt("Pular o faturamento", callback_data="pm|fp")]]))


async def receber_faturamento(update: Update, context: ContextTypes.DEFAULT_TYPE):
    m = update.effective_message
    d = est()
    if d.get("fase") != "faturamento" or not m.reply_to_message or m.reply_to_message.message_id != d.get("msg_fat"):
        return
    txt = (m.text or "").replace("R$", "").strip()
    try:
        v = float(txt.replace(".", "").replace(",", ".")) if "," in txt else float(txt.replace(".", "")
                                                                                     if txt.count(".") > 1 else txt)
    except ValueError:
        await m.reply_text("Não entendi o valor. Responda só com o número, ex.: 1.957.704,04")
        return
    d["faturamento"] = v
    gravar(d)
    await gerar_e_enviar(m, context)


# ------------------------------------------------------------------ consumo pelas leituras do Leankeep
MEDIDORES = [  # (célula na aba Indiretos, palavras do plano no Leankeep, medidor da tabela do robô, unidade)
    ("C31", "LEITURA DA AGUA", "Água (m³)", "m³"),
    ("C60", "LEITURA DA ENERGIA", "Energia (kWh)", "kWh"),
]
CHAVES_VALOR = ("valorMedicao", "valorMedido", "valorMedida", "valor", "medicao", "valorInformado")


def _valor_medicao(campos):
    for c in campos or []:
        if isinstance(c, dict):
            for k in CHAVES_VALOR:
                v = c.get(k)
                if isinstance(v, (int, float)) and v > 1:
                    return float(v)
    return None


def leituras_leankeep(mes: int, ano: int) -> dict:
    """{célula: (consumo, info)} lendo as medições das atividades de leitura baixadas no mês
    (do dia 1 até o dia 1 do mês seguinte). Roda em thread (chamadas ao Leankeep)."""
    ini = date(ano, mes, 1)
    fim = min(date(ano + (mes == 12), mes % 12 + 1, 1), datetime.now(B.FUSO).date())
    dias_mes = calendar.monthrange(ano, mes)[1]
    ativs = B.LK.baixadas(ini, fim, B.CFG.get("unidade"))
    out = {}
    for cel, plano, medidor, un in MEDIDORES:
        lst = []
        for a in ativs:
            if plano not in B.normalizar(a.plano or "").upper():
                continue
            try:
                v = _valor_medicao(B.LK.medicoes(a.tarefa_id or a.numero))
            except Exception as e:
                B.log.warning("Plano: medição da atividade %s falhou: %s", a.numero, e)
                continue
            d = B._dt(a.realizada or a.data)
            if v and d:
                lst.append((d.date(), v))
        ref = None
        u = B.ag_ultima_leitura(medidor)
        if u and u.get("valor"):
            try:
                ref = B._num_br(str(u["valor"])) if isinstance(u["valor"], str) else float(u["valor"])
            except Exception:
                ref = None
        r = P.consumo_por_leituras(lst, dias_mes, ref)
        out[cel] = (r[0], f"{medidor.split(' (')[0]}: {f'{r[0]:,.0f}'.replace(',', '.')} {un} "
                           f"({r[1]} de {len(lst)} leituras, {r[2][0]:%d/%m} a {r[3][0]:%d/%m})") if r else \
            (None, f"{medidor.split(' (')[0]}: não achei leituras suficientes no Leankeep ({len(lst)}) – ficou o valor do mês anterior")
    return out


async def cmd_testar_leituras(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/testar_leituras [mês] – só leitura: mostra o consumo que o plano vai usar."""
    m = update.effective_message
    if not gestor(update.effective_user.id):
        return
    hoje = datetime.now(B.FUSO).date()
    mes = int(context.args[0]) if context.args and context.args[0].isdigit() else (hoje.month - 2) % 12 + 1
    ano = hoje.year if mes <= hoje.month else hoje.year - 1
    aviso = await m.reply_text(f"⏳ Lendo as medições de {MESES_NOME[mes - 1]} no Leankeep…")
    try:
        r = await asyncio.wait_for(asyncio.to_thread(leituras_leankeep, mes, ano), 300)
        txt = "\n".join(i for _, i in r.values())
        if not any(v for v, _ in r.values()):
            ativs = await asyncio.to_thread(B.LK.baixadas, date(ano, mes, 1), date(ano, mes, 3), B.CFG.get("unidade"))
            a = next((x for x in ativs if "LEITURA DA AGUA" in B.normalizar(x.plano or "").upper()), None)
            if a:
                campos = await asyncio.to_thread(B.LK.medicoes, a.tarefa_id or a.numero)
                txt += "\n\nCampos que o Leankeep devolveu: " + B.esc(str(
                    [{k: v for k, v in c.items()} for c in campos][:2])[:900])
        await aviso.edit_text(f"📏 Consumo de {MESES_NOME[mes - 1]}/{ano}\n{txt}")
    except Exception as e:
        await aviso.edit_text(f"Não consegui ler as medições: {e}")


# ------------------------------------------------------------------ passo 4: gerar
async def gerar_e_enviar(m, context):
    d = est()
    lm = _linhas_mes(d, d["mes"])
    classes = [(c[0], c[1]) for c in d["classes"]]
    espera = await m.reply_text("⏳ Lendo as leituras de água e energia no Leankeep e montando o plano…")
    try:
        cons = await asyncio.wait_for(asyncio.to_thread(leituras_leankeep, d["mes"], d["ano"]), 300)
    except Exception as e:
        B.log.warning("Plano: leituras do Leankeep falharam: %s", e)
        cons = {}
    info_cons = [i for _, i in cons.values()] or ["Consumos: não consegui ler o Leankeep – ficaram os do mês anterior"]
    try:
        bruto = await asyncio.to_thread(P.gerar, lm, d["mes"], d["ano"], classes, d.get("faturamento"),
                                        P.MODELO, {c: v for c, (v, _) in cons.items()})
    except Exception as e:
        B.log.exception("Plano: erro ao gerar")
        await m.reply_text(f"Não consegui montar a planilha: {e}")
        return
    # aprende: o que ficou escolhido vale para os próximos meses
    mem = B.ler(_arq("plano_memoria.json"), {})
    for r, c in zip(lm, d["classes"]):
        if c[0] in ("Material de manutenção", "Serviço de manutenção", "Equipamento de manutenção"):
            mem[f"forn|{P.norm(r[2])}"] = [c[0], c[1]]
    gravar_memoria(mem)
    res = P.resumo(lm, classes)
    pp = res["por_plano"]
    nome_mes = MESES_NOME[d["mes"] - 1]
    L = [f"✅ <b>Plano de manutenção – {nome_mes}/{d['ano']}</b>", f"{res['linhas']} lançamentos na BD", ""]
    for cl in P.CLASSES:
        if cl in res["por_classe"]:
            L.append(f"• {cl}: {brl(res['por_classe'][cl])}")
    L += ["", f"Água {brl(pp.get('4.12.1Agua', 0))} · Gás {brl(pp.get('4.12.2Gas', 0))} · "
              f"Energia {brl(pp.get('4.12.3Energia', 0))}",
          f"Faturamento: {brl(d['faturamento']) if d.get('faturamento') is not None else 'NÃO preenchido (item 1.1.4)'}"]
    if res["avisos"]:
        L += ["", "⚠️ Conferir:"] + [f"• {B.esc(a)}" for a in res["avisos"][:10]]
    L += ["", "📏 " + "\n📏 ".join(B.esc(i) for i in info_cons)]
    L += ["", "Abra no Excel e confira as linhas <b>Check</b> (devem dar 0) antes do upload."]
    nome = f"Auxiliar_Plano_de_Manutenção_GIA_JUNDIAI_{nome_mes.upper()}.xlsx"
    novos = [i for i, c in enumerate(d["classes"]) if c[2] == "regra" and lm[i][12] == "4.15.1Manutenção"]
    kb = Kb([[Bt(f"🔎 Revisar {len(novos)} fornecedor(es) novo(s)", callback_data="pm|rv")]]) if novos else None
    try:
        await espera.delete()
    except Exception:
        pass
    await m.reply_document(io.BytesIO(bruto), filename=nome, caption=f"📑 Plano de manutenção – {nome_mes}/{d['ano']}")
    await m.reply_text(B.limpar_texto("\n".join(L))[:4000], parse_mode=ParseMode.HTML, reply_markup=kb)
    d["fase"] = "pronto"
    gravar(d)


def kb_revisao(d, lm):
    linhas = []
    for i, c in enumerate(d["classes"]):
        if c[2] in ("regra", "revisado") and lm[i][12] == "4.15.1Manutenção":
            ab = {"Material de manutenção": "Material", "Serviço de manutenção": "Serviço",
                  "Equipamento de manutenção": "Equipamento"}.get(c[0], c[0][:10])
            linhas.append([Bt(f"{ab} · {lm[i][2][:22]} {brl(P._num(lm[i][9]))}", callback_data=f"pm|rc|{i}")])
    linhas.append([Bt("✅ Gerar de novo", callback_data="pm|g")])
    return Kb(linhas[:40])


# ------------------------------------------------------------------ botões
async def botao(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if not gestor(q.from_user.id):
        await q.answer("Só o gestor.", show_alert=True)
        return
    p = q.data.split("|")
    d = est()
    await q.answer()
    if p[1] == "usar":
        await escolher_mes(q.message)
    elif p[1] == "m":
        await iniciar_mes(q, int(p[2]))
    elif p[1] == "q":
        i, k = int(p[2]), int(p[3])
        escolha = OPCOES_PREV[k]
        d["classes"][i][1] = escolha
        lm = _linhas_mes(d, d["mes"])
        # lembra para o próximo mês (pelo nome do contrato conhecido)
        forn = P.norm(lm[i][2])
        mem = B.ler(_arq("plano_memoria.json"), {})
        for chave, _, _ in P.PREVENTIVAS:
            if chave in forn:
                mem[f"prev|{chave}"] = escolha
        gravar_memoria(mem)
        gravar(d)
        await q.edit_message_text(f"✅ {lm[i][2]}: {escolha}")
        await proxima_pergunta(q.message)
    elif p[1] == "fp":
        d["faturamento"] = None
        gravar(d)
        await q.edit_message_text("Faturamento fica para preencher depois.")
        await gerar_e_enviar(q.message, context)
    elif p[1] == "rv":
        lm = _linhas_mes(d, d["mes"])
        await q.message.reply_text("Toque para trocar a classificação (Material → Serviço → Equipamento):",
                                   reply_markup=kb_revisao(d, lm))
    elif p[1] == "rc":
        i = int(p[2])
        ciclo = ["Material de manutenção", "Serviço de manutenção", "Equipamento de manutenção"]
        atual = d["classes"][i][0]
        d["classes"][i] = [ciclo[(ciclo.index(atual) + 1) % 3] if atual in ciclo else ciclo[0], "N/A", "revisado"]
        gravar(d)
        await q.edit_message_reply_markup(reply_markup=kb_revisao(d, _linhas_mes(d, d["mes"])))
    elif p[1] == "g":
        await q.edit_message_reply_markup(reply_markup=None)
        await gerar_e_enviar(q.message, context)


def registrar_handlers(app):
    app.add_handler(CommandHandler(["plano_manutencao", "plano"], cmd_plano))
    app.add_handler(CommandHandler("testar_leituras", cmd_testar_leituras))
    app.add_handler(CallbackQueryHandler(botao, pattern=r"^pm\|"))
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & filters.Document.ALL, receber_arquivo), group=2)
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & filters.TEXT & filters.REPLY, receber_faturamento),
                    group=3)
