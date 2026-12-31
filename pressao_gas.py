"""Leitura da PRESSÃO DE GÁS da loja (31/12, pedido do Pedro): foto do manômetro no grupo de Consumos.

Não é medidor de consumo: o número não acumula, então nada aqui compara "menor que a última leitura".
Escala VERMELHA do manômetro, 0 a 1000 mmca (mesma unidade da atividade no Leankeep, seg e qui até 10h).
O Gemini diz o valor E a posição das marcas e do ponteiro; o robô refaz a conta pelo ângulo. Só vale se os dois baterem
em duas leituras. Quem confirma é sempre a pessoa, no botão."""
from __future__ import annotations

import asyncio
import math
import re
from datetime import date, datetime, timedelta
from statistics import median

from telegram import ForceReply
from telegram import InlineKeyboardButton as Bt
from telegram import InlineKeyboardMarkup as Kb
from telegram.constants import ParseMode
from telegram.ext import CallbackQueryHandler

B = None
C = None
# leituras do Leankeep (planilhas de julho e novembro/2026)
HIST = [700, 700, 700, 700, 700, 760, 700, 700, 700, 700, 700, 700, 700, 700]
_LK = {"dia": "", "v": []}
_GRAVANDO = asyncio.Lock()
_TENT = [("", "medidor", 0), ("OUTRO", "medidor2", 0), ("lite", "medidor", 1), ("flash", "medidor2", 1)]

P_MANOMETRO = """A foto mostra um manômetro redondo de gás, de ponteiro. Ele tem duas escalas: a VERMELHA, de dentro,
de 0 a 1000 (mmH2O), numerada de 200 em 200, e a PRETA, de fora, de 0 a 100 (mbar). Use SÓ a VERMELHA.
Pode haver um relógio digital na foto: ignore. A ponta do ponteiro é o lado FINO e comprido; o lado curto e largo é o contrapeso.
Cuidado com a sombra do ponteiro no fundo: use o ponteiro, não a sombra.
Informe também a posição de cada ponto na foto, como [y, x], de 0 a 1000:
o risco da escala vermelha em 0, 200, 400, 600, 800 e 1000 (o risco, não o número escrito), o eixo no centro e a ponta fina.
Não adivinhe: se não der para ver, legivel = false e null no que faltar.
JSON: {"legivel": true/false, "valor": número da escala vermelha|null,
"marcas": {"0": [y,x]|null, "200": [y,x]|null, "400": [y,x]|null, "600": [y,x]|null, "800": [y,x]|null, "1000": [y,x]|null},
"centro": [y,x]|null, "ponta": [y,x]|null, "visor": [y_min, x_min, y_max, x_max]}"""


def setup(m):
    global B, C
    B, C = m, m.CONSUMOS


def _arq():
    return B.DADOS / "pressao_gas.json"


def _ler():
    return B.ler(_arq(), {})


def _gravar(d):
    for k in ("cartoes", "pedidos"):
        d[k] = dict(list((d.get(k) or {}).items())[-20:])
    d["reg"] = dict(sorted((d.get("reg") or {}).items())[-60:])
    B.gravar(_arq(), d)


def _f(v) -> str:
    return f"{v:.0f}"


# ------------------------------------------------------------------ leitura
def _resolver(M, v):
    """Sistema 3x3 (Gauss), sem numpy."""
    A = [list(M[i]) + [v[i]] for i in range(3)]
    for i in range(3):
        p = max(range(i, 3), key=lambda r: abs(A[r][i]))
        if abs(A[p][i]) < 1e-9:
            return None
        A[i], A[p] = A[p], A[i]
        for r in range(3):
            if r != i:
                k = A[r][i] / A[i][i]
                A[r] = [a - k * b for a, b in zip(A[r], A[i])]
    return [A[i][3] / A[i][i] for i in range(3)]


def pelo_angulo(j: dict):
    """Valor pelo ângulo do ponteiro. A escala vai de 0 a 1000 em 270°. A foto torta vira uma elipse: ajusta-se uma
    transformação (mínimos quadrados) das marcas vistas para o círculo certo. None = pontos que não formam a escala."""
    try:
        pts = [(float(k), float(p[1]) / 1000, float(p[0]) / 1000) for k, p in (j.get("marcas") or {}).items() if p]
        c, t = j["centro"], j["ponta"]
        if len(pts) < 5:
            return None
        ang = [math.radians(225 - v * 0.27) for v, _, _ in pts]
        L = [(x, y, 1.0) for _, x, y in pts]
        M = [[sum(a[i] * a[k] for a in L) for k in range(3)] for i in range(3)]
        X = _resolver(M, [sum(a[i] * math.cos(g) for a, g in zip(L, ang)) for i in range(3)])
        Y = _resolver(M, [sum(a[i] * math.sin(g) for a, g in zip(L, ang)) for i in range(3)])
        if not X or not Y:
            return None
        proj = lambda x, y: (X[0] * x + X[1] * y + X[2], Y[0] * x + Y[1] * y + Y[2])
        if max(math.dist(proj(x, y), (math.cos(g), math.sin(g))) for (_, x, y), g in zip(pts, ang)) > 0.2:
            return None
        a, b = proj(c[1] / 1000, c[0] / 1000), proj(t[1] / 1000, t[0] / 1000)
        if math.dist(a, b) < 0.4 or math.dist(a, (0, 0)) > 0.3:
            return None
        v = ((225 - math.degrees(math.atan2(b[1] - a[1], b[0] - a[0]))) % 360) / 0.27
        return v if v <= 1010 else 0.0 if v > 1290 else None
    except Exception:
        return None


async def ler(foto: bytes) -> dict:
    """{'valor': int|None, 'lidos': [...]}: duas leituras em que número e ângulo batem, e que batem entre si."""
    bons, lidos, visor, mod = [], [], None, ""
    for evitar, tag, modo in _TENT:
        f = foto
        if modo:
            try:
                f = await asyncio.to_thread(B.VISAO.realcar, foto, visor, modo)
            except Exception:
                pass
        try:
            j = await asyncio.wait_for(B.VISAO.perguntar(f, P_MANOMETRO, tag=tag, evitar=(mod or "flash") if evitar == "OUTRO" else evitar), 75)
        except Exception as e:
            B.log.info("Pressão: leitura falhou: %s", str(e)[:100])
            continue
        if not isinstance(j, dict):
            continue
        mod = mod or (B.VISAO._MODELO_OK or [""])[0]
        visor = visor or j.get("visor")
        try:
            dito = float(j["valor"]) if j.get("legivel") and j.get("valor") is not None else None
        except (TypeError, ValueError):
            dito = None
        ang = pelo_angulo(j) if j.get("legivel") else None
        B.log.info("Pressão: número %s, ângulo %s", dito, None if ang is None else round(ang))
        if dito is None or not 0 <= dito <= 1000:
            continue
        lidos.append(dito)
        if ang is None or abs(ang - dito) > 40:
            continue
        v = (ang + dito) / 2
        par = next((x for x in bons if abs(x - v) <= 30), None)
        if par is not None:
            return {"valor": int(round((par + v) / 20) * 10), "lidos": lidos}
        bons.append(v)
    return {"valor": None, "lidos": lidos}


# ------------------------------------------------------------------ histórico
def _e_pressao(plano: str) -> bool:
    t = B.normalizar(plano or "").upper()
    return "PRESSAO" in t and "GAS" in t


def _do_leankeep() -> list:
    """Últimos 30 dias no próprio Leankeep (uma vez por dia; roda em thread)."""
    import plano_bot
    h = datetime.now(B.FUSO).date()
    if B.MODO != "leankeep" or _LK["dia"] == h.isoformat():
        return _LK["v"]
    out = []
    for a in B.LK.baixadas(h - timedelta(days=30), h, B.CFG.get("unidade")):
        if _e_pressao(a.plano):
            v = plano_bot._valor_medicao(B.LK.medicoes(a.tarefa_id or a.numero))
            if v and 0 < v <= 1000:
                out.append(v)
    _LK.update(dia=h.isoformat(), v=out)
    return out


def faixa() -> tuple:
    """(menor, maior, mais comum) do histórico. É o costume da loja, NÃO um limite técnico de segurança."""
    h = HIST + list(_LK["v"])
    return min(h), max(h), median(h)


def fora(v) -> str:
    a, b, _ = faixa()
    return "abaixo" if v < a * 0.9 else "acima" if v > b * 1.1 else ""


async def _pendente():
    for g in await B._ag_pendentes(None):
        if _e_pressao(g["plano"]):
            return str(g["ids"][0])
    return None


# ------------------------------------------------------------------ cartão
def _texto(c) -> str:
    a, b, m = faixa()
    L = [("🧪 <b>TESTE</b> <i>(nada é gravado no Leankeep)</i>\n" if B.CFG.get("cons_teste") else "") + "<b>🔥 Pressão de gás da loja</b>"]
    if c.get("valor") is None:
        L.append("Não consegui ler o ponteiro com certeza. <b>Não vou chutar.</b> Toque em 🔢 e digite a escala vermelha, "
                 "ou mande outra foto de frente e mais de perto.")
        return "\n".join(L)
    L += [f"Leitura: <b>{_f(c['valor'])}</b> mmca (escala vermelha)", f"Normal da loja: {_f(m)} (histórico de {_f(a)} a {_f(b)})"]
    if fora(c["valor"]):
        L.append(f"⚠️ <b>{fora(c['valor']).capitalize()} do normal.</b> Confiram no manômetro antes de registrar.")
    L.append("✍️ Número digitado." if c.get("digitado") else "🔎 Li a foto mais de uma vez e conferi pelo ângulo do ponteiro.")
    return "\n".join(L + ["", "O número está igual ao do manômetro?"])


def _kb(c, mid):
    ls = [[Bt("✅ Registrar no Leankeep", callback_data=f"pg|r|{mid}")]] if c.get("valor") is not None else []
    ls.append([Bt("🔢 Corrigir número" if ls else "🔢 Digitar número", callback_data=f"pg|n|{mid}")])
    ls.append([Bt("✖️ Ignorar esta foto", callback_data=f"pg|x|{mid}")])
    return Kb(ls)


async def _redesenhar(bot, c, mid):
    try:
        await bot.edit_message_text(B.limpar_texto(_texto(c)), chat_id=c["chat"], message_id=int(mid),
                                    parse_mode=ParseMode.HTML, reply_markup=_kb(c, mid))
    except Exception as e:
        B.log.info("Pressão: cartão não atualizado: %s", str(e)[:120])


async def foto(bot, msg, dados: bytes, fid: str):
    """Chamada pelo grupo de Consumos quando a foto é do manômetro."""
    top = msg.message_thread_id if msg.is_topic_message else None
    if B.MODO == "leankeep":
        try:
            if not await _pendente():
                await B.enviar(bot, msg.chat.id, "ℹ️ Não há leitura da pressão de gás pendente hoje no Leankeep "
                               "(ela cai às segundas e quintas, ou já foi baixada).",
                               reply_to_message_id=msg.message_id, message_thread_id=top)
                return
        except Exception as e:
            B.log.warning("Pressão: não vi as pendentes: %s", str(e)[:120])
        try:
            await asyncio.wait_for(asyncio.to_thread(_do_leankeep), 90)
        except Exception as e:
            B.log.warning("Pressão: não li o histórico: %s", str(e)[:120])
    await B.reagir(bot, msg, "👀")
    r = await ler(dados)
    c = {"chat": msg.chat.id, "top": top, "foto": fid, "valor": r["valor"]}
    m = await B.enviar(bot, msg.chat.id, _texto(c), reply_to_message_id=msg.message_id, message_thread_id=top)
    if m is None:
        return
    d = _ler()
    d.setdefault("cartoes", {})[str(m.message_id)] = c
    _gravar(d)
    await bot.edit_message_reply_markup(msg.chat.id, m.message_id, reply_markup=_kb(c, m.message_id))


async def on_texto(bot, msg, alvo) -> bool:
    d = _ler()
    mid = (d.get("pedidos") or {}).get(alvo) or alvo
    c = (d.get("cartoes") or {}).get(str(mid))
    if not c:
        return False
    t = re.sub(r"\s|mmca|mmh2o", "", msg.text or "", flags=re.I)
    v = float(t.replace(",", ".")) if re.fullmatch(r"\d{1,4}(?:,\d{1,2})?", t) else None
    if v is None or not 0 <= v <= 1000:
        await B.enviar(bot, msg.chat.id, "⚠️ Digite só o número da escala vermelha, de 0 a 1000. Ex.: <code>700</code>",
                       reply_to_message_id=msg.message_id, message_thread_id=c.get("top"))
        return True
    c.update(valor=v, digitado=True)
    c.pop("visto", None)
    if alvo in (d.get("pedidos") or {}):
        d["pedidos"].pop(alvo)
        try:
            await bot.delete_message(msg.chat.id, int(alvo))
        except Exception:
            pass
    _gravar(d)
    await B.reagir(bot, msg, "👍")
    await _redesenhar(bot, c, mid)
    return True


async def botao(update, context):
    q = update.callback_query
    _, acao, mid = q.data.split("|")
    d = _ler()
    c = (d.get("cartoes") or {}).get(mid)
    if not c:
        await q.answer("Este cartão já foi resolvido. Se precisar, mande a foto de novo.", show_alert=True)
    elif acao == "x":
        d["cartoes"].pop(mid)
        _gravar(d)
        await q.answer("Foto ignorada")
        await q.edit_message_text("✖️ Foto ignorada. Nada foi registrado.")
    elif acao == "n":
        await q.answer()
        m = await context.bot.send_message(
            c["chat"], f"🔢 {B._mencao_usuario(q.from_user)}, digite a <b>pressão de gás</b> (escala vermelha, 0 a 1000) "
                       "<b>respondendo esta mensagem</b>.", parse_mode=ParseMode.HTML, reply_to_message_id=int(mid),
            message_thread_id=c.get("top"), reply_markup=ForceReply(selective=True, input_field_placeholder="Ex.: 700"))
        d.setdefault("pedidos", {})[str(m.message_id)] = mid
        _gravar(d)
    elif acao == "r":
        await _registrar(q, context, mid, d, c)


async def _registrar(q, context, mid, d, c):
    v = c.get("valor")
    if v is None:
        await q.answer("Falta o número.", show_alert=True)
        return
    if fora(v) and c.get("visto") != v:
        c["visto"] = v
        _gravar(d)
        await q.answer(f"{_f(v)} mmca está {fora(v)} do normal da loja. Confira no manômetro. Se estiver certo, toque em ✅ de novo.",
                       show_alert=True)
        return
    if _GRAVANDO.locked():
        await q.answer("Já estou registrando.", show_alert=True)
        return
    async with _GRAVANDO:
        if mid not in (_ler().get("cartoes") or {}):
            await q.answer("Já registrei ✅")
            return
        await q.answer("Registrando…")
        agora, teste, volta = datetime.now(B.FUSO), bool(B.CFG.get("cons_teste")), None
        try:
            await q.edit_message_text(B.limpar_texto(f"<b>🔥 Pressão de gás: {_f(v)} mmca</b>\n⏳ Registrando no Leankeep…"),
                                      parse_mode=ParseMode.HTML)
        except Exception:
            pass
        try:
            if B.MODO != "leankeep":
                raise RuntimeError("estou sem acesso ao Leankeep agora")
            tarefa = await _pendente()
            if not tarefa:
                fim = "ℹ️ Não achei essa atividade pendente hoje no Leankeep (pode já ter sido baixada). Não mudei nada lá."
            elif teste:
                fim = "🧪 Teste: achei a atividade de hoje, mas não gravei nada."
            else:
                f = await context.bot.get_file(c["foto"])
                img = bytes(await f.download_as_bytearray())
                uni = int(B.ag_cfg().get("unidade_id", 57896))
                ex = await asyncio.to_thread(B._ag_executor, q.from_user.id, uni)
                obs = f"Pressão de gás: {_f(v)} mmca | Registrada pelo Telegram por {q.from_user.full_name}"
                res = await asyncio.wait_for(asyncio.to_thread(
                    B.LK.baixar, [tarefa], uni, agora.replace(tzinfo=None), [(ex, None)], obs, [],
                    {tarefa: v}, {tarefa: obs}, {tarefa: [img]}), 240)
                if res.get("ja_baixadas"):
                    fim = "ℹ️ Essa atividade já estava baixada no Leankeep. Não mudei nada lá."
                else:
                    try:
                        import plano_bot
                        volta = plano_bot._valor_medicao(await asyncio.to_thread(B.LK.medicoes, tarefa))
                    except Exception as e:
                        B.log.info("Pressão: não reli a medição: %s", str(e)[:100])
                    fim = (f"✅ Registrada no Leankeep às {agora:%H:%M} por {B.esc(q.from_user.first_name)}"
                           + (", com a foto." if res.get("fotos") else ". ⚠️ A foto não subiu: anexe pelo app."))
                    if volta is not None:
                        fim += (" 🔁 Reli lá e o número está igual." if abs(volta - v) < 0.5 else
                                f"\n🚨 <b>No Leankeep ficou {_f(volta)}</b>, diferente do confirmado. Corrijam no app.")
                    B.log.info("Pressão registrada pelo robô; valor relido: %s", "não confirmado" if volta is None else
                               "igual" if abs(volta - v) < 0.5 else "DIFERENTE")
                    d = _ler()
                    d.setdefault("reg", {})[agora.date().isoformat()] = {"valor": v, "hora": f"{agora:%H:%M}", "quem": q.from_user.first_name}
                    _gravar(d)
                    if fora(v) and B.CFG.get("gestor_chat_id"):
                        await B.enviar(context.bot, B.CFG["gestor_chat_id"],
                                       f"⚠️ <b>Pressão de gás {fora(v)} do normal: {_f(v)} mmca</b>\nO comum na loja é {_f(faixa()[2])}. "
                                       f"Registrada às {agora:%H:%M} por {B.esc(q.from_user.first_name)}. Vale chamar quem cuida do gás.")
        except Exception as e:
            B.log.exception("Pressão: registro falhou")
            await _redesenhar(context.bot, c, mid)
            await B.enviar(context.bot, c["chat"], "⚠️ Não consegui registrar a <b>pressão de gás</b> no Leankeep. Confira no app "
                           f"antes de tocar de novo.\n<i>{B.esc(str(e)[:200] or type(e).__name__)}</i>", message_thread_id=c.get("top"))
            return
        d = _ler()
        d["cartoes"].pop(mid, None)
        _gravar(d)
        try:
            await q.edit_message_text(B.limpar_texto(f"<b>🔥 Pressão de gás: {_f(v)} mmca</b>\n{fim}"), parse_mode=ParseMode.HTML)
        except Exception:
            pass


def registrar_handlers(app):
    app.add_handler(CallbackQueryHandler(botao, pattern=r"^pg\|"))
