"""Tópico de CONSUMOS (24/12): os gerentes postam a foto do medidor (água, energia, gás da cozinha e gás do ar).

O robô descobre qual é o medidor, lê o número, mostra o consumo e pergunta. Só depois do toque em
"✅ Registrar no Leankeep" ele baixa a atividade de leitura do dia, com o número e a foto.
  /configurar_consumos        – dentro do tópico: liga
  /configurar_consumos teste  – liga sem gravar nada no Leankeep
  /consumos                   – o que já foi registrado hoje e o consumo dos últimos dias
"""
from __future__ import annotations

import asyncio
import re
import time
from datetime import date, datetime, timedelta
from statistics import median

from telegram import ForceReply, Update
from telegram import InlineKeyboardButton as Bt
from telegram import InlineKeyboardMarkup as Kb
from telegram.constants import ParseMode
from telegram.ext import CallbackQueryHandler, CommandHandler, ContextTypes

B = None
MEDS = [  # nome igual ao do config.toml ([[baixa_telegram.leituras]]), rótulo, tipo, unidade
    ("Água (m³)", "💧 Água", "agua", "m³"),
    ("Energia (kWh)", "⚡ Energia", "energia", "kWh"),
    ("Gás cozinha (m³)", "🔥 Gás da cozinha", "gas", "m³"),
    ("Gás ar cond. (m³)", "❄️ Gás do ar-condicionado", "gas", "m³"),
]
INFO = {m[0]: m for m in MEDS}
# histórico da GIA (consumo por dia, 13 a 25/12; 15 e 16/12 do gás do ar ficaram fora: a água foi lançada ali)
HIST_GIA = {
    "Água (m³)": [18.3, 18.5, 10.7, 11.3, 14.4, 20.4, 20.9, 19.2, 15.0, 13.6, 14.7, 13.6, 19.2],
    "Energia (kWh)": [1030.24, 958.68, 934.43, 964.16, 1004.14, 1000.12, 1015.05, 974.17, 1040.49, 1063.57, 926.35,
                      982.49, 1055.45],
    "Gás cozinha (m³)": [126.22, 112.58, 99.43, 97.31, 95.37, 122.76, 131.20, 136.30, 105.57, 112.05, 94.94, 87.04,
                         155.77],
    "Gás ar cond. (m³)": [73.82, 68.73, 58.41, 73.82, 62.66, 73.13, 71.16, 67.33, 85.78, 82.86, 103.93]}
# última leitura na GIA (25/12): ponto de partida, se o robô não tiver nada mais novo
GIA_DIA = "2026-12-25"
GIA = {"Água (m³)": 28573.40, "Energia (kWh)": 1797567.09, "Gás cozinha (m³)": 223538.94, "Gás ar cond. (m³)": 80754.72}
ORDEM_GIA = ["Energia (kWh)", "Gás cozinha (m³)", "Gás ar cond. (m³)", "Água (m³)"]  # ordem das colunas da GIA
DIA_TABELA = "2026-11-27"  # data da tabela em [baixa_telegram.leitura_inicial]
AGUA = "Água (m³)"
ESPERA_ALBUM = 4             # segundos para chegarem todas as fotos do álbum antes de decidir
ABERTURA_ATE = 11            # foto da água depois desta hora já tem consumo do dia: não serve para comparar a noite
_FILA = asyncio.Lock()       # uma foto por vez (o plano grátis do Gemini limita por minuto)
_GRAVANDO = asyncio.Lock()   # uma baixa por vez (dois toques não registram em dobro)
_LK_LIDO: dict = {}


def setup(m):
    global B
    B = m


def _arq():
    return B.DADOS / "consumos.json"


def _ler():
    return B.ler(_arq(), {})


def _gravar(d):
    d["cartoes"] = dict(list((d.get("cartoes") or {}).items())[-40:])
    d["pedidos"] = dict(list((d.get("pedidos") or {}).items())[-40:])
    d["reg"] = dict(sorted((d.get("reg") or {}).items())[-120:])
    B.gravar(_arq(), d)


def no_topico(msg) -> bool:
    c = B.CFG.get("cons_chat_id")
    top = msg.message_thread_id if msg.is_topic_message else 0
    return bool(c) and msg.chat.id == int(c) and int(B.CFG.get("cons_topico_id") or 0) == int(top or 0)


def _gestor(uid) -> bool:
    return str(uid) == str(B.CFG.get("gestor_chat_id"))


# ------------------------------------------------------------------ leitura anterior
def anterior(med):
    """(valor, data 'AAAA-MM-DD' ou '') da última leitura conhecida."""
    u = B.ag_ultima_leitura(med)
    if med in GIA and str((u or {}).get("em") or "")[:10] < GIA_DIA:
        return GIA[med], GIA_DIA
    if not u or u.get("valor") is None:
        return None, ""
    v = u["valor"]
    return (B._num_br(v) if isinstance(v, str) else float(v)), str(u.get("em") or DIA_TABELA)[:10]


def _atualizar_do_leankeep():
    """Quem baixou direto no app também conta: busca no Leankeep as leituras dos últimos 3 dias (1x a cada 3 h)."""
    if B.MODO != "leankeep" or time.time() - _LK_LIDO.get("em", 0) < 3 * 3600:
        return
    _LK_LIDO["em"] = time.time()
    h = datetime.now(B.FUSO).date()
    if all(anterior(m)[1] >= (h - timedelta(days=1)).isoformat() for m in INFO):
        return
    import plano_bot
    achou = {}
    for a in B.LK.baixadas(h - timedelta(days=3), h, B.CFG.get("unidade")):
        tid = a.tarefa_id or a.numero
        for m in B.ag_medidores(a.plano or "", [tid], [B.legivel(a.descricao)]):
            v = plano_bot._valor_medicao(B.LK.medicoes(tid))
            quando = B._dt(a.realizada or a.data)
            if v and quando:
                achou.setdefault(m["nome"], []).append((quando, v))
    d = B.ler(B.ARQ_AG, {})
    for med, lst in achou.items():
        quando, v = max(lst, key=lambda x: x[0])
        ant, dia = anterior(med)
        # número digitado errado no app (vírgula fora do lugar) não vira referência
        if ant is not None and not (ant <= v <= ant + max(ant * 0.2, 5000)):
            continue
        if quando.date().isoformat() > dia:
            d.setdefault("leituras", {})[med] = {"valor": v, "texto": B._fmt_br(v), "quem": "Leankeep",
                                                 "em": quando.strftime("%Y-%m-%dT%H:%M")}
    B.gravar(B.ARQ_AG, d)


# ------------------------------------------------------------------ água: fechamento x abertura
def _quando(c) -> datetime:
    """Hora em que a FOTO foi postada (não a do toque no botão)."""
    try:
        return datetime.fromisoformat(c["quando"])
    except Exception:
        return datetime.now(B.FUSO)


def fechamento(c) -> bool:
    """24/12 (Pedro): até umas 6h a foto da água é do fechamento; de 6h30 em diante é da abertura."""
    if c.get("med") != AGUA:
        return False
    if c.get("turno"):
        return c["turno"] == "fech"
    h = _quando(c)
    m = h.hour * 60 + h.minute
    return m < 6 * 60 + 15 or m >= 20 * 60


def _dia_fech(c) -> str:
    """O fechamento de madrugada é do dia anterior."""
    h = _quando(c)
    return (h.date() - timedelta(days=1 if h.hour < 15 else 0)).isoformat()


def _noite(d, c):
    """Consumo de água com a loja fechada: abertura de hoje menos o fechamento de ontem."""
    if _quando(c).hour >= ABERTURA_ATE:
        return None
    f = (d.get("fech") or {}).get((_quando(c).date() - timedelta(days=1)).isoformat())
    return round(c["valor"] - f["valor"], 2) if f and c.get("valor") is not None else None


def _noite_dia(d, dia: date):
    """(diferença, leitura do fechamento, leitura da abertura) da noite que terminou em `dia`; None = falta uma delas."""
    f = (d.get("fech") or {}).get((dia - timedelta(days=1)).isoformat())
    a = (d.get("abre") or {}).get(dia.isoformat())
    return (round(a["valor"] - f["valor"], 2), f, a) if f and a else None


async def alertar_noite(bot, dia: date):
    """25/12 (Pedro): QUALQUER diferença da água entre o fechamento e a abertura vira alerta no grupo e no privado.
    Roda quando qualquer uma das duas é confirmada, então vale também se o fechamento for confirmado só de manhã."""
    d = _ler()
    r = _noite_dia(d, dia)
    if not r:
        return
    n, f, a = r
    antes = (d.get("noite") or {}).get(dia.isoformat())
    if antes == n or (antes is None and n == 0):
        if antes is None:
            d.setdefault("noite", {})[dia.isoformat()] = n
            _gravar(d)
        return
    ont = dia - timedelta(days=1)
    det = (f"Fechamento ({ont:%d/%m}, foto das {f['hora']}): <b>{B._fmt_br(f['valor'])}</b>\n"
           f"Abertura ({dia:%d/%m}, foto das {a['hora']}): <b>{B._fmt_br(a['valor'])}</b>")
    if n > 0:
        txt = (f"🚨 <b>ALERTA: a água correu com a loja fechada</b>\n\n{det}\n"
               f"Diferença: <b>{B._fmt_br(n)} m³</b> ({f'{round(n * 1000):,}'.replace(',', '.')} litros)"
               + "\n\n<b>Possível vazamento.</b> Verifiquem agora: torneiras, descargas, bebedouros, máquinas de gelo e de "
                 "lavar, boias das caixas d'água.\n<i>Se alguém usou água depois da foto do fechamento ou antes da foto "
                 "da abertura, respondam aqui.</i>")
    elif n < 0:
        txt = (f"⚠️ <b>Água: a abertura está MENOR que o fechamento</b>\n\n{det}\n\nO medidor não volta: uma das duas "
               "leituras está errada, e assim não dá para saber se há vazamento. Confiram as fotos.")
    else:
        txt = f"✅ <b>Água: leitura corrigida</b>\n\n{det}\n\nSem diferença com a loja fechada. Podem desconsiderar o alerta."
    ok = 0
    for chat, top in ((B.CFG.get("cons_chat_id"), int(B.CFG.get("cons_topico_id") or 0) or None),
                      (B.CFG.get("gestor_chat_id"), None)):
        if chat:
            try:
                ok += await B.enviar(bot, chat, txt, message_thread_id=top) is not None
            except Exception as e:
                B.log.warning("Consumos: alerta da água não saiu para um dos chats: %s", str(e)[:120])
    if ok:
        d = _ler()
        d.setdefault("noite", {})[dia.isoformat()] = n
        d["noite"] = dict(sorted(d["noite"].items())[-120:])
        _gravar(d)


async def job_noite(context):
    """10:30: se a comparação da noite não pôde ser feita, avisa o gestor (sem alerta não quer dizer sem vazamento)."""
    g, dia = B.CFG.get("gestor_chat_id"), datetime.now(B.FUSO).date()
    d = _ler()
    if not g or not B.CFG.get("cons_chat_id") or B.CFG.get("cons_teste") or _noite_dia(d, dia):
        return
    ont = dia - timedelta(days=1)
    falta = ([f"a leitura do fechamento de {ont:%d/%m}"] if not (d.get("fech") or {}).get(ont.isoformat()) else []) + (
        [f"a leitura da abertura de {dia:%d/%m}"] if not (d.get("abre") or {}).get(dia.isoformat()) else [])
    L = ["💧 <b>Não consegui verificar vazamento de água nesta noite.</b>", "", "Falta " + " e ".join(falta) + "."]
    for c in (d.get("cartoes") or {}).values():
        if c.get("med") == AGUA and c.get("valor") is not None and (
                _dia_fech(c) == ont.isoformat() if fechamento(c) else _quando(c).date() == dia):
            L.append(f"Há uma foto do {'fechamento' if fechamento(c) else 'dia'} lida como {B._fmt_br(c['valor'])}, mas "
                     "ninguém confirmou o número no grupo.")
    await B.enviar(context.bot, g, "\n".join(L))


def _historico(d, med) -> list[float]:
    """Consumo por dia dos últimos registros (o do robô e, enquanto for pouco, o da GIA)."""
    h = datetime.now(B.FUSO).date().isoformat()
    robo = [r[med]["por_dia"] for k, r in sorted((d.get("reg") or {}).items())
            if h > k > GIA_DIA and med in r and r[med].get("por_dia")]
    return (HIST_GIA.get(med, []) + robo)[-14:]


def exemplo(med) -> str:
    """26/12 (Pedro): o exemplo tem o formato do PRÓPRIO medidor (a última leitura dele)."""
    v = anterior(med)[0] if med in INFO else None
    return B._fmt_br(v) if v is not None else "28.573,40"


def ler_numero(txt: str):
    """Aceita 1.798.478,81 · 1798478,81 · 28.585,0 (o hidrômetro só tem 1 casa). Sem vírgula, não adivinha."""
    t = re.sub(r"\s|m³|m3|kwh", "", txt or "", flags=re.I)
    return B._num_br(t) if re.fullmatch(r"(?:\d{1,3}(?:\.\d{3})+|\d+),\d{1,2}", t) else None


def _na_gia(d, med, normal):
    """(dia, valor) do último lançamento da GIA que o robô conhece. Lançamento absurdo não serve de referência."""
    g = B.CONS_GIA.dados_gia(d)
    ant, desde = anterior(med)
    hoje = datetime.now(B.FUSO).date().isoformat()
    for dia in sorted((x for x in g if x <= hoje), reverse=True)[:7]:
        v = g[dia].get(med)
        if v is None:
            continue
        folga = 3 * (normal or 0) * (abs((date.fromisoformat(dia) - date.fromisoformat(desde)).days) + 1 if desde else 7)
        if ant is None or abs(v - ant) <= max(folga, 1):
            return dia, v
    return None, None


def avaliar(d, med, valor) -> dict:
    """Compara com o que já está no Leankeep, na GIA e com os últimos 14 dias.
    nivel: ok | atencao (pede 2º toque) | grave (incoerente: ninguém registra, só depois de liberado pelo gestor)."""
    ant, desde = anterior(med)
    if ant is None or valor is None:
        return {"nivel": "ok", "txt": ""}
    hoje = datetime.now(B.FUSO).date()
    cons = round(valor - ant, 2)
    dias = max((hoje - date.fromisoformat(desde)).days, 0) if desde else 1
    hist = _historico(d, med)
    normal = median(hist) if hist else None
    un = INFO[med][3]
    r = {"cons": cons, "dias": dias, "por_dia": round(cons / max(dias, 1), 2), "normal": normal, "nivel": "ok", "txt": ""}
    # o número é de OUTRO medidor? (em 15/12 a água foi lançada no gás do ar)
    for m in INFO:
        a = anterior(m)[0]
        if m != med and a and 0 <= valor - a <= a * 0.003 and not 0 <= cons <= ant * 0.02:
            return dict(r, nivel="grave", txt=f"parece ser do medidor de {INFO[m][1].split(' ', 1)[1]}")
    if cons < 0:
        return dict(r, nivel="grave", txt=f"é MENOR que a última leitura registrada ({B._fmt_br(ant)}"
                                          + (f", de {date.fromisoformat(desde):%d/%m})" if desde else ")"))
    gd, gv = _na_gia(d, med, normal)
    if gv is not None and gd < hoje.isoformat() and valor < gv - 0.05:
        return dict(r, nivel="grave", txt=f"é MENOR que o lançado na GIA em {date.fromisoformat(gd):%d/%m} ({B._fmt_br(gv)})")
    if normal and cons > 1.6 * max(hist) * max(dias, 1):
        return dict(r, nivel="grave", txt=f"daria {B._fmt_br(r['por_dia'])} {un} por dia, e o maior dos últimos 14 dias foi "
                                          f"{B._fmt_br(max(hist))}")
    if normal and dias and r["por_dia"] < 0.5 * min(hist):
        return dict(r, nivel="grave", txt=f"daria só {B._fmt_br(r['por_dia'])} {un} por dia, e o menor dos últimos 14 dias foi "
                                          f"{B._fmt_br(min(hist))}")
    if gv is not None and gd == hoje.isoformat() and dias and med == AGUA and abs(valor - gv) > 0.05:
        return dict(r, nivel="atencao", txt=f"diferente do lançado hoje na GIA ({B._fmt_br(gv)})")
    if normal and dias and (r["por_dia"] > 1.25 * max(hist) or r["por_dia"] < 0.75 * min(hist)):
        return dict(r, nivel="atencao", txt=("acima" if r["por_dia"] > normal else "abaixo") + " dos últimos 14 dias")
    return r


def _avaliar_cartao(d, c) -> dict:
    """Fechamento confirmado só de manhã, depois da abertura: é normal ser menor ou igual à última leitura."""
    ant, dia = anterior(c["med"])
    if fechamento(c) and ant is not None and dia > _dia_fech(c) and c.get("valor") is not None and 0 <= ant - c["valor"] <= 60:
        return {"nivel": "ok", "txt": ""}
    av = avaliar(d, c["med"], c["valor"])
    if av["nivel"] != "grave" and c["med"] == AGUA and not fechamento(c):
        n = _noite(d, c)
        if n is not None and n < 0:  # o medidor não volta
            f = d["fech"][(_quando(c).date() - timedelta(days=1)).isoformat()]
            av = dict(av, nivel="grave", txt=f"é MENOR que o fechamento de ontem ({B._fmt_br(f['valor'])})")
    return av


def bloqueio(d, c) -> str:
    """Motivo da trava, ou "" se pode registrar. O gestor libera UM número específico, não o cartão."""
    if not c.get("med") or c.get("valor") is None:
        return ""
    av = _avaliar_cartao(d, c)
    return av["txt"] if av["nivel"] == "grave" and c.get("liberado") != c["valor"] else ""


async def alertar_incoerente(bot, mid):
    """Alguém DIGITOU um número incoerente: não registra e alerta no grupo e no privado (uma vez por número)."""
    d = _ler()
    c = (d.get("cartoes") or {}).get(str(mid))
    motivo = bloqueio(d, c) if c else ""
    if not motivo or c.get("alertado") == c["valor"]:
        return
    c["alertado"] = c["valor"]
    _gravar(d)
    med, quem = INFO[c["med"]][1], B.esc(c.get("por") or "alguém")
    corpo = (f"{med}: <b>{B._fmt_br(c['valor'])}</b> {INFO[c['med']][3]} ({'lido na foto ' + str(c['iguais']) + ' vezes' if c.get('firme') and not c.get('digitado') else 'digitado por ' + quem})\n"
             f"Motivo: {motivo}.")
    await B.enviar(bot, c["chat"], f"🚨 <b>LEITURA NÃO REGISTRADA</b>\n\n{corpo}\n\nConfiram no medidor e corrijam em 🔢. "
                   "Se o número estiver certo mesmo, só o gestor libera.", reply_to_message_id=int(mid),
                   message_thread_id=c.get("top"))
    if B.CFG.get("gestor_chat_id"):
        v = round(c["valor"] * 100)
        await B.enviar(bot, B.CFG["gestor_chat_id"], f"🚨 <b>Consumos: leitura incoerente, não registrei</b>\n\n{corpo}\n\n"
                       "Só libere se tiver visto a foto do medidor.", reply_markup=Kb([
                           [Bt("🔓 Está certo, liberar este número", callback_data=f"cs|L|{mid}|{v}")],
                           [Bt("⛔ Manter bloqueado", callback_data=f"cs|K|{mid}|{v}")]]))


# ------------------------------------------------------------------ que medidor é
def _pela_legenda(txt):
    t = f" {B.normalizar(txt or '').lower()} "
    if re.search(r"\bcozinha\b", t):
        return "Gás cozinha (m³)"
    if re.search(r"\bar\b|\bac\b|condicionado|climatiz", t):
        return "Gás ar cond. (m³)"
    if re.search(r"\bagua\b|hidrometro", t):
        return "Água (m³)"
    if re.search(r"\benergia\b|\bluz\b|\benel\b|\bcpfl\b", t):
        return "Energia (kWh)"
    return None


def identificar(j: dict | None, legenda: str):
    """(medidor ou None, valor ou None). Os dois gases são parecidos: decide pelo número (perto da última leitura)."""
    med = _pela_legenda(legenda)
    m = re.search(r"\d{1,3}(?:\.\d{3})*,\d{2}\b", legenda or "")
    digitado = B._num_br(m.group(0)) if m else None
    lido = j if j and j.get("legivel") and j.get("tipo") != "outro" else None
    if not med and j:
        cands = [x[0] for x in MEDS if x[2] == j.get("tipo")]
        if j.get("tipo") == "gas" and j.get("local") in ("cozinha", "ar"):  # etiqueta/marca do medidor
            med = cands[0] if j["local"] == "cozinha" else cands[1]
        elif len(cands) == 1:
            med = cands[0]
        elif cands:
            boas = []
            for c in cands:
                ant = anterior(c)[0]
                if digitado is not None:
                    r = {"consumo": digitado - ant, "confere": 0 <= digitado - ant <= max(ant * .2, 5000)} if ant else None
                else:
                    r = B.VISAO.casar_leitura(lido, ant) if lido and ant is not None else None
                if r and r.get("consumo") is not None and 0 <= r["consumo"] <= max((ant or 0) * .2, 5000):
                    boas.append(c)
            med = boas[0] if len(boas) == 1 else None
    if digitado is not None:
        return med, digitado
    if not med or not lido:
        return med, None
    r = B.VISAO.casar_leitura(lido, anterior(med)[0])
    return med, (r or {}).get("valor")


# ------------------------------------------------------------------ cartão
def _texto(d, c) -> str:
    teste = "🧪 <b>TESTE</b> <i>(nada é gravado no Leankeep)</i>\n" if B.CFG.get("cons_teste") else ""
    med = c.get("med")
    if not med:
        return teste + "📏 <b>De qual medidor é esta foto?</b>"
    L = [INFO[med][1] + ((" · fechamento" if fechamento(c) else " · abertura") if med == AGUA else "")]
    if c.get("valor") is None:
        L.append(f"⚠️ O painel está mostrando <b>{B.esc(c['tela'])}</b>, e a leitura é em <b>kWh</b>. "
                 "Mude para kWh e mande outra foto." if c.get("tela") else
                 (f"Li a foto {len(c['lidos'])} vezes e os números não bateram ("
                  + ", ".join(B._fmt_br(x) for x in dict.fromkeys(c["lidos"])) + "). <b>Não vou chutar.</b> Toque em 🔢 e digite, "
                  "ou mande outra foto mais de perto e sem reflexo.") if len(c.get("lidos") or []) > 1 else
                 "Não consegui ler o número com certeza. Toque em 🔢 e digite, ou mande outra foto mais de perto.")
    else:
        L.append(f"Leitura: <b>{B._fmt_br(c['valor'])}</b> {INFO[med][3]}")
        ant, dia = anterior(med)
        if ant is not None:
            cons = round(c["valor"] - ant, 2)
            quando = f"{date.fromisoformat(dia):%d/%m}" if dia else "tabela inicial"
            L.append(f"Consumo: <b>{B._fmt_br(cons)}</b> {INFO[med][3]} (desde {quando}: {B._fmt_br(ant)})")
            av = _avaliar_cartao(d, c)
            if av.get("normal") and av.get("dias", 0) >= 1:
                L.append(f"Por dia: <b>{B._fmt_br(av['por_dia'])}</b> (normal: {B._fmt_br(av['normal'])})")
            if av["txt"]:
                L.append(("🔓 <b>Liberado pelo gestor:</b> " if c.get("liberado") == c["valor"] else "🚨 <b>Não vou registrar:</b> o número ")
                         + av["txt"] + "." if av["nivel"] == "grave" else "⚠️ <b>Confira:</b> " + av["txt"] + ".")
        if c.get("digitado"):
            L.append("✍️ Número digitado.")
        elif c.get("firme"):
            L.append(f"🔎 Li a foto {len(c['lidos'])} vezes e o número se repetiu {c['iguais']}. Pode ser consumo fora do normal "
                     "de verdade: vejam se há vazamento ou algo ligado.")
        elif c.get("iguais", 0) >= 2:
            L.append(f"🔎 Li a foto {len(c['lidos'])} vezes: {c['iguais']} leituras iguais.")
        else:
            L.append("🔎 Só consegui ler a foto uma vez: confira os números.")
        if med == AGUA and not fechamento(c):
            n = _noite(d, c)
            if n is not None:
                L.append(f"Com a loja fechada: <b>{B._fmt_br(n)}</b> m³"
                         + (" 🚨 <b>possível vazamento</b>" if n > 0 else
                            " ⚠️ <b>menor que o fechamento: confira</b>" if n < 0 else ""))
        ja = (d.get("fech") or {}).get(_dia_fech(c)) if fechamento(c) else (d.get("reg") or {}).get(datetime.now(B.FUSO).date().isoformat(), {}).get(med)
        if ja:
            L.append(f"ℹ️ Já registrada às {ja['hora']}: {B._fmt_br(ja['valor'])}.")
        L += ["", "Confiram no medidor e digitem o número certo em 🔢." if bloqueio(d, c) else
              "O número está igual ao do medidor?"]
    return teste + "\n".join([f"<b>{L[0]}</b>"] + L[1:])


def _kb(c, mid):
    if not c.get("med"):
        return _kb_meds(mid, voltar=False)
    ls = []
    if c.get("valor") is not None and not bloqueio(_ler(), c):
        ls.append([Bt("✅ Confirmar fechamento" if fechamento(c) else "✅ Registrar no Leankeep", callback_data=f"cs|r|{mid}")])
    if c["med"] == AGUA:
        ls.append([Bt("☀️ É da abertura" if fechamento(c) else "🌙 É do fechamento", callback_data=f"cs|t|{mid}")])
    ls.append([Bt("🔢 Corrigir número" if c.get("valor") is not None else "🔢 Digitar número", callback_data=f"cs|n|{mid}"),
               Bt("🔄 É outro medidor", callback_data=f"cs|m|{mid}")])
    ls.append([Bt("✖️ Ignorar esta foto", callback_data=f"cs|x|{mid}")])
    return Kb(ls)


def _kb_meds(mid, voltar=True):
    ls = [[Bt(m[1], callback_data=f"cs|M|{mid}|{i}")] for i, m in enumerate(MEDS)]
    ls.append([Bt("⬅️ Voltar", callback_data=f"cs|v|{mid}")] if voltar
              else [Bt("✖️ Não é medidor", callback_data=f"cs|x|{mid}")])
    return Kb(ls)


async def _redesenhar(bot, d, mid):
    c = d["cartoes"][str(mid)]
    try:
        await bot.edit_message_text(B.limpar_texto(_texto(d, c)), chat_id=c["chat"], message_id=int(mid),
                                    parse_mode=ParseMode.HTML, reply_markup=_kb(c, mid))
    except Exception as e:
        B.log.info("Consumos: cartão não atualizado: %s", str(e)[:120])


# ------------------------------------------------------------------ mensagens do tópico
async def on_mensagem(update: Update, context) -> bool:
    msg = update.effective_message
    # 24/12: comando COPIADO com letra de código chega como texto comum e o Telegram não o trata como comando
    cmd = re.match(r"/(configurar_consumos|consumos_semana|consumos|corrigir)(?:@\w+)?\b\s*(.*)", (msg.text or "").strip(), re.S) if msg else None
    if cmd:
        context.args = cmd.group(2).split()
        await {"configurar_consumos": cmd_configurar, "consumos_semana": B.CONS_GIA.cmd_semana, "corrigir": B.CONS_CORR.cmd}.get(
            cmd.group(1), cmd_consumos)(update, context)
        return True
    if not msg or not no_topico(msg):
        return False
    alvo = str(msg.reply_to_message.message_id) if msg.reply_to_message else None
    ehfoto = bool(msg.photo) or bool(msg.document and (msg.document.mime_type or "").startswith("image/"))
    if ehfoto:
        ag = B.ler(B.ARQ_AG, {})
        if alvo and (alvo in (ag.get("pend") or {}) or alvo in (ag.get("pedidos") or {})):
            return False  # é a foto de um "Baixar no Leankeep" comum
        asyncio.create_task(_foto(context.bot, msg))
        return True
    if msg.text and alvo:
        return await B.CONS_CORR.on_texto(context.bot, msg, alvo) or await B.PRESSAO.on_texto(context.bot, msg, alvo) or await _numero(context.bot, msg, alvo)
    return False


# (o que evitar, tag, preparo da foto): modelos e imagens diferentes, para uma leitura não repetir o erro da outra
_TENTATIVAS = [("", "medidor", 0), ("OUTRO", "medidor2", 0), ("lite", "medidor", 1), ("flash", "medidor2", 1), ("lite", "medidor", 2)]


# 27/12 (Pedro): as fotos do QGBT (tensão, corrente, fator de potência) são do mesmo painel da energia, mas a equipe
# lança à mão. O robô não registra nem comenta.
_QGBT = re.compile(r"\b(QGBT|FASES?|TENSAO|TENSOES|CORRENTES?|FATOR DE POTENCIA)\b")
ENERGIA = "Energia (kWh)"
_ALBUNS: dict = {}  # álbum -> True se alguma legenda ou foto dele é do QGBT


def eh_qgbt(legenda: str) -> bool:
    return bool(_QGBT.search(B.normalizar(legenda or "")))


def _eh_kwh(j) -> bool:
    """O número das 3 linhas (sem olhar os pontos) continua a última leitura de energia? Então é o kWh, e não outra tela."""
    ant = anterior(ENERGIA)[0]
    dig = "".join(re.sub(r"\D", "", str(x)).zfill(4) for x in ((j or {}).get("linhas") or []))
    return bool(ant and dig and 0 <= int(dig) / 1000 - ant <= 15000)


QGBT_DESDE = 12  # 29/12 (Pedro): no domingo há as duas leituras; quem separa é o horário (energia de manhã, QGBT à tarde)


def tela_do_qgbt(j, quando=None) -> bool:
    """No kWh, só a 3ª linha tem ponto (17 / 9942 / 6.050). Tensão, corrente e FP têm ponto já na 1ª ou na 2ª.
    29/12 (Pedro): o QGBT só é lido no DOMINGO, a partir do meio-dia; fora disso toda foto do painel é a energia. Na foto certa de 29/12 o
    robô viu um ponto a mais e ignorou a leitura: agora, se o número continua a última leitura, nunca é QGBT."""
    q = quando or datetime.now(B.FUSO)
    if q.weekday() != 6 or q.hour < QGBT_DESDE or _eh_kwh(j):
        return False
    ls = [str(x) for x in ((j or {}).get("linhas") or [])]
    # domingo à tarde e o número não continua o do kWh: com 3 linhas é o QGBT, tenha visto o ponto ou não
    return (j or {}).get("tipo") == "energia" and len(ls) == 3


def energia_ja_lida() -> bool:
    """A leitura de energia de hoje já foi registrada pelo robô ou baixada direto no Leankeep? (roda em thread)"""
    h = datetime.now(B.FUSO).date().isoformat()
    if ((_ler().get("reg") or {}).get(h) or {}).get(ENERGIA, {}).get("lk") or anterior(ENERGIA)[1] == h:
        return True
    if B.MODO != "leankeep":
        return False
    try:
        return B.CONS_CORR._achar(h, ENERGIA)[0] is not None
    except Exception as e:
        B.log.warning("Consumos: não vi se a energia já foi baixada: %s", str(e)[:120])
        return False


async def ler_ate_bater(dados: bytes, legenda: str, coerente, med_fixo=None, no_meio=None, pular=None) -> dict:
    """26/12 (Pedro): relê a foto até duas leituras COERENTES darem o mesmo número (até 5 tentativas).
    O número esperado NUNCA vai para o modelo: ele leria o que a gente quer ver. Se a foto dá sempre o mesmo número fora
    da curva, para de insistir: pode ser o consumo de verdade (ex.: vazamento), e aí quem decide é gente.
    coerente(med, valor) -> bool. Devolve {j, med, valor, lidos, iguais, firme}."""
    j1, med, lidos, visor = None, med_fixo, [], None
    fim = lambda v, n, firme=False: {"j": j1, "med": med, "valor": v, "lidos": [x[1] for x in lidos], "iguais": n, "firme": firme}
    for i, (evitar, tag, modo) in enumerate(_TENTATIVAS):
        if i == 2 and no_meio:
            await no_meio()
        if evitar == "OUTRO":
            evitar = (j1 or {}).get("_modelo") or "flash"
        foto = dados
        if modo:
            try:
                foto = await asyncio.to_thread(B.VISAO.realcar, dados, visor, modo)
            except Exception as e:
                B.log.info("Consumos: não preparei a foto: %s", str(e)[:80])
        dica = legenda if not (modo and visor and med) else f"recorte do visor do medidor: {re.sub(r'[()]', '', med)}"
        try:
            j = await asyncio.wait_for(B.VISAO.qual_medidor(foto, dica, tag=tag, evitar=evitar), 75)
        except Exception as e:
            B.log.info("Consumos: leitura %s falhou: %s", i + 1, str(e)[:100])
            j = None
        if pular and j:
            motivo = await pular(j)
            if motivo:
                return dict(fim(None, 0), pular=motivo)
        if i == 0:
            j1 = j
            if j and not med_fixo and ((j.get("tipo") == "outro" and not _pela_legenda(legenda)) or j.get("tela_errada")):
                med = identificar(j, legenda)[0]
                return fim(None, 0)
        if not j:
            continue
        j1 = j1 or j
        visor = visor or j.get("visor")
        if modo and visor and med or med_fixo:  # no recorte não aparece a etiqueta: vale o medidor já identificado
            m = med
            v = (B.VISAO.casar_leitura(j, anterior(m)[0]) or {}).get("valor") if j.get("legivel") and j.get("tipo") != "outro" else None
        else:
            m, v = identificar(j, re.sub(r"\d{1,3}(?:\.\d{3})*,\d{2}\b", "", legenda))
            med = med or m
        if m is None or v is None:
            continue
        lidos.append((m, round(v, 2)))
        if pular and m == ENERGIA and len(lidos) > 1:  # duas leituras muito longe do acumulado: é outra tela do painel
            ant = anterior(ENERGIA)[0]
            if ant and all(x[0] == ENERGIA and not ant * 0.5 <= x[1] <= ant * 2 for x in lidos):
                return dict(fim(None, 0), pular="outra tela do painel")
        n = {x: lidos.count(x) for x in lidos}
        top = max(n.values())
        lider = [x for x in n if n[x] == top]
        if len(lider) == 1 and top >= 2:
            m, v = lider[0]
            if coerente(m, v):
                med = m
                return fim(v, top)
            if top >= 3:  # três leituras iguais e fora da curva
                med = m
                return fim(v, top, True)
    if not lidos:
        return fim(None, 0)
    n = {x: lidos.count(x) for x in lidos}
    top = max(n.values())
    lider = [x for x in n if n[x] == top]
    if len(lider) == 1 and (top >= 2 or len(lidos) == 1):
        med = lider[0][0]
        return fim(lider[0][1], top)
    med = med or lidos[0][0]
    return fim(None, top)  # cada leitura deu um número: não chuta


async def sugerir_leitura(foto: bytes, med: str) -> dict | None:
    """Mesma releitura para a foto mandada em "Baixar atividades"."""
    r = await ler_ate_bater(foto, med, lambda m, v: avaliar(_ler(), m, v)["nivel"] != "grave", med_fixo=med)
    if r["valor"] is None:
        return None
    ant = anterior(med)[0]
    return {"valor": r["valor"], "consumo": round(r["valor"] - ant, 2) if ant is not None else None,
            "certeza": "alta" if r["iguais"] > 1 else "media", "confere": avaliar(_ler(), med, r["valor"])["nivel"] != "grave"}


async def _foto(bot, msg):
    try:
        alb = getattr(msg, "media_group_id", None)
        if alb:
            _ALBUNS[alb] = _ALBUNS.get(alb, False) or eh_qgbt(msg.caption)
            while len(_ALBUNS) > 50:
                _ALBUNS.pop(next(iter(_ALBUNS)))
            await asyncio.sleep(ESPERA_ALBUM)  # a legenda pode estar em qualquer foto do álbum
        async with _FILA:
            if eh_qgbt(msg.caption) or (alb and _ALBUNS.get(alb)):
                B.log.info("Consumos: foto do QGBT, ignorada")
                await B.reagir(bot, msg, "👌")
                return
            fid = msg.photo[-1].file_id if msg.photo else msg.document.file_id
            legenda = msg.caption or ""
            j, r = None, {"med": None, "valor": None, "lidos": [], "iguais": 0, "firme": False}
            try:
                await asyncio.wait_for(asyncio.to_thread(_atualizar_do_leankeep), 90)
            except Exception as e:
                B.log.warning("Consumos: não li as últimas leituras no Leankeep: %s", str(e)[:150])
            if B.VISAO.disponivel():
                f = await bot.get_file(fid)
                dados = bytes(await f.download_as_bytearray())
                if B.CONS_GIA.parece_print(msg) and await B.CONS_GIA.ler_print(bot, msg, dados):
                    return  # 25/12: print da tela da GIA
                quando = msg.date.astimezone(B.FUSO).isoformat(timespec="minutes")

                def coerente(m, v):
                    return not bloqueio(_ler(), {"med": m, "valor": v, "quando": quando})

                async def relendo():
                    await B.reagir(bot, msg, "👀")

                async def pular(j):
                    if j.get("tipo") == "pressao":
                        return "pressao"
                    if tela_do_qgbt(j, msg.date.astimezone(B.FUSO)):
                        if alb:
                            _ALBUNS[alb] = True
                        return "tela do QGBT"
                    if j.get("tipo") == "energia" and await asyncio.to_thread(energia_ja_lida):
                        return "energia de hoje já registrada"
                    return ""
                r = await ler_ate_bater(dados, legenda, coerente, no_meio=relendo, pular=pular)
                if r.get("pular") == "pressao":  # 31/12: manômetro do gás (seg e qui)
                    await B.PRESSAO.foto(bot, msg, dados, fid)
                    return
                if r.get("pular"):
                    B.log.info("Consumos: foto ignorada: %s", r["pular"])
                    await B.reagir(bot, msg, "👌")
                    return
                j = r["j"]
                B.log.info("Consumos: foto lida %s vez(es), %s igual(is)%s", len(r["lidos"]), r["iguais"],
                           ", firme fora da curva" if r["firme"] else "")
            m = re.search(r"\d{1,3}(?:\.\d{3})*,\d{2}\b", legenda)
            med, valor = r["med"] or _pela_legenda(legenda), r["valor"]
            if m:  # quem mandou escreveu o número: vale o que a pessoa digitou
                valor = B._num_br(m.group(0))
                med = med or identificar(None, legenda)[0]
            if j and j.get("tipo") == "outro" and not med:
                await B.reagir(bot, msg, "🤔")
                return  # não é medidor: não polui o tópico
            na_legenda = bool(m)
            c = {"por": msg.from_user.first_name if msg.from_user else "", "digitado": na_legenda,
                 "top": msg.message_thread_id if msg.is_topic_message else None, "chat": msg.chat.id, "foto": fid, "med": med,
                 "quando": msg.date.astimezone(B.FUSO).isoformat(timespec="minutes"), "valor": valor, "lidos": r["lidos"], "iguais": r["iguais"], "firme": r["firme"] and not m, "de": msg.from_user.id if msg.from_user else 0,
                 "tela": str((j or {}).get("tela_errada") or "")[:10]}
            m = await B.enviar(bot, msg.chat.id, _texto(_ler(), c), reply_to_message_id=msg.message_id,
                               message_thread_id=msg.message_thread_id if msg.is_topic_message else None)
            if m is None:
                return
            d = _ler()
            d.setdefault("cartoes", {})[str(m.message_id)] = c
            _gravar(d)
            await bot.edit_message_reply_markup(msg.chat.id, m.message_id, reply_markup=_kb(c, m.message_id))
            if na_legenda or c["firme"]:
                await alertar_incoerente(bot, m.message_id)
    except Exception:
        B.log.exception("Consumos: foto não processada")


async def _numero(bot, msg, alvo) -> bool:
    d = _ler()
    mid = (d.get("pedidos") or {}).get(alvo) or alvo
    c = (d.get("cartoes") or {}).get(str(mid))
    if not c:
        return False
    top = msg.message_thread_id if msg.is_topic_message else None
    v = ler_numero(msg.text)
    if v is None:
        m = await B.enviar(bot, msg.chat.id, f"⚠️ Não entendi o número. Digite com a vírgula, no formato deste medidor. "
                                             f"Ex.: <code>{exemplo(c.get('med'))}</code>",
                           reply_to_message_id=msg.message_id, message_thread_id=top)
        if m is not None:
            c.setdefault("avisos", []).append(m.message_id)
            _gravar(d)
        return True
    for a in c.pop("avisos", []):  # o aviso de formato some quando o número certo chega
        try:
            await bot.delete_message(msg.chat.id, a)
        except Exception:
            pass
    c["valor"], c["digitado"], c["top"] = v, True, top
    c["por"] = msg.from_user.first_name if msg.from_user else ""
    c.pop("visto", None)
    if alvo in (d.get("pedidos") or {}):
        d["pedidos"].pop(alvo)
        try:
            await bot.delete_message(msg.chat.id, int(alvo))
        except Exception:
            pass
    _gravar(d)
    await B.reagir(bot, msg, "🤔" if bloqueio(d, c) else "👍")
    await _redesenhar(bot, d, mid)
    await alertar_incoerente(bot, mid)
    return True


# ------------------------------------------------------------------ botões
async def botao(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    p = q.data.split("|")
    acao, mid = p[1], p[2]
    d = _ler()
    if acao in ("L", "K"):  # resposta do gestor ao alerta de número incoerente
        if not _gestor(q.from_user.id):
            await q.answer("Só o gestor pode liberar.", show_alert=True)
            return
        c = (d.get("cartoes") or {}).get(mid)
        if not c or c.get("valor") is None or round(c["valor"] * 100) != int(p[3]):
            await q.answer("Esse número já foi corrigido ou resolvido no grupo.", show_alert=True)
            await q.edit_message_reply_markup(None)
            return
        if acao == "L":
            c["liberado"], c["visto"] = c["valor"], True
            _gravar(d)
            await _redesenhar(context.bot, d, mid)
        await q.answer("Liberado" if acao == "L" else "Continua bloqueado")
        await q.edit_message_text(B.limpar_texto(
            f"<b>{INFO[c['med']][1]}: {B._fmt_br(c['valor'])}</b>\n" + (
                "🔓 Liberado por você. Falta tocar em ✅ no cartão do grupo para registrar." if acao == "L" else
                "⛔ Bloqueado. Nada foi registrado; esperando o número certo no grupo.")), parse_mode=ParseMode.HTML)
        return
    c = (d.get("cartoes") or {}).get(mid)
    if not c:
        await q.answer("Este cartão já foi resolvido. Se precisar, mande a foto de novo.", show_alert=True)
        return
    if acao == "m":
        await q.answer()
        await q.edit_message_reply_markup(_kb_meds(mid))
    elif acao == "v":
        await q.answer()
        await q.edit_message_reply_markup(_kb(c, mid))
    elif acao == "M":
        c["med"] = MEDS[int(p[3])][0]
        c.pop("visto", None)
        _gravar(d)
        await q.answer(INFO[c["med"]][1])
        await _redesenhar(context.bot, d, mid)
    elif acao == "t":
        c["turno"] = "abre" if fechamento(c) else "fech"
        _gravar(d)
        await q.answer("Fechamento" if c["turno"] == "fech" else "Abertura")
        await _redesenhar(context.bot, d, mid)
    elif acao == "x":
        d["cartoes"].pop(mid)
        _gravar(d)
        await q.answer("Foto ignorada")
        await q.edit_message_text("✖️ Foto ignorada. Nada foi registrado.")
    elif acao == "n":
        await q.answer()
        m = await context.bot.send_message(
            c["chat"], f"🔢 {B._mencao_usuario(q.from_user)}, digite a leitura de <b>{INFO[c['med']][1] if c.get('med') else 'este medidor'}</b> "
                       f"<b>respondendo esta mensagem</b>.\nÚltima leitura: <code>{exemplo(c['med'])}</code> (use o mesmo formato)", parse_mode=ParseMode.HTML, reply_to_message_id=int(mid),
            message_thread_id=q.message.message_thread_id if q.message.is_topic_message else None,
            reply_markup=ForceReply(selective=True, input_field_placeholder=f"Ex.: {exemplo(c['med'])}"))
        d.setdefault("pedidos", {})[str(m.message_id)] = mid
        _gravar(d)
    elif acao == "r":
        await _registrar(q, context, mid)


async def _registrar(q, context, mid):
    c = (_ler().get("cartoes") or {}).get(mid)
    if not c or not c.get("med") or c.get("valor") is None:
        await q.answer("Falta o medidor ou o número.", show_alert=True)
        return
    ant, dia = anterior(c["med"])
    av = _avaliar_cartao(_ler(), c)
    if bloqueio(_ler(), c):  # vale para todos, inclusive o gestor: ele libera pelo alerta no privado
        await q.answer(f"Não registrei: o número {av['txt']}. Digite o número certo em 🔢."[:195], show_alert=True)
        await _redesenhar(context.bot, _ler(), mid)
        return
    diverge = not c.get("digitado") and c.get("iguais", 0) < 2  # uma leitura só: pede um segundo toque
    nt = _noite(_ler(), c) if c["med"] == AGUA and not fechamento(c) else None
    if nt and not diverge and av["nivel"] == "ok":
        av = dict(av, nivel="atencao", txt=f"{B._fmt_br(abs(nt))} m³ " + ("acima" if nt > 0 else "ABAIXO") + " do fechamento")
        rot = "A leitura está "
    else:
        rot = "O consumo está "
    if (diverge or av["nivel"] != "ok") and not c.get("visto"):  # pede um segundo toque
        d = _ler()
        d["cartoes"][mid]["visto"] = True
        _gravar(d)
        await q.answer(("Só consegui ler a foto uma vez. " if diverge else f"{rot}{av['txt']}. "
                        if av["txt"] else "") + f"Confira no medidor: {B._fmt_br(c['valor'])}. "
                       "Se estiver certo, toque em ✅ de novo.", show_alert=True)
        return
    if fechamento(c):  # fechamento da água: fica só no robô (a atividade do Leankeep é a da manhã)
        d = _ler()
        teste = bool(B.CFG.get("cons_teste"))
        if not teste:
            d.setdefault("fech", {})[_dia_fech(c)] = {"valor": c["valor"], "hora": f"{_quando(c):%H:%M}",
                                                      "quem": q.from_user.first_name}
            d["fech"] = dict(sorted(d["fech"].items())[-120:])
        d["cartoes"].pop(mid, None)
        _gravar(d)
        await q.answer("Fechamento confirmado")
        await q.edit_message_text(B.limpar_texto(
            f"<b>💧 Água, fechamento de {date.fromisoformat(_dia_fech(c)):%d/%m}: {B._fmt_br(c['valor'])}</b> m³\n"
            + ("Teste: não guardei nada." if teste else
               "Guardada no robô. De manhã eu comparo com a abertura: qualquer diferença vira alerta de vazamento.")),
            parse_mode=ParseMode.HTML)
        if not teste:
            await alertar_noite(context.bot, date.fromisoformat(_dia_fech(c)) + timedelta(days=1))
        return
    if _GRAVANDO.locked():
        await q.answer("Estou registrando outra leitura. Toque de novo em alguns segundos.", show_alert=True)
        return
    async with _GRAVANDO:
        if mid not in (_ler().get("cartoes") or {}):
            await q.answer("Já registrei ✅")
            return
        teste = bool(B.CFG.get("cons_teste"))
        await q.answer("Registrando…")
        med, valor, agora = c["med"], c["valor"], datetime.now(B.FUSO)
        info, situ = INFO[med], ""
        try:
            await q.edit_message_text(B.limpar_texto(_texto(_ler(), c).split("\n\n")[0] + "\n\n⏳ Registrando no Leankeep…"),
                                      parse_mode=ParseMode.HTML)
        except Exception:
            pass
        try:
            if B.MODO != "leankeep":
                raise RuntimeError("estou sem acesso ao Leankeep agora")
            tarefa = None
            for g in await B._ag_pendentes(None):
                for m in B.ag_medidores(g["plano"], g["ids"], g["desc"]):
                    if m["nome"] == med:
                        tarefa = m["tarefa"]
            if not tarefa:
                situ = "sem_atividade"
            elif teste:
                situ = "teste"
            else:
                f = await context.bot.get_file(c["foto"])
                foto = bytes(await f.download_as_bytearray())
                uni = int(B.ag_cfg().get("unidade_id", 57896))
                ex = await asyncio.to_thread(B._ag_executor, q.from_user.id, uni)
                obs = f"Leitura {med}: {B._fmt_br(valor)} | Registrada pelo Telegram por {q.from_user.full_name}"
                res = await asyncio.wait_for(asyncio.to_thread(
                    B.LK.baixar, [tarefa], uni, agora.replace(tzinfo=None), [(ex, None)], obs, [],
                    {str(tarefa): valor}, {str(tarefa): obs}, {str(tarefa): [foto]}), 240)
                if not res.get("ja_baixadas"):  # 25/12: lê de volta o que ficou gravado
                    try:
                        import plano_bot
                        c["volta"] = plano_bot._valor_medicao(await asyncio.to_thread(B.LK.medicoes, tarefa))
                    except Exception as e:
                        B.log.info("Consumos: não reli a medição: %s", str(e)[:100])
                situ = "ja" if res.get("ja_baixadas") else ("ok" if res.get("fotos") else "sem_foto")
        except Exception as e:
            B.log.exception("Consumos: registro falhou")
            d = _ler()
            await _redesenhar(context.bot, d, mid)
            await B.enviar(context.bot, c["chat"],
                           f"⚠️ Não consegui registrar <b>{info[1]}</b> no Leankeep. Confira no app antes de tocar de novo.\n"
                           f"<i>{B.esc(str(e)[:200] or type(e).__name__)}</i>",
                           message_thread_id=q.message.message_thread_id if q.message.is_topic_message else None)
            return
        cons = round(valor - ant, 2) if ant is not None else None
        linha = f"<b>{info[1]}: {B._fmt_br(valor)}</b> {info[3]}" + (f" · consumo {B._fmt_br(cons)}" if cons is not None else "")
        fim = {"ok": f"✅ Registrada no Leankeep às {agora:%H:%M} por {B.esc(q.from_user.first_name)}, com a foto.",
               "sem_foto": f"✅ Registrada no Leankeep às {agora:%H:%M} por {B.esc(q.from_user.first_name)}. "
                           "⚠️ A foto não subiu: anexe pelo app.",
               "ja": "ℹ️ Essa atividade já estava baixada no Leankeep. Não mudei nada lá.",
               "sem_atividade": "ℹ️ Não achei essa leitura pendente hoje no Leankeep (pode já ter sido baixada). "
                                "Guardei o número só aqui no robô.",
               "teste": "🧪 Teste: achei a atividade de hoje no Leankeep, mas não gravei nada."}[situ]
        if teste and situ == "sem_atividade":
            fim = "🧪 Teste: não achei essa leitura pendente hoje no Leankeep (pode já ter sido baixada). Não gravei nada."
        if situ in ("ok", "sem_foto"):
            v = c.get("volta")
            B.log.info("Consumos: %s registrado pelo robô; valor relido: %s", med,
                       "igual" if v is not None and abs(v - valor) < 0.015 else "não confirmado" if v is None else "DIFERENTE")
            if v is not None:
                fim += (" 🔁 Reli lá e o número está igual." if abs(v - valor) < 0.015 else
                        f"\n🚨 <b>No Leankeep ficou {B._fmt_br(v)}</b>, diferente do confirmado. Corrijam no app.")
        d = _ler()
        d["cartoes"].pop(mid, None)
        if med == AGUA and not teste and _quando(c).hour < ABERTURA_ATE:  # vale mesmo se já baixaram pelo app
            d.setdefault("abre", {})[_quando(c).date().isoformat()] = {"valor": valor, "hora": f"{_quando(c):%H:%M}",
                                                                       "quem": q.from_user.first_name}
            d["abre"] = dict(sorted(d["abre"].items())[-120:])
        completo = False
        if not (teste or situ == "ja"):
            hoje = d.setdefault("reg", {}).setdefault(agora.date().isoformat(), {})
            antes = len(hoje)
            dias = max((agora.date() - date.fromisoformat(dia)).days, 1) if dia else None
            velho = hoje.get(med) or {}  # 2ª leitura no mesmo dia: soma ao consumo do dia, não zera
            if velho.get("consumo") is not None and cons is not None:
                cons = round(cons + velho["consumo"], 2)
                dias = round(velho["consumo"] / velho["por_dia"]) if velho.get("por_dia") else dias
            hoje[med] = {"valor": valor, "consumo": cons, "hora": f"{agora:%H:%M}", "quem": q.from_user.first_name, "dias": dias,
                         "lk": situ in ("ok", "sem_foto") or bool(velho.get("lk")),
                         "por_dia": round(cons / dias, 2) if cons is not None and cons >= 0 and dias else None}
            completo = antes < len(MEDS) == len(hoje)
            a = B.ler(B.ARQ_AG, {})
            a.setdefault("leituras", {})[med] = {"valor": valor, "texto": B._fmt_br(valor), "quem": q.from_user.full_name,
                                                 "em": agora.isoformat(timespec="minutes")}
            B.gravar(B.ARQ_AG, a)
        _gravar(d)
        try:
            await q.edit_message_text(B.limpar_texto(linha + "\n" + fim), parse_mode=ParseMode.HTML,
                                      reply_markup=B.CONS_CORR.botao_um(agora.date().isoformat(), med)
                                      if situ in ("ok", "sem_foto") else None)
        except Exception:
            pass
        if med == AGUA and not teste:
            await alertar_noite(context.bot, _quando(c).date())
        if completo:
            await B.enviar(context.bot, c["chat"], resumo(d) + "\n\n<b>Deseja fazer alguma correção?</b>",
                           reply_markup=B.CONS_CORR.botao_dia(agora.date().isoformat()),
                           message_thread_id=q.message.message_thread_id if q.message.is_topic_message else None)


# ------------------------------------------------------------------ resumo e comandos
def resumo(d) -> str:
    h = datetime.now(B.FUSO).date()
    reg = d.get("reg") or {}
    hoje = reg.get(h.isoformat(), {})
    n = len(hoje)
    L = [f"📏 <b>Leituras de hoje ({h:%d/%m})</b>: " + ("completas ✅" if n == len(MEDS) else f"{n} de {len(MEDS)}"), ""]
    for nome, rot, _, un in MEDS:
        r = hoje.get(nome)
        if not r:
            L.append(f"{rot}: <b>falta</b> ❗")
            continue
        L.append(f"{rot}: <b>{B._fmt_br(r['valor'])}</b>"
                 + (f" · consumo {B._fmt_br(r['consumo'])} {un}" if r.get("consumo") is not None else "")
                 + (f" em {r['dias']} dias ({B._fmt_br(r['por_dia'])} por dia)" if (r.get("dias") or 1) > 1 and r.get("por_dia")
                    else "")
                 + ("" if r.get("lk") else " · <i>só no robô</i>"))
        if nome == AGUA:
            nt = _noite_dia(d, h)
            if nt:
                L.append(f"   com a loja fechada: <b>{B._fmt_br(nt[0])}</b> m³" + (
                    " 🚨 possível vazamento" if nt[0] > 0 else " ⚠️ menor que o fechamento: confiram" if nt[0] < 0 else " ✅"))
            else:
                L.append("   <i>com a loja fechada: não deu para comparar</i>")
        ult = [reg[k][nome]["por_dia"] for k in sorted(reg) if k < h.isoformat() and nome in reg[k] and reg[k][nome].get("por_dia")][-7:]
        if len(ult) >= 3:
            L.append(f"   <i>média recente: {B._fmt_br(sum(ult) / len(ult))} {un} por dia</i>")
    if n == len(MEDS):  # na ordem das colunas da GIA; tocar no número copia
        L += ["", "<b>Para lançar na GIA</b> (toque para copiar):"]
        L += [f"{INFO[m][1].split(' ', 1)[1]}: <code>{B._fmt_br(hoje[m]['valor'])}</code>" for m in ORDEM_GIA]
    return "\n".join(L)


async def cmd_consumos(update: Update, context: ContextTypes.DEFAULT_TYPE):
    m = update.effective_message
    if not (_gestor(update.effective_user.id) or no_topico(m)):
        return
    await m.reply_text(B.limpar_texto(resumo(_ler())), parse_mode=ParseMode.HTML)


async def cmd_configurar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    m = update.effective_message
    if update.effective_chat.type == "private":
        await m.reply_text("Envie este comando DENTRO do tópico de consumos do grupo.")
        return
    if not _gestor(update.effective_user.id):
        await m.reply_text("Só o gestor pode configurar o tópico de consumos.")
        return
    teste = bool(context.args) and B.normalizar(context.args[0]).upper().startswith("TEST")
    B.salvar_ajuste(cons_chat_id=m.chat.id, cons_topico_id=m.message_thread_id if m.is_topic_message else 0, cons_teste=teste)
    await m.reply_text(
        ("🧪 Modo TESTE ligado: leio as fotos, mas não gravo nada no Leankeep.\nPara valer: /configurar_consumos" if teste else
         "✅ Pronto! Este é o tópico de consumos.") +
        "\n\nMandem a foto de cada medidor: água, energia, gás da cozinha e gás do ar.\n"
        "Água: uma foto no fechamento e outra na abertura (a partir de 6h30).\n"
        "Eu leio o número e pergunto. Só registro no Leankeep depois do toque em ✅.")


def registrar_handlers(app):
    app.add_handler(CommandHandler("configurar_consumos", cmd_configurar))
    app.add_handler(CommandHandler("consumos", cmd_consumos))
    app.add_handler(CallbackQueryHandler(botao, pattern=r"^cs\|"))
