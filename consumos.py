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


def avaliar(d, med, valor) -> dict:
    """Compara com os outros dias. nivel: ok | atencao | grave (grave não registra sem o gestor)."""
    ant, desde = anterior(med)
    if ant is None or valor is None:
        return {"nivel": "ok", "txt": ""}
    cons = round(valor - ant, 2)
    dias = max((datetime.now(B.FUSO).date() - date.fromisoformat(desde)).days, 0) if desde else 1
    hist = _historico(d, med)
    normal = median(hist) if hist else None
    r = {"cons": cons, "dias": dias, "por_dia": round(cons / max(dias, 1), 2), "normal": normal, "nivel": "ok", "txt": ""}
    # o número é de OUTRO medidor? (em 15/12 a água foi lançada no gás do ar)
    for m in INFO:
        a = anterior(m)[0]
        if m != med and a and 0 <= valor - a <= a * 0.003 and not 0 <= cons <= ant * 0.02:
            return dict(r, nivel="grave", txt=f"este número parece ser de {INFO[m][1].split(' ', 1)[1]}")
    if cons < 0:
        return dict(r, nivel="grave", txt=f"é MENOR que a última leitura ({B._fmt_br(ant)})")
    if not normal or dias == 0:  # 2ª leitura no mesmo dia: só não pode passar de um dia inteiro
        if normal and cons > 1.7 * max(hist):
            return dict(r, nivel="grave", txt="subiu demais para o mesmo dia")
        return r
    q = r["por_dia"] / normal
    if q > 3 or (q < 0.1 and med != AGUA):
        return dict(r, nivel="grave", txt=("muito acima" if q > 3 else "muito abaixo") + " dos outros dias")
    if r["por_dia"] > 1.25 * max(hist) or r["por_dia"] < 0.75 * min(hist):
        return dict(r, nivel="atencao", txt=("acima" if q > 1 else "abaixo") + " dos últimos 14 dias")
    return r


def _avaliar_cartao(d, c) -> dict:
    """Fechamento confirmado só de manhã, depois da abertura: é normal ser menor ou igual à última leitura."""
    ant, dia = anterior(c["med"])
    if fechamento(c) and ant is not None and dia > _dia_fech(c) and c.get("valor") is not None and 0 <= ant - c["valor"] <= 60:
        return {"nivel": "ok", "txt": ""}
    return avaliar(d, c["med"], c["valor"])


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
                L.append(("🚨 <b>Não bate:</b> " if av["nivel"] == "grave" else "⚠️ <b>Confira:</b> ") + av["txt"] + ".")
        if c.get("digitado"):
            L.append("✍️ Número digitado.")
        elif c.get("lido2") is not None:
            L.append("🔎 Duas leituras da foto: iguais." if abs(c["lido2"] - c["valor"]) < 0.015 else
                     f"⚠️ <b>As duas leituras da foto não bateram:</b> {B._fmt_br(c['valor'])} e {B._fmt_br(c['lido2'])}. "
                     "Olhe o medidor e, se precisar, corrija em 🔢.")
        elif "lido2" in c:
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
        L += ["", "O número está igual ao do medidor?"]
    return teste + "\n".join([f"<b>{L[0]}</b>"] + L[1:])


def _kb(c, mid):
    if not c.get("med"):
        return _kb_meds(mid, voltar=False)
    ls = []
    if c.get("valor") is not None:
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
    cmd = re.match(r"/(configurar_consumos|consumos_semana|consumos)(?:@\w+)?\b\s*(.*)", (msg.text or "").strip(), re.S) if msg else None
    if cmd:
        context.args = cmd.group(2).split()
        await {"configurar_consumos": cmd_configurar, "consumos_semana": B.CONS_GIA.cmd_semana}.get(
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
        return await _numero(context.bot, msg, alvo)
    return False


async def _foto(bot, msg):
    try:
        async with _FILA:
            fid = msg.photo[-1].file_id if msg.photo else msg.document.file_id
            legenda = msg.caption or ""
            j = None
            try:
                await asyncio.wait_for(asyncio.to_thread(_atualizar_do_leankeep), 90)
            except Exception as e:
                B.log.warning("Consumos: não li as últimas leituras no Leankeep: %s", str(e)[:150])
            if B.VISAO.disponivel():
                f = await bot.get_file(fid)
                dados = bytes(await f.download_as_bytearray())
                if B.CONS_GIA.parece_print(msg) and await B.CONS_GIA.ler_print(bot, msg, dados):
                    return  # 25/12: print da tela da GIA
                j = await B.VISAO.qual_medidor(dados, legenda)
            med, valor = identificar(j, legenda)
            lido2 = None
            if med and valor is not None and j:  # 25/12: segunda leitura independente (outro modelo)
                try:
                    j2 = await asyncio.wait_for(B.VISAO.qual_medidor(
                        dados, legenda, tag="medidor2", evitar=j.get("_modelo") or "flash"), 75)
                    if j2 and j2.get("legivel") and j2.get("tipo") == j.get("tipo"):
                        lido2 = (B.VISAO.casar_leitura(j2, anterior(med)[0]) or {}).get("valor")
                except Exception as e:
                    B.log.info("Consumos: segunda leitura falhou: %s", str(e)[:100])
            if j and j.get("tipo") == "outro" and not med:
                await B.reagir(bot, msg, "🤔")
                return  # não é medidor: não polui o tópico
            c = {"chat": msg.chat.id, "foto": fid, "med": med,
                 "quando": msg.date.astimezone(B.FUSO).isoformat(timespec="minutes"), "valor": valor, "lido2": lido2, "de": msg.from_user.id if msg.from_user else 0,
                 "tela": str((j or {}).get("tela_errada") or "")[:10]}
            m = await B.enviar(bot, msg.chat.id, _texto(_ler(), c), reply_to_message_id=msg.message_id,
                               message_thread_id=msg.message_thread_id if msg.is_topic_message else None)
            if m is None:
                return
            d = _ler()
            d.setdefault("cartoes", {})[str(m.message_id)] = c
            _gravar(d)
            await bot.edit_message_reply_markup(msg.chat.id, m.message_id, reply_markup=_kb(c, m.message_id))
    except Exception:
        B.log.exception("Consumos: foto não processada")


async def _numero(bot, msg, alvo) -> bool:
    d = _ler()
    mid = (d.get("pedidos") or {}).get(alvo) or alvo
    c = (d.get("cartoes") or {}).get(str(mid))
    if not c:
        return False
    n = msg.text.strip().replace(" ", "")
    if not B._RE_LEITURA.match(n):
        await B.enviar(bot, msg.chat.id, "⚠️ Digite igual à tabela, com ponto no milhar e 2 casas depois da vírgula. "
                                         "Ex.: <code>1.770.510,25</code>", reply_to_message_id=msg.message_id,
                       message_thread_id=msg.message_thread_id if msg.is_topic_message else None)
        return True
    c["valor"], c["digitado"] = B._num_br(n), True
    c.pop("visto", None)
    if alvo in (d.get("pedidos") or {}):
        d["pedidos"].pop(alvo)
        try:
            await bot.delete_message(msg.chat.id, int(alvo))
        except Exception:
            pass
    _gravar(d)
    await B.reagir(bot, msg, "👍")
    await _redesenhar(bot, d, mid)
    return True


# ------------------------------------------------------------------ botões
async def botao(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    p = q.data.split("|")
    acao, mid = p[1], p[2]
    d = _ler()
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
            c["chat"], f"🔢 {B._mencao_usuario(q.from_user)}, digite a leitura <b>respondendo esta mensagem</b>.\n"
                       "Ex.: <code>1.770.510,25</code>", parse_mode=ParseMode.HTML, reply_to_message_id=int(mid),
            message_thread_id=q.message.message_thread_id if q.message.is_topic_message else None,
            reply_markup=ForceReply(selective=True, input_field_placeholder="Ex.: 1.770.510,25"))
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
    if av["nivel"] == "grave" and not _gestor(q.from_user.id):
        await q.answer(f"Não registrei: {av['txt']}. Confira o medidor e corrija o número. "
                       "Se estiver certo mesmo, só o gestor pode confirmar.", show_alert=True)
        return
    diverge = c.get("lido2") is not None and abs(c["lido2"] - c["valor"]) >= 0.015 and not c.get("digitado")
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
        await q.answer(("As duas leituras da foto não bateram. " if diverge else f"{rot}{av['txt']}. "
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
            await q.edit_message_text(B.limpar_texto(linha + "\n" + fim), parse_mode=ParseMode.HTML)
        except Exception:
            pass
        if med == AGUA and not teste:
            await alertar_noite(context.bot, _quando(c).date())
        if completo:
            await B.enviar(context.bot, c["chat"], resumo(d),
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
