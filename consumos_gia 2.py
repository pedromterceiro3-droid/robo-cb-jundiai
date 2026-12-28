"""Consumos: Leankeep x GIA (25/12, pedido do Pedro).

A GIA pede login com código, então o robô não entra nela: ele lê o PRINT da tela "Acompanhamento Diário" que os
gerentes já postam no grupo de Consumos. Cada linha é conferida pela conta da própria tela (leitura de hoje menos a de
ontem = consumo mostrado); linha que não fecha a conta só vale se uma segunda leitura der igual.
  toda segunda, 10:00  – relatório da semana (segunda a domingo) no privado do gestor, com planilha
  /consumos_semana     – o mesmo relatório na hora (semana passada; com "atual", a semana em andamento)
"""
from __future__ import annotations

import asyncio
import io
import re
from datetime import date, datetime, timedelta

from telegram import InputFile, Update
from telegram.constants import ParseMode
from telegram.ext import CommandHandler, ContextTypes

B = None
C = None  # consumos.py
CAMPOS = {"energia": "Energia (kWh)", "gas_cozinha": "Gás cozinha (m³)", "gas_ar": "Gás ar cond. (m³)", "agua": "Água (m³)"}
TOL = 0.02  # diferença de arredondamento


def fora_da_curva(gia: dict, dias: list) -> list:
    """28/12 (Pedro): o número da GIA é comparado com os DIAS ANTERIORES. Devolve [(dia, medidor, valor, motivo)].
    Mesmos limites da foto do medidor: menor que a leitura anterior, mais de 1,6x o maior ou menos da metade do menor
    consumo diário dos últimos 14 dias. Dia errado não serve de base para o dia seguinte."""
    out = []
    for med in CAMPOS.values():
        serie = [(x, gia[x][med]) for x in sorted(gia) if gia[x].get(med) is not None]
        base, hist = None, []
        for i, (x, v) in enumerate(serie):
            if base is None:
                base = (x, v)
                continue
            n = max((date.fromisoformat(x) - date.fromisoformat(base[0])).days, 1)
            cons = round(v - base[1], 2)
            pd, h, motivo = cons / n, hist[-14:], ""
            if len(h) >= 5:
                un = C.INFO[med][3]
                if cons < 0:
                    motivo = f"é MENOR que a leitura de {date.fromisoformat(base[0]):%d/%m} ({B._fmt_br(base[1])})"
                elif pd > 1.6 * max(h):
                    motivo = f"daria {B._fmt_br(round(pd, 2))} {un} no dia, e o maior dos dias anteriores foi {B._fmt_br(max(h))}"
                elif pd < 0.5 * min(h):
                    motivo = f"daria só {B._fmt_br(round(pd, 2))} {un} no dia, e o menor dos dias anteriores foi {B._fmt_br(min(h))}"
            if motivo:
                # o dia seguinte também "voltou" para perto deste e continua daí? então o errado era a base, não este
                prox = serie[i + 1][1] if i + 1 < len(serie) else None
                if cons < 0 and prox is not None and 0 <= prox - v <= 1.6 * max(h):
                    base = (x, v)
                if x in dias:
                    out.append((x, med, v, motivo))
                continue
            if cons >= 0:
                hist.append(round(pd, 2))
            base = (x, v)
    return sorted(out)
# lançamentos da GIA de 1 a 25/12 (tela do Diário vista em 25/12; a conta de cada linha foi conferida)
SEMENTE = {
    "2026-12-01": (1774298.62, 220856.07, 79108.68, 28213.20),
    "2026-12-02": (1775198.12, 220946.77, 79171.31, 28225.10),
    "2026-12-03": (1776205.42, 221049.26, 79240.08, 28238.50),
    "2026-12-04": (1777103.86, 221157.87, 79288.09, 28249.80),
    "2026-12-05": (1778031.01, 221278.57, 79356.90, 28262.50),
    "2026-12-06": (1778994.42, 221425.50, 79429.50, 28278.90),
    "2026-12-07": (1779913.53, 221535.35, 79490.01, 28295.50),
    "2026-12-08": (1780802.39, 221644.04, 79540.84, 28307.20),
    "2026-12-09": (1781740.17, 221747.66, 79608.31, 28319.20),
    "2026-12-10": (1782663.84, 221836.00, 79758.40, 28330.00),
    "2026-12-11": (1783633.34, 221938.79, 79717.24, 28346.00),
    "2026-12-12": (1784617.75, 222062.40, 79788.02, 28363.60), "2026-12-13": (1785647.99, 222188.62, 79861.84, 28381.90),
    "2026-12-14": (1786606.67, 222301.20, 79930.57, 28400.40), "2026-12-15": (1787541.10, 222400.63, 28411.10, 28411.10),
    "2026-12-16": (1788505.26, 222497.94, 80075.64, 28422.40), "2026-12-17": (1789509.40, 222593.31, 80134.05, 28436.80),
    "2026-12-18": (1790509.52, 222716.07, 80207.87, 28457.20), "2026-12-19": (1791524.57, 222847.27, 80270.53, 28478.10),
    "2026-12-20": (1792498.74, 222983.57, 80343.66, 28497.30), "2026-12-21": (1793539.23, 223089.14, 80414.82, 28512.30),
    "2026-12-22": (1794602.80, 223201.19, 80482.15, 28525.90), "2026-12-23": (1795529.15, 223296.13, 80567.93, 28540.60),
    "2026-12-24": (1796511.64, 223383.17, 80650.79, 28554.20), "2026-12-25": (1797567.09, 223538.94, 80754.72, 28573.40)}

P_TABELA = """Print da tela "Acompanhamento Diário" (consumos) do sistema GIA. Cada linha é um dia. Da esquerda para a direita:
data (ex.: 25/dez); ENERGIA: leitura, consumo (negrito), variação %; GÁS DA COZINHA: leitura, consumo, %;
GÁS DO AR-CONDICIONADO: leitura, consumo, %; ÁGUA: leitura, consumo, %; hora; usuário.
Copie cada linha visível INTEIRA, dígito por dígito, sem corrigir nem completar. Linha cortada: deixe de fora.
Números como texto, no formato da tela (ex.: "1.797.567,09"). Se a imagem não for essa tabela, tabela = false.
JSON: {"tabela": true/false, "linhas": [{"dia": int, "mes": int, "energia": "leitura", "energia_c": "consumo",
"gas_cozinha": "leitura", "gas_cozinha_c": "consumo", "gas_ar": "leitura", "gas_ar_c": "consumo",
"agua": "leitura", "agua_c": "consumo"}]}."""


def setup(m):
    global B, C
    B, C = m, m.CONSUMOS


# ------------------------------------------------------------------ print da GIA
def dados_gia(d) -> dict:
    """{'AAAA-MM-DD': {medidor: valor}}: a semente mais o que foi lido nos prints (o print vale mais)."""
    out = {k: dict(zip(CAMPOS.values(), v)) for k, v in SEMENTE.items()}
    for k, v in (d.get("gia") or {}).items():
        out.setdefault(k, {}).update(v)
    return out


def parece_print(msg) -> bool:
    if re.search(r"\bgia\b|planilha|acompanhamento", B.normalizar(msg.caption or "").lower()):
        return True
    f = msg.photo[-1] if msg.photo else None
    w, a = getattr(f, "width", 0) or 0, getattr(f, "height", 0) or 0
    return bool(a and w > 1.3 * a)


def _n(x):
    t = re.sub(r"[^\d,.\-]", "", str(x if x is not None else ""))
    if not re.fullmatch(r"-?\d{1,3}(\.\d{3})*,\d{2}|-?\d+,\d{2}", t):
        return None
    return B._num_br(t)


def linhas_da_tabela(j, hoje: date) -> dict:
    """{dia: {medidor: (leitura, consumo)}}"""
    out = {}
    for x in (j or {}).get("linhas") or []:
        try:
            dia = date(hoje.year, int(x["mes"]), int(x["dia"]))
            if dia > hoje + timedelta(days=1):  # print de dezembro lido em janeiro
                dia = date(hoje.year - 1, dia.month, dia.day)
        except Exception:
            continue
        for campo, med in CAMPOS.items():
            v = _n(x.get(campo))
            if v is not None:
                out.setdefault(dia.isoformat(), {})[med] = (v, _n(x.get(campo + "_c")))
    return out


def conferir(tab: dict, antes: dict) -> tuple[dict, list]:
    """Separa o que a conta da tela confirma do que precisa de segunda leitura."""
    ok, duvida = {}, []
    for dia in sorted(tab):
        ontem = (date.fromisoformat(dia) - timedelta(days=1)).isoformat()
        amanha = (date.fromisoformat(dia) + timedelta(days=1)).isoformat()
        for med, (v, cons) in tab[dia].items():
            va = (tab.get(ontem) or {}).get(med, (None,))[0]
            va = va if va is not None else (antes.get(ontem) or {}).get(med)
            prox = (tab.get(amanha) or {}).get(med)
            fecha = va is not None and cons is not None and abs(v - va - cons) <= 0.015
            fecha = fecha or (prox is not None and prox[1] is not None and abs(prox[0] - prox[1] - v) <= 0.015)
            if fecha:
                ok.setdefault(dia, {})[med] = v
            else:
                duvida.append((dia, med))
    return ok, duvida


async def ler_print(bot, msg, foto: bytes) -> bool:
    """True = era a tabela da GIA (guardou e respondeu)."""
    hoje = datetime.now(B.FUSO).date()
    j = await B.VISAO.perguntar(foto, P_TABELA, tag="medidor")
    if not j or not j.get("tabela"):
        return False
    tab = linhas_da_tabela(j, hoje)
    if not tab:
        return False
    d = C._ler()
    antes = dados_gia(d)
    ok, duvida = conferir(tab, antes)
    if duvida:
        try:
            j2 = await asyncio.wait_for(B.VISAO.perguntar(
                foto, P_TABELA, tag="medidor2", evitar=(B.VISAO._MODELO_OK or ["flash"])[0]), 75)
        except Exception:
            j2 = None
        t2 = linhas_da_tabela(j2, hoje)
        for dia, med in list(duvida):
            b = (t2.get(dia) or {}).get(med)
            if b and abs(b[0] - tab[dia][med][0]) < 0.005:
                ok.setdefault(dia, {})[med] = tab[dia][med][0]
                duvida.remove((dia, med))
    d = C._ler()
    g = d.setdefault("gia", {})
    for dia, v in ok.items():
        g.setdefault(dia, {}).update(v)
    d["gia"] = dict(sorted(g.items())[-120:])
    C._gravar(d)
    B.log.info("Consumos: print da GIA lido: %s dia(s), %s número(s) em dúvida", len(ok), len(duvida))
    await B.reagir(bot, msg, "👍")
    reg, dif, difs = d.get("reg") or {}, [], []
    ja = d.get("gia_avisado") or []  # o print traz vários dias: a mesma diferença só é avisada uma vez
    for dia in sorted(ok)[-7:]:
        for med, v in ok[dia].items():
            r = (reg.get(dia) or {}).get(med)
            chave = f"{dia}|{med}|{v}|{r['valor'] if r else ''}"
            if med == C.AGUA and r and abs(r["valor"] - v) > TOL and chave not in ja:  # gás e energia: só a curva
                ja.append(chave)
                difs.append({"dia": dia, "med": med, "gia": v, "robo": r["valor"]})
                dif.append(f"• {date.fromisoformat(dia):%d/%m} {_nome(med)}: GIA {B._fmt_br(v)}, robô {B._fmt_br(r['valor'])}")
    fora = []
    for dia, med, v, motivo in fora_da_curva(dados_gia(d), sorted(ok)[-7:]):
        r, chave = (reg.get(dia) or {}).get(med), f"curva|{dia}|{med}|{v}"
        if chave in ja or v != ok[dia].get(med) or (r and abs(r["valor"] - v) <= TOL):
            continue  # já avisado, ou igual à foto do medidor (que passou pela mesma conferência)
        ja.append(chave)
        fora.append(f"• {date.fromisoformat(dia):%d/%m} {_nome(med)}: <b>{B._fmt_br(v)}</b> {motivo}."
                    + (f" Na foto do medidor o robô registrou {B._fmt_br(r['valor'])}." if r else ""))
    if dif or fora:
        d["gia_avisado"] = ja[-60:]
        C._gravar(d)
    L = []
    if fora:
        L += ["🚨 <b>GIA: número fora da curva</b>"] + fora + ["Pode ser erro de digitação. Confiram na foto do medidor e "
                                                             "corrijam na GIA."] + ([""] if dif else [])
    if dif:
        L += ["⚠️ <b>A mesma leitura está diferente na GIA e no robô</b>"] + dif + [
            "Confiram na foto do medidor qual é o certo.", "", "<b>Deseja fazer alguma correção?</b>"]
    if duvida:
        L += ["<i>Não consegui ler com certeza na GIA: " + ", ".join(
            f"{_nome(m)} de {date.fromisoformat(x):%d/%m}" for x, m in duvida[:6]) + ".</i>"]
    if L:
        m = await B.enviar(bot, msg.chat.id, "\n".join(L), reply_to_message_id=msg.message_id,
                           message_thread_id=msg.message_thread_id if msg.is_topic_message else None,
                           reply_markup=B.CONS_CORR.botoes_dif(difs) if difs else None)
        if m is not None and difs:  # também entende quem responde "O correto é 223.538,94"
            B.CONS_CORR.guardar_dif(m.message_id, difs)
    return True


def _nome(med) -> str:
    return C.INFO[med][1].split(" ", 1)[1]


# ------------------------------------------------------------------ relatório
def leankeep(ini: date, fim: date) -> dict:
    """{dia: {medidor: valor}} das leituras baixadas no Leankeep (pelo robô ou pelo app). Roda em thread."""
    import plano_bot
    out = {}
    for a in B.LK.baixadas(ini, fim, B.CFG.get("unidade")):
        tid = a.tarefa_id or a.numero
        for m in B.ag_medidores(a.plano or "", [tid], [B.legivel(a.descricao)]):
            quando = B._dt(a.data or a.realizada)
            v = plano_bot._valor_medicao(B.LK.medicoes(tid))
            if quando:
                out.setdefault(quando.date().isoformat(), {})[m["nome"]] = v
    return out


def comparar(lk: dict, gia: dict, reg: dict, ini: date, fim: date) -> dict:
    dias = [(ini + timedelta(days=i)).isoformat() for i in range((fim - ini).days + 1)]
    vesp = (ini - timedelta(days=1)).isoformat()
    linhas, res = [], {}
    for med in C.ORDEM_GIA:
        r = res[med] = {"iguais": 0, "dif": [], "sem_lk": [], "sem_gia": [], "cai": []}
        ant = {"lk": (lk.get(vesp) or {}).get(med), "gia": (gia.get(vesp) or {}).get(med)}
        for lado in ("lk", "gia"):
            base = lk if lado == "lk" else gia
            vals = [(x, (base.get(x) or {}).get(med)) for x in [vesp] + dias]
            vals = [(x, v) for x, v in vals if v is not None]
            r["cons_" + lado] = round(vals[-1][1] - vals[0][1], 2) if len(vals) > 1 else None
            r["per_" + lado] = (vals[0][0], vals[-1][0]) if len(vals) > 1 else None
        for x in dias:
            a, b = (lk.get(x) or {}).get(med), (gia.get(x) or {}).get(med)
            rob = ((reg.get(x) or {}).get(med) or {}).get("lk")
            if a is None:
                r["sem_lk"].append(x)
            if b is None:
                r["sem_gia"].append(x)
            if a is not None and b is not None:
                if abs(a - b) <= TOL:
                    r["iguais"] += 1
                else:
                    r["dif"].append((x, a, b))
            linhas.append({"dia": x, "med": med, "lk": a, "gia": b, "dif": round(a - b, 2) if None not in (a, b) else None,
                           "cons_lk": round(a - ant["lk"], 2) if None not in (a, ant["lk"]) else None,
                           "cons_gia": round(b - ant["gia"], 2) if None not in (b, ant["gia"]) else None,
                           "por": "" if a is None else "robô" if rob else "app"})
            for lado, v in (("lk", a), ("gia", b)):
                if v is not None and ant[lado] is not None and v < ant[lado]:
                    r["cai"].append((x, "Leankeep" if lado == "lk" else "GIA", v))
            # falhou um dia: o próximo consumo não é de um dia só, então fica em branco
            ant = {"lk": a, "gia": b}
    return {"dias": dias, "linhas": linhas, "res": res}


def _dd(x) -> str:
    return f"{date.fromisoformat(x):%d/%m}"


def texto(c: dict, ini: date, fim: date) -> str:
    n = len(c["dias"])
    L = ["📊 <b>Consumos da semana: Leankeep x GIA</b>", f"{ini:%d/%m} a {fim:%d/%m}", ""]
    for med, r in c["res"].items():
        un = C.INFO[med][3]
        mesmo = r["per_lk"] and r["per_lk"] == r["per_gia"]
        L.append(f"<b>{_nome(med)}</b>: {r['iguais']} de {n} dias iguais")
        if mesmo:
            L.append(f"   consumo: Leankeep {B._fmt_br(r['cons_lk'])} · GIA {B._fmt_br(r['cons_gia'])} {un}")
        else:  # faltam dias diferentes em cada lado: os totais não são comparáveis
            for lado, nome in (("lk", "Leankeep"), ("gia", "GIA")):
                if r["per_" + lado]:
                    p = r["per_" + lado]
                    L.append(f"   {nome}: {B._fmt_br(r['cons_' + lado])} {un} (de {_dd(p[0])} a {_dd(p[1])})")
    dif = [f"• {_dd(x)} {_nome(m)}: Leankeep {B._fmt_br(a)}, GIA {B._fmt_br(b)} (diferença {B._fmt_br(round(a - b, 2))})"
           for m, r in c["res"].items() for x, a, b in r["dif"]]
    cai = [f"• {_dd(x)} {_nome(m)} ({onde}): {B._fmt_br(v)} é menor que o dia anterior"
           for m, r in c["res"].items() for x, onde, v in r["cai"]]
    if dif:
        L += ["", f"<b>Diferenças ({len(dif)})</b>"] + dif[:12] + ([f"• e mais {len(dif) - 12}, na planilha"] if len(dif) > 12 else [])
    if cai:
        L += ["", "<b>Número que não faz sentido</b>"] + cai[:8]
    for k, t in (("sem_lk", "Sem leitura no Leankeep"), ("sem_gia", "Sem lançamento da GIA lido pelo robô")):
        por = {}
        for m, r in c["res"].items():
            for x in r[k]:
                por.setdefault(x, []).append(_nome(m))
        if por:
            L += ["", f"<b>{t}</b>"] + [f"• {_dd(x)}: " + ("todos" if len(v) == len(c["res"]) else ", ".join(v))
                                        for x, v in sorted(por.items())]
            if k == "sem_gia":
                L.append("<i>A GIA vem do print postado no grupo de Consumos. Um print mostrando esses dias resolve.</i>")
    if not dif and not cai and all(r["iguais"] == n for r in c["res"].values()):
        L += ["", "Tudo igual nos dois sistemas."]
    return "\n".join(L)


def planilha(c: dict, ini: date, fim: date) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    wb = Workbook()
    ws = wb.active
    ws.title = "Leankeep x GIA"
    ws.append([f"Consumos {ini:%d/%m/%Y} a {fim:%d/%m/%Y}: Leankeep x GIA"])
    ws["A1"].font = Font(name="Arial", bold=True, size=13)
    ws.append([])
    ws.append(["Medidor", "Dia", "Leitura Leankeep", "Leitura GIA", "Diferença", "Consumo do dia (Leankeep)",
               "Consumo do dia (GIA)", "Registrado no Leankeep por", "Situação"])
    for x in ws[3]:
        x.font = Font(name="Arial", bold=True, color="FFFFFF")
        x.fill = PatternFill("solid", fgColor="4A1C10")
        x.alignment = Alignment(wrap_text=True, vertical="center", horizontal="center")
    for l in c["linhas"]:
        sit = ("falta nos dois" if l["lk"] is None and l["gia"] is None else "falta no Leankeep" if l["lk"] is None
               else "GIA não lida" if l["gia"] is None else "igual" if abs(l["dif"]) <= TOL else "DIFERENTE")
        ws.append([l["med"], date.fromisoformat(l["dia"]), l["lk"], l["gia"], l["dif"], l["cons_lk"], l["cons_gia"],
                   l["por"], sit])
        cor = {"DIFERENTE": "F8CBAD", "igual": None}.get(sit, "FFF2CC")
        for i, x in enumerate(ws[ws.max_row], 1):
            x.font = Font(name="Arial")
            if i == 2:
                x.number_format = "dd/mm/yyyy"
            elif 3 <= i <= 7:
                x.number_format = "#,##0.00"
            if cor and i == 9:
                x.fill = PatternFill("solid", fgColor=cor)
    for col, w in zip("ABCDEFGHI", (20, 12, 18, 18, 12, 18, 18, 18, 18)):
        ws.column_dimensions[col].width = w
    ws.row_dimensions[3].height = 32
    ws.freeze_panes = "C4"
    ws.auto_filter.ref = f"A3:I{ws.max_row}"
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


async def mandar(bot, chat, ini: date, fim: date, topico=None):
    if B.MODO != "leankeep":
        raise RuntimeError("estou sem acesso ao Leankeep agora")
    lk = await asyncio.wait_for(asyncio.to_thread(leankeep, ini - timedelta(days=1), fim), 240)
    d = C._ler()
    c = comparar(lk, dados_gia(d), d.get("reg") or {}, ini, fim)
    await B.enviar(bot, chat, texto(c, ini, fim), message_thread_id=topico)
    await bot.send_document(chat, InputFile(io.BytesIO(planilha(c, ini, fim)), filename=f"consumos_{ini:%d-%m}_a_{fim:%d-%m}.xlsx"),
                            message_thread_id=topico)


async def job(context: ContextTypes.DEFAULT_TYPE):
    """Segunda-feira: a semana passada, de segunda a domingo, no privado do gestor."""
    g = B.CFG.get("gestor_chat_id")
    if not g or not B.CFG.get("cons_chat_id"):
        return
    h = datetime.now(B.FUSO).date()
    seg = h - timedelta(days=h.weekday() + 7)
    try:
        await mandar(context.bot, g, seg, seg + timedelta(days=6))
    except Exception as e:
        B.log.exception("Consumos: relatório da semana falhou")
        await B.enviar(context.bot, g, "⚠️ Não consegui montar o relatório de consumos (Leankeep x GIA): "
                                       f"{B.esc(str(e)[:150] or type(e).__name__)}. Tente /consumos_semana.")


async def cmd_semana(update: Update, context: ContextTypes.DEFAULT_TYPE):
    m = update.effective_message
    if not C._gestor(update.effective_user.id):
        return
    h = datetime.now(B.FUSO).date()
    seg = h - timedelta(days=h.weekday())
    atual = bool(context.args) and context.args[0].lower().startswith("atu")
    ini, fim = (seg, h) if atual else (seg - timedelta(days=7), seg - timedelta(days=1))
    await m.reply_text(f"⏳ Comparando {ini:%d/%m} a {fim:%d/%m} no Leankeep e na GIA…")
    try:
        await mandar(context.bot, m.chat.id, ini, fim, m.message_thread_id if m.is_topic_message else None)
    except Exception as e:
        B.log.exception("Consumos: relatório pedido falhou")
        await m.reply_text(f"⚠️ Não consegui montar o relatório: {str(e)[:150] or type(e).__name__}")


def registrar_handlers(app):
    app.add_handler(CommandHandler("consumos_semana", cmd_semana))
