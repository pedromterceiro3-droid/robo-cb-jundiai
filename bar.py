"""Cobranças do BAR (grupo "CB Jundiaí - Bar"), conforme o Guide de Procedimentos Bar.

Tudo vem do config.toml (bloco [bar]):
  - cada rotina tem um tópico, um tipo (diaria, semanal, mensal, quinzenal, diretor) e um prazo;
  - a evidência é a POSTAGEM no tópico (foto, arquivo ou texto longo). Em tópico com mais de uma
    rotina, o robô responde com botões para a pessoa dizer o que postou;
  - quem entrega encerra a cobrança; enquanto não entrega, sobe o tom: lembrete → cobrança → alerta;
  - horário de silêncio (padrão 01:30–09:00): o que cair nele sai às 09:00, se ainda estiver pendente;
  - farol 🟢🟡🔴 das rotinas quinzenais e mensais no tópico General.
"""
from __future__ import annotations

import calendar
import re
from datetime import date, datetime, time, timedelta

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode

B = None  # módulo do robô (bot.py), ligado por setup()

DIAS = {"seg": 0, "ter": 1, "qua": 2, "qui": 3, "sex": 4, "sab": 5, "dom": 6}
NOMES_DIA = ["segunda", "terça", "quarta", "quinta", "sexta", "sábado", "domingo"]
NIVEL_ORDEM = {"lembrete": 1, "cobranca": 2, "alerta": 3}


def setup(modulo_bot):
    global B
    B = modulo_bot


# ---------------- configuração ----------------
def cfg() -> dict:
    return B.CFG.get("bar", {}) or {}


def rotinas() -> list[dict]:
    return [r for r in cfg().get("rotinas", []) if r.get("ativo", True)]


def rot(rid: str) -> dict | None:
    return next((r for r in rotinas() if r["id"] == rid), None)


def arq():
    return B.DADOS / "bar.json"


def dados() -> dict:
    d = B.ler(arq(), {})
    d.setdefault("evid", [])
    d.setdefault("enviados", {})
    d.setdefault("classificar", {})
    d.setdefault("cobrado_grupo", {})  # rotina|período → {em, link}: já foi cobrado 1 vez no grupo
    # rotina que mudou para "vários dias na semana": reencaixa entregas antigas pelo dia/hora em que foram feitas
    for e in d["evid"]:
        r = rot(e.get("rotina", ""))
        if r and r.get("tipo") == "semanal" and len(r.get("dias", [])) > 1 and not str(e.get("periodo", "")).endswith("-D"):
            try:
                e["periodo"] = periodo(r, datetime.fromisoformat(e["em"]))[0]
            except Exception:
                pass
    # postagens feitas logo depois do prazo que caíram no período seguinte (correção de 25/11)
    for e in d["evid"]:
        r = rot(e.get("rotina", ""))
        if (r and r.get("tipo") == "semanal" and len(r.get("dias", [])) > 1 and not e.get("reslot2")
                and "postagem" in str(e.get("via", ""))):
            e["reslot2"] = 1
            try:
                em_ = datetime.fromisoformat(e["em"])
                if periodo(r, em_)[0] == e.get("periodo"):  # só se foi pela hora da postagem (sem data citada)
                    e["periodo"] = periodo_entrega(r, None, em_, em_)[0]
            except Exception:
                pass
    return d


def gravar(d: dict):
    # guarda só o necessário: evidências de ~200 dias e marcas de envio de ~70 dias
    lim_e = (B.hoje() - timedelta(days=200)).isoformat()
    lim_m = (B.hoje() - timedelta(days=70)).isoformat()
    d["evid"] = [e for e in d["evid"] if e.get("em", "") >= lim_e]
    d["enviados"] = {k: v for k, v in d["enviados"].items() if v >= lim_m}
    d["cobrado_grupo"] = {k: v for k, v in d.get("cobrado_grupo", {}).items() if v.get("em", "") >= lim_m}
    B.gravar(arq(), d)


def topicos() -> dict:
    """chave do tópico -> [chat_id, thread_id] (gravado pelo /topico_bar)."""
    return B.CFG.get("bar_topicos", {}) or {}


def destino(chave: str):
    t = topicos().get(chave) or topicos().get("general")
    if t:
        return int(t[0]), (int(t[1]) or None)
    return B.CFG.get("gestor_chat_id"), None


def chave_do_topico(chat_id, thread) -> str | None:
    for k, (c, t) in topicos().items():
        if int(c) == int(chat_id) and int(t or 0) == int(thread or 0):
            return k
    return None


def no_grupo_bar(chat_id) -> bool:
    return any(int(c) == int(chat_id) for c, _ in topicos().values())


def hm(txt: str) -> time:
    h, m = map(int, str(txt).split(":"))
    return time(h, m)


def em(d: date, t: time | str) -> datetime:
    if isinstance(t, str):
        t = hm(t)
    return datetime.combine(d, t, tzinfo=B.FUSO)


def ultimo_dia(d: date) -> date:
    return d.replace(day=calendar.monthrange(d.year, d.month)[1])


# ---------------- períodos ----------------
def periodo(r: dict, quando: datetime):
    """(chave, prazo_final, rótulo) do período a que 'quando' pertence."""
    tipo = r.get("tipo", "diaria")
    freq = r.get("frequencia", tipo)  # rotinas do diretor usam a frequência
    if tipo == "diaria" or freq == "diaria":
        t = hm(r.get("prazo", "23:59"))
        if t < time(6, 0):  # prazo de madrugada pertence ao dia anterior
            base = quando.date() - timedelta(days=1) if quando.time() < time(6, 0) else quando.date()
            fim = em(base + timedelta(days=1), t)
        else:
            base = quando.date()
            fim = em(base, t)
        return base.isoformat(), fim, base.strftime("%d/%m")
    if freq == "semanal" and len(r.get("dias", [])) > 1:
        # vários dias na semana (ex.: seg, qua, sex): cada dia de prazo fecha um período
        fim = proximo_prazo(r, quando)
        return f"{fim:%Y-%m-%d}-D", fim, f"{NOMES_DIA[fim.weekday()]} {fim:%d/%m}"
    if freq == "semanal":
        seg = quando.date() - timedelta(days=quando.weekday())
        fim = em(seg + timedelta(days=DIAS[r.get("dia", "seg")]), r.get("prazo", "23:59"))
        ano, sem, _ = seg.isocalendar()
        return f"{ano}-S{sem:02d}", fim, f"semana de {seg:%d/%m}"
    if freq == "quinzenal":
        d = quando.date()
        if d.day <= 15:
            return f"{d:%Y-%m}-Q1", em(d.replace(day=15), r.get("prazo", "23:59")), f"1ª quinzena de {d:%m/%Y}"
        return f"{d:%Y-%m}-Q2", em(ultimo_dia(d), r.get("prazo", "23:59")), f"2ª quinzena de {d:%m/%Y}"
    if freq == "semestral":
        d = quando.date()
        if d.month <= 6:
            return f"{d.year}-S1", em(date(d.year, 6, 30), "23:59"), f"1º semestre de {d.year}"
        return f"{d.year}-S2", em(date(d.year, 12, 31), "23:59"), f"2º semestre de {d.year}"
    d = quando.date()  # mensal
    return f"{d:%Y-%m}", em(ultimo_dia(d), r.get("prazo", "23:59")), f"{d:%m/%Y}"


def proximo_prazo(r: dict, quando: datetime) -> datetime:
    """Primeiro prazo (dia da lista + horário) que ainda não passou em 'quando'."""
    dias = {DIAS[x] for x in r.get("dias", [])}
    d = quando.date()
    for k in range(8):
        c = d + timedelta(days=k)
        if c.weekday() in dias and em(c, r.get("prazo", "23:59")) >= quando:
            return em(c, r.get("prazo", "23:59"))
    return em(d + timedelta(days=7), r.get("prazo", "23:59"))


def prazo_anterior(r: dict, fim: datetime) -> datetime:
    dias = {DIAS[x] for x in r.get("dias", [])}
    for k in range(1, 8):
        c = fim.date() - timedelta(days=k)
        if c.weekday() in dias:
            return em(c, r.get("prazo", "23:59"))
    return fim - timedelta(days=7)


def periodo_anterior(r: dict, quando: datetime):
    tipo = r.get("frequencia", r.get("tipo", "diaria"))
    chave, fim, _ = periodo(r, quando)
    if tipo == "semanal" and len(r.get("dias", [])) > 1:
        return periodo(r, prazo_anterior(r, fim))
    if tipo == "diaria":
        return periodo(r, fim - timedelta(days=1, hours=1))
    if tipo == "semanal":
        return periodo(r, quando - timedelta(days=7))
    ini = {"quinzenal": 16, "mensal": 32, "semestral": 190}.get(tipo, 32)
    return periodo(r, fim - timedelta(days=ini))


def entregas(d: dict, rid: str, pchave: str) -> list[dict]:
    return [e for e in d["evid"] if e["rotina"] == rid and e["periodo"] == pchave]


def meta(r: dict) -> int:
    return int(r.get("meta", 1))


# ---------------- quando cobrar ----------------
def silencio():
    s = cfg().get("silencio", ["01:30", "09:00"])
    return hm(s[0]), hm(s[1])


def ajustar_silencio(dt: datetime) -> datetime:
    ini, fim = silencio()
    t = dt.timetz().replace(tzinfo=None)
    if ini <= t < fim:
        return em(dt.date(), fim)
    return dt


def marcos(r: dict, pchave: str, fim: datetime, feitos: int) -> list[tuple[datetime, str]]:
    """Momentos de lembrete/cobrança/alerta do período, já com o horário de silêncio aplicado.
    As condições de meta parcial (dia 10 / dia 20) são aplicadas aqui."""
    tipo = r.get("tipo", "diaria")
    freq = r.get("frequencia", tipo)
    m = meta(r)
    L = []
    if tipo == "diretor":
        if freq == "quinzenal":
            L = [(fim - timedelta(days=5), "lembrete"), (fim, "cobranca")]
        elif freq == "semestral":
            L = [(em(fim.date().replace(day=1), "10:00"), "lembrete"),
                 (em(fim.date().replace(day=15), "10:00"), "cobranca")]
        else:
            L = [(em(fim.date().replace(day=20), "10:00"), "lembrete"),
                 (em(fim.date().replace(day=25), "10:00"), "cobranca")]
        # depois: uma vez por semana até marcar Feito (até 5 semanas)
        L += [(fim + timedelta(days=7 * k), "alerta") for k in range(0, 5)]
    elif freq == "diaria":
        L = [(fim - timedelta(minutes=30), "lembrete"), (fim, "cobranca"),
             (fim + timedelta(minutes=30), "alerta"), (fim + timedelta(minutes=60), "alerta")]
    elif freq == "semanal" and len(r.get("dias", [])) > 1:
        # lembrete no dia às 10:00 (se o prazo for depois), cobrança no prazo, alerta no dia seguinte 10:00
        dia = fim.date()
        if em(dia, "10:00") < fim:
            L.append((em(dia, "10:00"), "lembrete"))
        L.append((fim, "cobranca"))
        L.append((em(dia + timedelta(days=1), "10:00"), "alerta"))
    elif freq == "semanal":
        dia = fim.date()
        L = [(em(dia - timedelta(days=1), "10:00"), "lembrete")]
        if em(dia, "10:00") < fim:
            L.append((em(dia, "10:00"), "lembrete"))
        L.append((fim, "cobranca"))
        domingo = dia + timedelta(days=6 - dia.weekday())
        k = dia + timedelta(days=1)
        while k <= domingo:
            L.append((em(k, "10:00"), "alerta"))
            k += timedelta(days=1)
    elif freq == "quinzenal":
        dia = fim.date()
        L = [(em(dia - timedelta(days=5), "10:00"), "lembrete"), (fim if fim.time() != time(23, 59) else em(dia, "10:00"), "cobranca")]
        for k in range(1, 6):
            L.append((em(dia + timedelta(days=k), "10:00"), "alerta"))
    else:  # mensal
        ult = fim.date()
        ini = ult.replace(day=1)
        if feitos == 0:
            L.append((em(ini.replace(day=10), "10:00"), "lembrete"))
        if feitos * 2 < m or (m == 1 and feitos == 0):
            L.append((em(ini.replace(day=20), "10:00"), "cobranca"))
        d = ini.replace(day=25)
        while d <= ult:
            if (ult - d).days <= 1:  # 2 últimos dias: alerta de manhã e à tarde
                L += [(em(d, "10:00"), "alerta"), (em(d, "16:00"), "alerta")]
            else:
                L.append((em(d, "10:00"), "cobranca"))
            d += timedelta(days=1)
    vistos, saida = set(), []
    for dt, nv in sorted(L):
        dt = ajustar_silencio(dt)
        if (dt, nv) not in vistos:
            vistos.add((dt, nv))
            saida.append((dt, nv))
    return saida


# ---------------- textos ----------------
def nome_topico(chave: str) -> str:
    return (cfg().get("nomes_topicos", {}) or {}).get(chave, chave)


def situacao(r: dict, feitos: int) -> str:
    m = meta(r)
    if m <= 1:
        return "pendente"
    return f"{feitos} de {m} (falta {m - feitos})"


def texto_cobranca(r: dict, nivel: str, rotulo: str, fim: datetime, feitos: int) -> str:
    prazo = (f"hoje às {fim:%H:%M}" if fim.date() == B.hoje() else
             f"{NOMES_DIA[fim.weekday()]} {fim:%d/%m} às {fim:%H:%M}")
    if fim < datetime.now(B.FUSO):
        prazo = f"venceu {fim:%d/%m} às {fim:%H:%M}"
    if r.get("tipo") in ("mensal", "quinzenal") and fim.time() == time(23, 59):
        prazo = f"até {fim:%d/%m}"
    onde = (f"Poste a evidência no tópico <b>{B.esc(nome_topico(r['topico']))}</b>"
            + (f" e toque em <b>{B.esc(r['botao'])}</b>" if r.get("botao") and sum(
                1 for x in rotinas() if x.get("topico") == r.get("topico") and x.get("tipo") != "diretor") > 1 else "")
            + ", ou toque em Feito abaixo.") if r.get("tipo") != "diretor" else "Quando concluir, toque em Feito."
    if nivel == "lembrete":
        L = [f"⏰ <b>{B.esc(r['nome'])}</b>", "",
             f"Período: {B.esc(rotulo)} · prazo {prazo}"]
        if meta(r) > 1:
            L.append(f"Situação: {situacao(r, feitos)}")
        L += ["", onde]
        if r.get("marcar_no_lembrete") and r.get("marcar"):
            L += ["", B.marcacoes(r["marcar"])]
        return "\n".join(L)
    L = [f"🚨🚨 <b>{B.esc(r['nome'].upper())}</b> 🚨🚨", "",
         f"Período: {B.esc(rotulo)} · prazo {prazo}",
         f"Situação: {situacao(r, feitos)}", "", onde]
    marcar = r.get("marcar", cfg().get("marcar", []))
    if marcar and r.get("tipo") != "diretor":
        L += ["", B.marcacoes(marcar)]
    return "\n".join(L)


def texto_agrupado(topico: str, itens) -> tuple[str, InlineKeyboardMarkup | None]:
    nivel = max((it[1] for it in itens), key=lambda n: NIVEL_ORDEM[n])
    titulo = f"PENDÊNCIAS – {nome_topico(topico).upper()}"
    L = [f"⏰ <b>{B.esc(titulo)}</b>" if nivel == "lembrete" else f"🚨🚨 <b>{B.esc(titulo)}</b> 🚨🚨", ""]
    for r, nv, rotulo, fim, feitos, pchave in itens:
        prazo = f"até {fim:%d/%m}" if fim.time() == time(23, 59) else f"prazo {fim:%d/%m %H:%M}"
        if fim < datetime.now(B.FUSO):
            prazo = f"venceu {fim:%d/%m %H:%M}" if fim.time() != time(23, 59) else f"venceu {fim:%d/%m}"
        L.append(f"• <b>{B.esc(r.get('nome_curto', r['nome']))}</b>: {situacao(r, feitos)} · {prazo}")
    L += ["", "Poste a evidência aqui e toque no botão do que foi postado, ou toque em Feito abaixo."]
    if nivel != "lembrete":
        marcar = itens[0][0].get("marcar", cfg().get("marcar", []))
        if marcar:
            L += ["", B.marcacoes(marcar)]
        kb = InlineKeyboardMarkup([[InlineKeyboardButton(f"✅ Feito: {r.get('nome_curto', r['nome'])[:28]}",
                                                         callback_data=f"bf|{r['id']}|{pchave}")]
                                   for r, _, _, _, _, pchave in itens])
        return "\n".join(L), kb
    # lembrete: só marca quem pediu para ser marcado também no lembrete (ex.: nutrição)
    quem = []
    for r, *_ in itens:
        if r.get("marcar_no_lembrete"):
            quem += [m for m in r.get("marcar", []) if m not in quem]
    if quem:
        L += ["", B.marcacoes(quem)]
    return "\n".join(L), None


def botao_feito(r: dict, pchave: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("✅ Feito", callback_data=f"bf|{r['id']}|{pchave}")]])


# ---------------- ciclo (roda a cada rodada / 5 min) ----------------
async def tick(context):
    if not cfg().get("ativo", True) or not rotinas() or not topicos():
        return  # só começa depois que algum tópico do bar for configurado com /topico_bar
    bot = context.bot
    agora = datetime.now(B.FUSO)
    d = dados()
    ultima = d.get("ultimo_tick")
    desde = datetime.fromisoformat(ultima) if ultima else agora - timedelta(minutes=10)
    desde = max(desde, agora - timedelta(hours=6))  # rodada muito atrasada não despeja tudo
    try:  # 20/12: fotos que o Gemini não conseguiu ler na hora
        await processar_fila_leitura(bot)
    except Exception:
        B.log.info("Bar: fila de leitura falhou", exc_info=True)
    d = dados()
    g = B.CFG.get("gestor_chat_id")
    fila = {}
    privado = []
    inicio = datetime.fromisoformat(d.setdefault("inicio", agora.isoformat(timespec="seconds")))

    for r in rotinas():
        for pchave, fim, rotulo in {periodo(r, agora), periodo_anterior(r, agora)}:
            if fim < inicio:  # períodos que venceram antes do robô do bar começar não são cobrados
                continue
            feitos = len(entregas(d, r["id"], pchave))
            if feitos >= meta(r):
                await checar_palavra(bot, d, r, pchave, fim, agora, desde)
                continue
            devidos = [(dt, nv) for dt, nv in marcos(r, pchave, fim, feitos) if desde < dt <= agora]
            if not devidos:
                continue
            dt, nivel = max(devidos, key=lambda x: (x[0], NIVEL_ORDEM[x[1]]))
            marca = f"{r['id']}|{pchave}|{dt:%Y-%m-%dT%H:%M}|{nivel}"
            if marca in d["enviados"]:
                continue
            d["enviados"][marca] = agora.date().isoformat()
            if r.get("tipo") == "diretor":
                await B.enviar(bot, g, texto_cobranca(r, nivel, rotulo, fim, feitos),
                               reply_markup=botao_feito(r, pchave))
                continue
            if r["topico"] not in topicos() and "general" not in topicos():
                continue  # tópico ainda não configurado
            item = (r, nivel, rotulo, fim, feitos, pchave)
            chave_cg = f"{r['id']}|{pchave}"
            if nivel == "lembrete":
                if cfg().get("lembrete_no_grupo", True) and chave_cg not in d["cobrado_grupo"]:
                    fila.setdefault(r["topico"], []).append(item)
            elif chave_cg in d["cobrado_grupo"] and cfg().get("cobrar_grupo_uma_vez", True):
                privado.append(item)  # já cobrado no grupo: as próximas cobranças vão só para o gestor
            else:
                fila.setdefault(r["topico"], []).append(item)

    # uma mensagem por tópico (várias pendências do mesmo tópico saem juntas)
    for topico, itens in fila.items():
        chat, top = destino(topico)
        if len(itens) == 1:
            r, nivel, rotulo, fim, feitos, pchave = itens[0]
            kb = botao_feito(r, pchave) if nivel != "lembrete" else None
            m = await B.enviar(bot, chat, texto_cobranca(r, nivel, rotulo, fim, feitos), message_thread_id=top,
                               **({"reply_markup": kb} if kb else {}))
        else:
            texto, kb = texto_agrupado(topico, itens)
            m = await B.enviar(bot, chat, texto, message_thread_id=top, **({"reply_markup": kb} if kb else {}))
        try:
            link = link_msg(m) if m is not None else ""
        except Exception:
            link = ""
        for r, nivel, _, _, _, pchave in itens:
            if nivel != "lembrete":
                d["cobrado_grupo"][f"{r['id']}|{pchave}"] = {"em": agora.date().isoformat(), "link": link}

    # cobranças seguintes: só no privado do gestor, numa mensagem só, com o botão Feito de cada uma
    if privado and g:
        L = ["🚨🚨 <b>BAR – CONTINUA PENDENTE</b> 🚨🚨", "",
             "<i>Já cobrado 1 vez no grupo. As próximas cobranças vêm só para você.</i>", ""]
        for r, nivel, rotulo, fim, feitos, pchave in privado:
            prazo = f"venceu {fim:%d/%m}" if fim.time() == time(23, 59) else f"venceu {fim:%d/%m %H:%M}"
            if fim > agora:
                prazo = f"até {fim:%d/%m}" if fim.time() == time(23, 59) else f"prazo {fim:%d/%m %H:%M}"
            link = d["cobrado_grupo"].get(f"{r['id']}|{pchave}", {}).get("link")
            ver = f" · <a href=\"{link}\">ver cobrança</a>" if link else ""
            L.append(f"• <b>{B.esc(r.get('nome_curto', r['nome']))}</b> ({B.esc(rotulo)}): "
                     f"{situacao(r, feitos)} · {prazo} · {B.esc(nome_topico(r['topico']))}{ver}")
        kb = InlineKeyboardMarkup([[InlineKeyboardButton(f"✅ Feito: {r.get('nome_curto', r['nome'])[:22]}",
                                                         callback_data=f"bf|{r['id']}|{pchave}"),
                                    InlineKeyboardButton("📣 Reenviar no grupo", callback_data=f"bg|{r['id']}|{pchave}")]
                                   for r, _, _, _, _, pchave in privado])
        reenv = d.setdefault("reenvio", {})
        for r, nivel, rotulo, fim, feitos, pchave in privado:
            reenv[f"{r['id']}|{pchave}"] = {"fim": fim.isoformat(), "rotulo": rotulo}
        d["reenvio"] = dict(list(reenv.items())[-60:])
        await B.enviar(bot, g, "\n".join(L), reply_markup=kb)

    await lembrar_classificacao(bot, d, agora)
    await farol_programado(bot, d, agora, desde)
    await resumo_noite(bot, d, agora, desde)
    d["ultimo_tick"] = agora.isoformat(timespec="seconds")
    gravar(d)


async def complemento(bot, msg, cands, texto: str):
    """Mensagem curta que traz a palavra obrigatória de uma rotina (ex.: chopp no desperdício).
    Vale para o registro daquele dia: o robô não cobra mais a palavra e agradece."""
    quando = msg.date.astimezone(B.FUSO) if msg.date else datetime.now(B.FUSO)
    quem = msg.from_user.full_name if msg.from_user else "?"
    for r in cands:
        palavra = r.get("palavra_obrigatoria")
        if not palavra or B.normalizar(palavra) not in B.normalizar(texto):
            continue
        d = dados()
        pchave, _, rotulo = periodo(r, quando_referencia(texto, quando))
        d.setdefault("complementos", {}).setdefault(f"{r['id']}|{pchave}", []).append(
            {"quem": quem, "em": quando.isoformat(timespec="minutes"), "texto": texto[:300]})
        gravar(d)
        await agradecer(bot, msg.chat.id, msg.message_thread_id if msg.is_topic_message else None, msg.message_id,
                        f"Anotado, {B.esc(quem.split(' ')[0])}! 🙌\n"
                        f"<b>{B.esc(palavra.capitalize())}</b> incluído em <b>{B.esc(r.get('nome_curto', r['nome']))}</b>"
                        f" ({B.esc(rotulo)}) ✅")
        return True
    return False


async def checar_palavra(bot, d, r, pchave, fim, agora, desde):
    """Ex.: desperdício entregue sem 'chopp' → avisa uma vez, no prazo."""
    palavra = r.get("palavra_obrigatoria")
    if not palavra or not (desde < fim <= agora):
        return
    marca = f"{r['id']}|{pchave}|palavra"
    if marca in d["enviados"]:
        return
    alvo = B.normalizar(palavra)
    if any(alvo in B.normalizar(e.get("texto", "")) for e in entregas(d, r["id"], pchave)):
        return
    if any(alvo in B.normalizar(c.get("texto", "")) for c in d.get("complementos", {}).get(f"{r['id']}|{pchave}", [])):
        return
    d["enviados"][marca] = agora.date().isoformat()
    chat, top = destino(r["topico"])
    kb = InlineKeyboardMarkup([[InlineKeyboardButton(f"🚫 Hoje não teve desperdício de {palavra}",
                                                     callback_data=f"bp|{r['id']}|{pchave}")]])
    await B.enviar(bot, chat, f"⚠️ <b>{B.esc(r['nome'])}</b>\n\nO registro de hoje não menciona "
                              f"<b>{B.esc(palavra)}</b>, que é obrigatório. Complete o registro, por favor: "
                              f"escreva aqui no tópico (ex.: <i>1l {B.esc(palavra)} Brahma</i>) ou, se não houve, "
                              f"toque no botão.\n\n"
                              + B.marcacoes(r.get("marcar", cfg().get("marcar", []))),
                   message_thread_id=top, reply_markup=kb)


async def botao_palavra(update: Update, context):
    """Botão 'Hoje não teve desperdício de chopp': vale como complemento do registro do dia."""
    q = update.callback_query
    _, rid, pchave = q.data.split("|", 2)
    r = next((x for x in rotinas() if x["id"] == rid), None)
    if not r:
        await q.answer("Rotina não encontrada.")
        return
    palavra = r.get("palavra_obrigatoria", "")
    quem = q.from_user.full_name if q.from_user else "?"
    d = dados()
    d.setdefault("complementos", {}).setdefault(f"{rid}|{pchave}", []).append(
        {"quem": quem, "em": datetime.now(B.FUSO).isoformat(timespec="minutes"),
         "texto": f"sem desperdício de {palavra} (botão)"})
    gravar(d)
    await q.answer("Anotado! ✅")
    try:
        await q.edit_message_text(
            B.limpar_texto(f"✅ <b>{B.esc(r.get('nome_curto', r['nome']))}</b> – {B.esc(pchave[-5:][3:] + '/' + pchave[5:7]) if len(pchave) == 10 else B.esc(pchave)}\n"
                           f"Sem desperdício de <b>{B.esc(palavra)}</b> no dia, informado por {B.esc(quem.split(' ')[0])}. Obrigado!"),
            parse_mode=ParseMode.HTML)
    except Exception:
        pass


# ---------------- registro das evidências ----------------
def link_msg(msg) -> str:
    cid = str(msg.chat.id)
    base = cid[4:] if cid.startswith("-100") else cid.lstrip("-")
    link = f"https://t.me/c/{base}/{msg.message_id}"
    if msg.is_topic_message and msg.message_thread_id:
        link += f"?thread={msg.message_thread_id}"
    return link


def periodo_entrega(r: dict, d: dict | None, quando: datetime, postada: datetime | None):
    """Período em que a entrega conta. Rotina de vários dias (ex.: seg/qua/sex): postagem logo DEPOIS
    do prazo (até 'tolerancia_atraso_horas', padrão 12 h) conta para o período que acabou de vencer,
    não para o próximo. Atraso maior: escrever a data na legenda (ex.: "Auditoria 25/11")."""
    pchave, fim, rotulo = periodo(r, quando)
    multi = r.get("tipo") == "semanal" and len(r.get("dias", [])) > 1
    if multi and postada and quando == postada:
        pch_a, fim_a, rot_a = periodo(r, prazo_anterior(r, fim))
        if fim_a < postada:
            if postada - fim_a <= timedelta(hours=float(cfg().get("tolerancia_atraso_horas", 12))):
                return pch_a, fim_a, rot_a
    return pchave, fim, rotulo


def registrar(d: dict, r: dict, quando: datetime, quem: str, via: str, link: str = "", texto: str = "",
              postada: datetime | None = None):
    """'quando' = momento que define o período (data citada ou hora da postagem)."""
    pchave, fim, rotulo = periodo_entrega(r, d, quando, postada)
    ev = {"rotina": r["id"], "periodo": pchave, "em": (postada or quando).isoformat(timespec="minutes"),
          "quem": quem, "via": via, "link": link, "texto": texto[:300]}
    if postada and postada > fim:
        ev["fora_do_prazo"] = True
    d["evid"].append(ev)
    return pchave, rotulo


_OBRIGADO = ["Obrigado, {n}!", "Valeu, {n}!", "Show, {n}, obrigado!", "Obrigado pelo capricho, {n}!",
             "Muito bom, {n}, valeu!"]


def texto_obrigado(r: dict, rotulo: str, feitos: int, quem: str) -> str:
    """Agradecimento depois de uma entrega (emoji no fim da linha por causa do Telegram do Pedro)."""
    import random
    n = B.esc((quem or "equipe").split(" ")[0])
    L = [f"{random.choice(_OBRIGADO).format(n=n)} 🙌",
         f"<b>{B.esc(r.get('nome_curto', r['nome']))}</b> registrado ({B.esc(rotulo)}) ✅"]
    m = meta(r)
    if m > 1:
        L.append(f"Meta batida: {feitos} de {m} 🎯" if feitos >= m else f"Andamento: {feitos} de {m} – falta {m - feitos}")
    return "\n".join(L)


async def agradecer(bot, chat, thread, msg_id, texto, kb=None):
    """Reação na foto/mensagem entregue + mensagem de agradecimento respondendo a ela."""
    if not cfg().get("agradecer", True):
        return
    from types import SimpleNamespace
    await B.reagir(bot, SimpleNamespace(chat=SimpleNamespace(id=chat), message_id=msg_id), cfg().get("reacao", "🙏"))
    return await B.enviar(bot, chat, texto, message_thread_id=thread or None, reply_to_message_id=msg_id,
                          **({"reply_markup": kb} if kb else {}))


def ligar_msg(d: dict, chat, mid, link: str):
    """Liga uma mensagem (a postagem ou o agradecimento do robô) à entrega, para o /apagar desfazer."""
    if mid is None or not link:
        return
    m = d.setdefault("msg_evid", {})
    m[f"{chat}:{mid}"] = link
    if len(m) > 400:
        d["msg_evid"] = dict(list(m.items())[-400:])


ULTIMO_LINK_DESFEITO = []


def desfazer(chat, mid) -> list[str]:
    """/apagar respondendo à postagem ou ao agradecimento: tira a entrega registrada."""
    d = dados()
    link = d.get("msg_evid", {}).get(f"{chat}:{mid}")
    if not link:
        return []
    ULTIMO_LINK_DESFEITO[:] = [link]
    tirou = [e for e in d["evid"] if e.get("link") == link]
    d["evid"] = [e for e in d["evid"] if e.get("link") != link]
    d["msg_evid"] = {k: v for k, v in d.get("msg_evid", {}).items() if v != link}
    gravar(d)
    saida = []
    for e in tirou:
        r = rot(e["rotina"])
        saida.append(f"{r.get('nome_curto', r['nome']) if r else e['rotina']} ({e['periodo']}) – {e.get('quem', '?')}")
    return saida


def msg_da_postagem(link: str):
    """'https://t.me/c/999/9?thread=11' → 9"""
    try:
        return int(link.split("?")[0].rstrip("/").split("/")[-1])
    except Exception:
        return None


def data_citada(texto: str, postada: datetime):
    """Data escrita na postagem ("relatório 22/11", "ref. 22/11/26", "de ontem").
    Só vale data passada e recente (até 'dias_data_citada' dias, padrão 35)."""
    import re as _re
    t = B.normalizar(texto or "").lower()
    hoje = postada.date()
    achou = None
    m = _re.search(r"(?<!\d)(\d{1,2})\s*[/.\-]\s*(\d{1,2})(?:\s*[/.\-]\s*(\d{2,4}))?(?!\d)", t)
    if m:
        dia, mes = int(m.group(1)), int(m.group(2))
        ano = int(m.group(3)) if m.group(3) else hoje.year
        if ano < 100:
            ano += 2000
        try:
            achou = date(ano, mes, dia)
            if not m.group(3) and achou > hoje:  # "28/12" escrito em janeiro = ano passado
                achou = date(ano - 1, mes, dia)
        except ValueError:
            achou = None
    elif _re.search(r"\b(1a|1|primeira)\s*quinzena\b", t):
        return quinzena_ref(postada, "Q1").date()
    elif _re.search(r"\b(2a|2|segunda)\s*quinzena\b", t):
        return quinzena_ref(postada, "Q2").date()
    elif _re.search(r"\banteontem\b", t):
        achou = hoje - timedelta(days=2)
    elif _re.search(r"\bontem\b", t):
        achou = hoje - timedelta(days=1)
    if not achou or achou > hoje or (hoje - achou).days > int(cfg().get("dias_data_citada", 35)):
        return None
    return achou


def quinzena_ref(postada: datetime, q: str) -> datetime:
    """Dia de referência da quinzena escolhida. '2ª quinzena' dita até o dia 15 = a do mês passado."""
    d = postada.date()
    if q == "Q1":
        ref = d.replace(day=1)
    elif d.day > 15:
        ref = d.replace(day=16)
    else:
        ref = (d.replace(day=1) - timedelta(days=1)).replace(day=16)
    return datetime.combine(ref, time(12, 0), tzinfo=B.FUSO)


def kb_quinzena(r: dict, pchave: str, post_mid) -> InlineKeyboardMarkup | None:
    """Botão para trocar a quinzena de uma entrega quinzenal (ex.: evidência atrasada da 1ª)."""
    if r.get("tipo") != "quinzenal" or not post_mid or not pchave.endswith(("-Q1", "-Q2")):
        return None
    outra = "Q2" if pchave.endswith("Q1") else "Q1"
    return InlineKeyboardMarkup([[InlineKeyboardButton(
        f"↔️ Era da {'1ª' if outra == 'Q1' else '2ª'} quinzena", callback_data=f"bq|{r['id']}|{post_mid}|{outra}")]])


def mover_quinzena(d: dict, rid: str | None, link: str, q: str):
    """Passa a(s) entrega(s) daquela postagem para a quinzena q. Devolve (rotina, pchave, rotulo) ou None."""
    feito = None
    for ev in d["evid"]:
        r = rot(ev["rotina"])
        if ev.get("link") != link or not r or r.get("tipo") != "quinzenal" or (rid and ev["rotina"] != rid):
            continue
        postada = datetime.fromisoformat(ev["em"])
        pchave, fim, rotulo = periodo(r, quinzena_ref(postada, q))
        ev["periodo"] = pchave
        ev.pop("fora_do_prazo", None)
        if postada > fim:
            ev["fora_do_prazo"] = True
        feito = (r, pchave, rotulo)
    return feito


async def botao_quinzena(update: Update, context):
    """↔️ Era da 1ª/2ª quinzena (no agradecimento de uma entrega quinzenal)."""
    q = update.callback_query
    _, rid, post_mid, alvo = q.data.split("|", 3)
    d = dados()
    link = (d.get("msg_evid") or {}).get(f"{q.message.chat.id}:{post_mid}")
    res = mover_quinzena(d, rid, link, alvo) if link else None
    if not res:
        await q.answer("Não achei essa entrega.", show_alert=True)
        return
    gravar(d)
    r, pchave, rotulo = res
    await q.answer(f"Passei para a {rotulo} ✅")
    ev = next((e for e in d["evid"] if e.get("link") == link and e["rotina"] == rid), {})
    try:
        await q.edit_message_text(B.limpar_texto(texto_obrigado(r, rotulo, len(entregas(d, rid, pchave)), ev.get("quem", ""))
                                                 + ("\n<i>Entregue depois do prazo dessa quinzena.</i>" if ev.get("fora_do_prazo") else "")),
                                  parse_mode=ParseMode.HTML, reply_markup=kb_quinzena(r, pchave, post_mid))
    except Exception:
        pass


async def cmd_quinzena(update: Update, context):
    """/quinzena 1 ou /quinzena 2, respondendo à foto (ou ao agradecimento do robô): troca a quinzena da entrega."""
    msg = update.effective_message
    arg = (context.args[0] if context.args else "").strip().lower()
    alvo = "Q1" if arg in ("1", "1a", "1ª", "primeira") else "Q2" if arg in ("2", "2a", "2ª", "segunda") else None
    if not msg.reply_to_message or not alvo:
        await msg.reply_text("Responda à foto da entrega com /quinzena 1 ou /quinzena 2.")
        return
    d = dados()
    link = (d.get("msg_evid") or {}).get(f"{msg.chat.id}:{msg.reply_to_message.message_id}")
    res = mover_quinzena(d, None, link, alvo) if link else None
    if not res:
        await msg.reply_text("Não achei entrega quinzenal ligada a essa mensagem.")
        return
    gravar(d)
    await B.reagir(context.bot, msg, "👍")
    await msg.reply_text(f"✅ {res[0].get('nome_curto', res[0]['nome'])}: passei para a {res[2]}.")


def quando_referencia(texto: str, postada: datetime) -> datetime:
    """Momento que vale para a entrega: a data citada no texto (meio-dia) ou a hora da postagem."""
    d = data_citada(texto, postada)
    if d and d != postada.date():
        return datetime.combine(d, time(12, 0), tzinfo=B.FUSO)
    return postada


def vale_como_evidencia(msg) -> bool:
    if msg.photo or msg.video or msg.document:
        return True
    texto = (msg.text or "").strip()
    return len(texto) >= int(cfg().get("min_caracteres_texto", 40))


async def on_mensagem(update: Update, context) -> bool:
    """Mensagem em grupo: se for num tópico do bar, trata. Devolve True se era do bar."""
    msg = update.effective_message
    if not msg or not topicos() or not no_grupo_bar(msg.chat.id):
        return False
    chave = chave_do_topico(msg.chat.id, msg.message_thread_id if msg.is_topic_message else 0)
    if not chave:
        return True
    cands = [r for r in rotinas() if r.get("topico") == chave and r.get("tipo") != "diretor"]
    if not cands:
        return True
    # complemento obrigatório escrito depois (ex.: "1l chopp Brahma" no desperdício): junta ao registro do dia
    texto0 = (msg.text or msg.caption or "").strip()
    lidos_txt = []
    if texto0 and not msg.photo and chave in (cfg().get("ler_itens_topicos") or ["desperdicio", "contagens", "producao"]):
        lidos_txt = itens_do_texto(texto0)  # 20/12: "3,5l chopp Brahma" escrito também vai para a planilha
    if not vale_como_evidencia(msg):
        if texto0:
            await complemento(context.bot, msg, cands, texto0)
        if lidos_txt:
            await _anotar_itens(context.bot, _meta(msg, chave, cands, texto0), lidos_txt, origem="texto")
        return True
    if msg.photo and chave in (cfg().get("ler_itens_topicos") or ["desperdicio", "contagens", "producao"]) \
            and B.VISAO.disponivel() and cfg().get("ler_foto", True):
        import asyncio  # 19/12: lê itens e quantidades da foto (cada foto do álbum também)
        asyncio.create_task(_ler_itens_foto(context.bot, msg, chave, cands, texto0))
    if msg.media_group_id:  # álbum: só a 1ª foto conta
        d = dados()
        if msg.media_group_id in d.get("albuns", {}):
            return True
        d.setdefault("albuns", {})[msg.media_group_id] = B.hoje().isoformat()
        d["albuns"] = dict(list(d["albuns"].items())[-50:])
        gravar(d)
    quando = msg.date.astimezone(B.FUSO) if msg.date else datetime.now(B.FUSO)
    quem = msg.from_user.full_name if msg.from_user else "?"
    texto = (msg.text or msg.caption or "").strip()
    d = dados()
    if len(cands) == 1:
        r = cands[0]
        pchave, rotulo = registrar(d, r, quando_referencia(texto, quando), quem, "postagem", link_msg(msg),
                                   texto, postada=quando)
        gravar(d)
        ligar_msg(d, msg.chat.id, msg.message_id, link_msg(msg))
        if cfg().get("agradecer", True):
            m = await agradecer(context.bot, msg.chat.id, msg.message_thread_id if msg.is_topic_message else None,
                                msg.message_id, texto_obrigado(r, rotulo, len(entregas(d, r["id"], pchave)), quem),
                                kb_quinzena(r, pchave, msg.message_id))
            ligar_msg(d, msg.chat.id, getattr(m, "message_id", None), link_msg(msg))
        else:
            await B.reagir(context.bot, msg)
        gravar(d)
        return True
    d["classificar"][str(msg.message_id)] = {
        "chat": msg.chat.id, "thread": msg.message_thread_id if msg.is_topic_message else 0,
        "uid": msg.from_user.id if msg.from_user else 0, "quem": quem,
        "em": quando.isoformat(timespec="minutes"), "texto": texto[:300], "link": link_msg(msg), "lembrado": False}
    gravar(d)
    # opções: as rotinas do tópico e, depois, tudo o que está pendente no bar (de qualquer tópico),
    # porque às vezes postam no tópico errado (ex.: reunião com a nutrição no tópico de treinamentos)
    opcoes = list(cands)
    for r in sorted(rotinas(), key=lambda x: x.get("nome_curto", x["nome"])):
        if r in opcoes or r.get("tipo") == "diretor":
            continue
        pch, _, _ = periodo(r, quando_referencia(texto, quando))
        if len(entregas(d, r["id"], pch)) < meta(r):
            opcoes.append(r)
    opcoes = opcoes[:int(cfg().get("max_opcoes_classificar", 16))]
    bt = lambda r: InlineKeyboardButton(r.get("botao") or r.get("nome_curto") or r["nome"][:30],
                                        callback_data=f"bc|{msg.message_id}|{r['id']}")
    rot_q = lambda r, q: InlineKeyboardButton(f"{r.get('botao') or r.get('nome_curto') or r['nome'][:24]} · {q[1]}ª quinzena",
                                             callback_data=f"bc|{msg.message_id}|{r['id']}|{q}")
    botoes = []
    for r in opcoes:
        if r in cands:  # do tópico: uma por linha, no topo (quinzenal: 1ª e 2ª quinzena)
            botoes.append([rot_q(r, "Q1"), rot_q(r, "Q2")] if r.get("tipo") == "quinzenal" else [bt(r)])
    outras = [r for r in opcoes if r not in cands]             # demais pendências: duas por linha
    botoes += [[bt(r) for r in outras[i:i + 2]] for i in range(0, len(outras), 2)]
    botoes.append([InlineKeyboardButton("❌ Não é entrega", callback_data=f"bc|{msg.message_id}|-")])
    m = await B.enviar(context.bot, msg.chat.id, "📌 O que foi postado? Toque na opção certa:",
                       message_thread_id=msg.message_thread_id if msg.is_topic_message else None,
                       reply_to_message_id=msg.message_id, reply_markup=InlineKeyboardMarkup(botoes))
    if msg.photo and m is not None and B.VISAO.disponivel() and cfg().get("ler_foto", True):
        import asyncio
        asyncio.create_task(_sugerir_pela_foto(context.bot, msg, m, cands, botoes, texto))
    return True


async def _sugerir_pela_foto(bot, msg, pergunta, cands, botoes, texto):
    """19/12: o robô olha a foto e põe no topo a rotina que ela parece comprovar (a pessoa só confirma).
    Se for checklist com itens NÃO conformes ou data diferente de hoje, avisa logo abaixo."""
    try:
        f = await bot.get_file(msg.photo[-1].file_id)
        r = await B.VISAO.classificar_bar(bytes(await f.download_as_bytearray()),
                                          {x["id"]: x["nome"] for x in cands}, texto)
        if not r:
            return
        if str(msg.message_id) not in dados()["classificar"]:
            return  # já responderam
        if r.get("rotina"):
            rr = rot(r["rotina"])
            nome = rr.get("botao") or rr.get("nome_curto") or rr["nome"]
            topo = ([[InlineKeyboardButton(f"✅ É {nome} · {q[1]}ª quinzena"[:60],
                                           callback_data=f"bc|{msg.message_id}|{rr['id']}|{q}")
                      for q in ("Q1", "Q2")]] if rr.get("tipo") == "quinzenal" else
                    [[InlineKeyboardButton(f"✅ É {nome}"[:60], callback_data=f"bc|{msg.message_id}|{rr['id']}")]])
            txt = (f"🤖 Pela foto, parece <b>{B.esc(rr['nome'])}</b>"
                   + (f" ({B.esc(r['resumo'])})" if r.get("resumo") else "")
                   + ".\nSe for isso, toque em ✅. Se não, escolha a opção certa:")
            await bot.edit_message_text(B.limpar_texto(txt), chat_id=pergunta.chat.id, message_id=pergunta.message_id,
                                        parse_mode=ParseMode.HTML, reply_markup=InlineKeyboardMarkup(topo + botoes))
        avisos = []
        duvida_data = None
        hoje_ = B.hoje()
        dif = B.VISAO.dias_de_diferenca(r.get("data"), hoje_)
        if dif:  # 19/12: ignora o ano (leitura de papel erra) e respeita a frequência da rotina
            tol = {"diaria": 1, "semanal": 7, "quinzenal": 16, "mensal": 31}.get(
                rot(r["rotina"]).get("tipo") if r.get("rotina") else "", 1)
            if dif[1] > tol:  # 19/12: na dúvida, pergunta em vez de afirmar
                duvida_data = dif[0]
        if r.get("nao_conformes"):
            avisos.append("⚠️ Itens <b>não conformes</b> no checklist:\n" +
                          "\n".join(f"• {B.esc(x)}" for x in r["nao_conformes"]))
        if avisos and cfg().get("avisar_nao_conformes", True):
            await B.enviar(bot, msg.chat.id, "🤖 " + "\n".join(avisos),
                           message_thread_id=msg.message_thread_id if msg.is_topic_message else None,
                           reply_to_message_id=msg.message_id)
        if duvida_data and cfg().get("avisar_nao_conformes", True):
            await B.enviar(bot, msg.chat.id,
                           f"🤖 📅 Li no documento a data <b>{duvida_data:%d/%m}</b>, mas hoje é {hoje_:%d/%m}. Está certo?",
                           message_thread_id=msg.message_thread_id if msg.is_topic_message else None,
                           reply_to_message_id=msg.message_id,
                           reply_markup=InlineKeyboardMarkup([[
                               InlineKeyboardButton(f"📅 Sim, é de {duvida_data:%d/%m}", callback_data="bd|s"),
                               InlineKeyboardButton("✅ Não, é de hoje", callback_data="bd|n")]]))
    except Exception:
        B.log.info("Bar: leitura da foto falhou", exc_info=True)


async def botao_duvida_data(update: Update, context):
    """19/12: resposta à dúvida da data lida no documento."""
    q = update.callback_query
    await q.answer()
    try:
        if q.data.endswith("|n"):
            await q.edit_message_text("✅ Obrigado! Data de hoje confirmada (li errado no papel).")
        else:
            await q.edit_message_text(B.limpar_texto(
                (q.message.text or "").split(" Está certo?")[0].replace("🤖 📅 Li no documento a data", "📅 Documento com data")
                + f" – confirmado por {B.esc(q.from_user.first_name or '')}. Lembre de postar o registro do dia."),
                parse_mode=ParseMode.HTML)
    except Exception:
        pass


_SEM_LEITURA = None


def _sem():
    global _SEM_LEITURA
    import asyncio
    if _SEM_LEITURA is None:
        _SEM_LEITURA = asyncio.Semaphore(1)
    return _SEM_LEITURA


async def _ler_file(bot, file_id, nome_rot, texto):
    """Uma leitura por vez, com folga entre elas (o Gemini grátis aceita poucas por minuto)."""
    import asyncio
    async with _sem():
        f = await bot.get_file(file_id)
        itens = await B.VISAO.ler_itens(bytes(await f.download_as_bytearray()), nome_rot, texto)
        await asyncio.sleep(int(cfg().get("folga_leitura_seg", 7)))
        return itens


async def _anotar_itens(bot, meta: dict, itens: list[dict], origem: str = "foto"):
    d = dados()
    d.setdefault("itens_lidos", []).append({
        "em": meta["em"], "topico": meta["chave"], "quem": meta["quem"], "link": meta["link"],
        "texto": (meta.get("texto") or "")[:200], "itens": itens, "origem": origem})
    corte = (datetime.fromisoformat(meta["em"]) - timedelta(days=120)).isoformat()
    d["itens_lidos"] = [x for x in d["itens_lidos"] if x["em"] >= corte]
    gravar(d)
    fmt = lambda q: (f"{q:.3f}".rstrip("0").rstrip(".")).replace(".", ",")
    tit = "🤖 <b>Anotei da foto</b>:" if origem == "foto" else "🤖 <b>Anotei</b>:"
    L = [tit] + [f"• {B.esc(x['item'])}: <b>{fmt(x['quantidade'])}</b> {B.esc(x['unidade'])}"
                 + (f" · validade {B.esc(x['validade'])}" if x.get("validade") else "") for x in itens[:15]]
    if len(itens) > 15:
        L.append(f"• … e mais {len(itens) - 15}")
    L.append("<i>Vai para a planilha do bar (/bar_planilha). Se algo estiver errado, avise o gestor.</i>")
    await B.enviar(bot, meta["chat"], "\n".join(L), message_thread_id=meta.get("thread") or None,
                   reply_to_message_id=meta["mid"])


def _meta(msg, chave, cands, texto) -> dict:
    quando = msg.date.astimezone(B.FUSO) if msg.date else datetime.now(B.FUSO)
    return {"chat": msg.chat.id, "thread": msg.message_thread_id if msg.is_topic_message else None,
            "mid": msg.message_id, "chave": chave, "nomes": " / ".join(r["nome"] for r in cands),
            "texto": (texto or "")[:200], "quem": msg.from_user.full_name if msg.from_user else "?",
            "link": link_msg(msg), "em": quando.isoformat(timespec="minutes")}


async def _ler_itens_foto(bot, msg, chave, cands, texto):
    """19/12: desperdício/contagens/produção – anota item e quantidade lidos na foto (vão para a /bar_planilha).
    20/12: se o Gemini estiver ocupado/no limite, a foto entra numa fila e é lida depois (não se perde)."""
    meta = _meta(msg, chave, cands, texto)
    meta["file_id"] = msg.photo[-1].file_id
    try:
        itens = await _ler_file(bot, meta["file_id"], meta["nomes"], texto)
    except Exception:
        B.log.info("Bar: leitura de itens da foto falhou", exc_info=True)
        itens = None
    if itens is None:
        d = dados()
        d.setdefault("fila_leitura", []).append({**meta, "tentativas": 1})
        gravar(d)
        return
    if itens:
        await _anotar_itens(bot, meta, itens)


async def processar_fila_leitura(bot, maximo: int = 4):
    """Chamado pelo tick do bar (a cada ~5 min): lê as fotos que ficaram para depois."""
    d = dados()
    fila = d.get("fila_leitura") or []
    if not fila or not B.VISAO.disponivel():
        return
    agora = datetime.now(B.FUSO)
    resto, feitos = [], 0
    for item in fila:
        velha = agora - datetime.fromisoformat(item["em"]) > timedelta(hours=12)
        if velha or item.get("tentativas", 0) >= 8:
            B.log.info("Bar: desisti de ler a foto %s", item.get("link"))
            continue
        if feitos >= maximo:
            resto.append(item)
            continue
        feitos += 1
        try:
            itens = await _ler_file(bot, item["file_id"], item["nomes"], item.get("texto", ""))
        except Exception:
            itens = None
        if itens is None:
            item["tentativas"] = item.get("tentativas", 0) + 1
            resto.append(item)
            continue
        if itens:
            try:
                await _anotar_itens(bot, item, itens)
            except Exception:
                B.log.info("Bar: anotar da fila falhou", exc_info=True)
    d = dados()
    d["fila_leitura"] = resto
    gravar(d)


_RX_ITEM = re.compile(r"^\s*(\d+(?:[.,]\d+)?)\s*(kg|g|gr|ml|l|lt|litros?|un|und|unid|unidades?|garrafas?|latas?|"
                      r"doses?|pct|pacotes?|cx|caixas?)?\.?\s+(?:de\s+)?([^\d\s].{1,60}?)\s*$", re.I)


def itens_do_texto(texto: str) -> list[dict]:
    """20/12: "3,5l chopp Brahma" / "7 tônica drinks" → itens (sem Gemini)."""
    out = []
    for linha in re.split(r"[\n;]+", texto or ""):
        m = _RX_ITEM.match(linha)
        if not m:
            continue
        un = (m.group(2) or "un").lower()
        un = {"gr": "g", "lt": "l", "litro": "l", "litros": "l", "und": "un", "unid": "un", "unidade": "un",
              "unidades": "un"}.get(un, un)
        out.append({"item": m.group(3).strip(), "quantidade": float(m.group(1).replace(",", ".")),
                    "unidade": un, "validade": None})
    return out


def planilha_itens(regs: list[dict]) -> bytes:
    import io
    from openpyxl import Workbook
    from openpyxl.styles import Font, PatternFill
    nomes = cfg().get("nomes_topicos", {}) or {}
    wb = Workbook()
    ws = wb.active
    ws.title = "Itens lidos"
    cab = ["Data", "Hora", "Tópico", "Item", "Quantidade", "Unidade", "Quem postou", "Legenda", "Link da foto",
           "Validade"]
    ws.append(cab)
    for c in ws[1]:
        c.font = Font(name="Arial", bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="1F4E78")
    for r in regs:
        dt = datetime.fromisoformat(r["em"])
        for x in r["itens"]:
            ws.append([dt.date(), dt.strftime("%H:%M"), nomes.get(r["topico"], r["topico"]), x["item"],
                       x["quantidade"], x["unidade"], r["quem"], r.get("texto", ""), r.get("link", ""),
                       x.get("validade") or ""])
    for row in ws.iter_rows(min_row=2):
        row[0].number_format = "DD/MM/YYYY"
        row[4].number_format = "#,##0.###"
        for c in row:
            c.font = Font(name="Arial")
    # resumo por item (soma por tópico, item e unidade)
    rs = wb.create_sheet("Totais por item")
    rs.append(["Tópico", "Item", "Unidade", "Total", "Vezes"])
    for c in rs[1]:
        c.font = Font(name="Arial", bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="1F4E78")
    n = ws.max_row
    vistos = []
    for r in regs:
        for x in r["itens"]:
            k = (nomes.get(r["topico"], r["topico"]), x["item"], x["unidade"])
            if k not in vistos:
                vistos.append(k)
    for i, (t, it, un) in enumerate(sorted(vistos), start=2):
        rs.append([t, it, un,
                   f"=SUMIFS('Itens lidos'!$E$2:$E${n},'Itens lidos'!$C$2:$C${n},A{i},'Itens lidos'!$D$2:$D${n},B{i},'Itens lidos'!$F$2:$F${n},C{i})",
                   f"=COUNTIFS('Itens lidos'!$C$2:$C${n},A{i},'Itens lidos'!$D$2:$D${n},B{i},'Itens lidos'!$F$2:$F${n},C{i})"])
        rs.cell(i, 4).number_format = "#,##0.###"
    for row in rs.iter_rows(min_row=2):
        for c in row:
            c.font = Font(name="Arial")
    for w, larg in ((ws, [11, 7, 22, 32, 11, 9, 22, 36, 40, 12]), (rs, [22, 32, 9, 11, 8])):
        for j, l in enumerate(larg):
            w.column_dimensions[chr(65 + j)].width = l
        w.freeze_panes = "A2"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


async def cmd_bar_planilha(update: Update, context):
    """/bar_planilha [dias] – itens lidos nas fotos de desperdício, contagens e produção (padrão: 7 dias)."""
    if not B._eh_gestor(update):
        await update.effective_message.reply_text("Só o gestor pode usar /bar_planilha.")
        return
    try:
        dias = int(context.args[0]) if context.args else 7
    except ValueError:
        dias = 7
    desde = (datetime.now(B.FUSO) - timedelta(days=dias)).isoformat()
    regs = [r for r in dados().get("itens_lidos", []) if r["em"] >= desde]
    if not regs:
        await update.effective_message.reply_text(
            f"Ainda não tenho itens lidos de fotos nos últimos {dias} dias (desperdício, contagens e produção).")
        return
    import io
    n = sum(len(r["itens"]) for r in regs)
    await context.bot.send_document(
        update.effective_chat.id, io.BytesIO(planilha_itens(regs)),
        filename=f"bar_itens_{datetime.now(B.FUSO):%Y%m%d}.xlsx",
        caption=f"🍹 Itens lidos nas fotos – últimos {dias} dias: {len(regs)} foto(s), {n} item(ns).")


async def lembrar_classificacao(bot, d, agora):
    for mid, p in list(d["classificar"].items()):
        idade = agora - datetime.fromisoformat(p["em"])
        if idade > timedelta(days=2):
            del d["classificar"][mid]
        elif idade > timedelta(minutes=30) and not p.get("lembrado"):
            p["lembrado"] = True
            quem = f'<a href="tg://user?id={p["uid"]}">{B.esc(p["quem"].split(" ")[0])}</a>' if p.get("uid") else ""
            await B.enviar(bot, p["chat"], f"📌 {quem}, falta tocar no botão para dizer o que você postou. "
                                           f"Sem isso, a entrega não conta.",
                           message_thread_id=p["thread"] or None, reply_to_message_id=int(mid))


async def botao_classificar(update: Update, context):
    q = update.callback_query
    partes = q.data.split("|")
    mid, rid = partes[1], partes[2]
    quinz = partes[3] if len(partes) > 3 else None
    d = dados()
    p = d["classificar"].get(mid)
    if rid == "-":  # não era entrega: some a pergunta
        d["classificar"].pop(mid, None)
        gravar(d)
        await q.answer("Ok, não conta como entrega.")
        try:
            await q.message.delete()
        except Exception:
            pass
        return
    r = rot(rid)
    if not p or not r:
        await q.answer("Essa postagem já foi registrada.")
        return
    del d["classificar"][mid]
    quando = datetime.fromisoformat(p["em"])
    ref = quinzena_ref(quando, quinz) if quinz and r.get("tipo") == "quinzenal" else quando_referencia(p["texto"], quando)
    pchave, rotulo = registrar(d, r, ref, p["quem"],
                               f"postagem (botão de {q.from_user.full_name})", p["link"], p["texto"], postada=quando)
    ligar_msg(d, p["chat"], int(mid), p["link"])
    ligar_msg(d, p["chat"], q.message.message_id, p["link"])
    gravar(d)
    feitos = len(entregas(d, rid, pchave))
    await q.answer("Registrado! Obrigado!")
    try:  # a pergunta "o que foi postado?" vira o agradecimento
        await q.edit_message_text(B.limpar_texto(texto_obrigado(r, rotulo, feitos, p["quem"])),
                                  parse_mode=ParseMode.HTML, reply_markup=kb_quinzena(r, pchave, mid))
    except Exception:
        pass
    if cfg().get("agradecer", True):
        from types import SimpleNamespace
        await B.reagir(context.bot, SimpleNamespace(chat=SimpleNamespace(id=p["chat"]), message_id=int(mid)),
                       cfg().get("reacao", "🙏"))



async def botao_reenviar_bar(update: Update, context):
    """No privado do gestor: manda de novo no grupo do bar a cobrança, com sirenes e o tempo do prazo."""
    q = update.callback_query
    if not B._eh_gestor(update):
        await q.answer("Só o gestor pode reenviar.", show_alert=True)
        return
    _, rid, pchave = q.data.split("|", 2)
    r = rot(rid)
    d = dados()
    info = (d.get("reenvio") or {}).get(f"{rid}|{pchave}")
    if not r or not info:
        await q.answer("Não achei essa cobrança para reenviar.", show_alert=True)
        return
    feitos = len(entregas(d, rid, pchave))
    if feitos >= meta(r):
        await q.answer("Essa já foi entregue ✅ – não reenviei.", show_alert=True)
        return
    import time as _t
    ult = (d.get("reenviado") or {}).get(f"{rid}|{pchave}", 0)
    if _t.time() - ult < 120:
        await q.answer("Acabei de reenviar ✅")
        return
    d.setdefault("reenviado", {})[f"{rid}|{pchave}"] = _t.time()
    gravar(d)
    await q.answer("Reenviando no grupo…")
    fim = datetime.fromisoformat(info["fim"])
    texto = texto_cobranca(r, "cobranca", info["rotulo"], fim, feitos)
    linhas = texto.split("\n")
    linhas[1:1] = ["", B.tempo_prazo(fim)]  # logo abaixo do título com as sirenes
    chat, top = destino(r["topico"])
    await B.enviar(context.bot, chat, "\n".join(linhas), message_thread_id=top, reply_markup=botao_feito(r, pchave))
    await B.enviar(context.bot, q.message.chat.id, f"📣 Reenviado no grupo do bar: <b>{B.esc(r.get('nome_curto', r['nome']))}</b> · "
                                                   + B.tempo_prazo(fim).replace("<b>", "").replace("</b>", ""))

async def botao_feito_bar(update: Update, context):
    q = update.callback_query
    _, rid, pchave = q.data.split("|", 2)
    r = rot(rid)
    if not r:
        await q.answer("Essa rotina não existe mais.")
        return
    if r.get("tipo") == "diretor" and not B._eh_gestor(update):
        await q.answer("Só o diretor pode marcar.", show_alert=True)
        return
    d = dados()
    quando = datetime.now(B.FUSO)
    # registra no período da cobrança (mesmo que o toque seja depois)
    d["evid"].append({"rotina": rid, "periodo": pchave, "em": quando.isoformat(timespec="minutes"),
                      "quem": q.from_user.full_name, "via": "botão Feito", "link": "", "texto": ""})
    gravar(d)
    feitos = len(entregas(d, rid, pchave))
    await q.answer("Anotado! Obrigado!")
    resto = "" if feitos >= meta(r) else f" Ainda falta {meta(r) - feitos}."
    obrigado = (f"\nObrigado, {B.esc(q.from_user.first_name or q.from_user.full_name)}! 🙌"
                if cfg().get("agradecer", True) and q.message.chat.id < 0 else "")
    try:
        await q.edit_message_text(B.limpar_texto(
            f"✅ <b>{B.esc(r['nome'])}</b>: marcado como feito por {B.esc(q.from_user.full_name)} "
            f"às {quando:%H:%M}.{resto}{obrigado}"), parse_mode=ParseMode.HTML)
    except Exception:
        pass


# ---------------- farol ----------------
def cor(feitos: int, m: int, ultimos_dias: bool) -> str:
    if feitos >= m:
        return "🟢"
    if feitos > 0 and not ultimos_dias:
        return "🟡"
    return "🔴"


def texto_farol(d: dict, agora: datetime) -> tuple[str, bool]:
    hoje = agora.date()
    ult = ultimo_dia(hoje)
    ultimos = (ult - hoje).days <= 1
    meses = ["", "JANEIRO", "FEVEREIRO", "MARÇO", "ABRIL", "MAIO", "JUNHO", "JULHO", "AGOSTO",
             "SETEMBRO", "OUTUBRO", "NOVEMBRO", "DEZEMBRO"]
    L = [f"🚦 <b>FAROL DO BAR – {meses[hoje.month]}</b> (atualizado {hoje:%d/%m})", ""]
    vermelho = False
    for r in rotinas():
        tipo = r.get("tipo")
        if tipo == "mensal":
            pch, _, _ = periodo(r, agora)
            f = len(entregas(d, r["id"], pch))
            c = cor(f, meta(r), ultimos)
            vermelho |= c == "🔴"
            L.append(f"{B.esc(r.get('nome_curto', r['nome']))}: {f} de {meta(r)} {c}")
        elif tipo == "quinzenal":
            for q, dia_fim in (("Q1", 15), ("Q2", ult.day)):
                if q == "Q2" and hoje.day <= 15:
                    continue
                pch = f"{hoje:%Y-%m}-{q}"
                f = len(entregas(d, r["id"], pch))
                fim_q = hoje.replace(day=dia_fim)
                ultimos_q = (fim_q - hoje).days <= 1
                c = cor(f, meta(r), ultimos_q)
                vermelho |= c == "🔴"
                status = "entregue" if f >= meta(r) else f"até {fim_q:%d/%m}"
                L.append(f"{B.esc(r.get('nome_curto', r['nome']))} {1 if q == 'Q1' else 2}ª quinzena: {status} {c}")
    faltam = (ult - hoje).days
    L += ["", "Último dia do mês." if faltam == 0 else f"Faltam {faltam} dia(s) para o fim do mês."]
    if vermelho:
        L.append(B.marcacoes(cfg().get("marcar", [])))
    return "\n".join(L), vermelho


async def enviar_farol(bot, d, agora, chat=None, thread=None):
    texto, _ = texto_farol(d, agora)
    if chat is None:
        chat, thread = destino("general")
    await B.enviar(bot, chat, texto, message_thread_id=thread)


async def farol_programado(bot, d, agora, desde):
    f = cfg().get("farol", {}) or {}
    if not f.get("ativo", True):
        return
    hoje = agora.date()
    horarios = []
    for dia_txt in f.get("dias", ["seg"]):
        if hoje.weekday() == DIAS[dia_txt]:
            horarios.append(f.get("horario", "10:00"))
    if hoje.day >= int(f.get("reforco_a_partir_do_dia", 25)):
        for dia_txt in f.get("dias_reforco", ["qui"]):
            if hoje.weekday() == DIAS[dia_txt]:
                horarios.append(f.get("horario", "10:00"))
    if hoje == ultimo_dia(hoje):
        horarios.append(f.get("horario_fechamento", "20:00"))
    for h in set(horarios):
        dt = em(hoje, h)
        marca = f"farol|{hoje}|{h}"
        if desde < dt <= agora and marca not in d["enviados"]:
            d["enviados"][marca] = hoje.isoformat()
            await enviar_farol(bot, d, agora)


# ---------------- resumo da noite (privado do diretor) ----------------
def texto_resumo(d: dict, base: date) -> str:
    L = [f"🌙 <b>Bar – resumo de {base:%d/%m}</b>", ""]
    for r in rotinas():
        if r.get("tipo") != "diaria":
            continue
        es = entregas(d, r["id"], base.isoformat())
        if es:
            e = es[0]
            quando_txt = (f"em {e['em'][8:10]}/{e['em'][5:7]} às {e['em'][11:16]} (fora do prazo)"
                          if e.get("fora_do_prazo") else f"às {e['em'][11:16]}")
            L.append(f"{B.esc(r.get('nome_curto', r['nome']))}: {B.esc(e['quem'].split(' ')[0])} "
                     f"{quando_txt} ✅")
        else:
            L.append(f"{B.esc(r.get('nome_curto', r['nome']))}: não entregue ❌")
    return "\n".join(L)


async def resumo_noite(bot, d, agora, desde):
    h = cfg().get("resumo_noite", "01:20")
    if not h:
        return
    dt = em(agora.date(), h)
    base = (dt - timedelta(hours=6)).date()
    marca = f"resumo|{base}"
    if desde < dt <= agora and marca not in d["enviados"] and B.CFG.get("gestor_chat_id"):
        d["enviados"][marca] = agora.date().isoformat()
        await B.enviar(bot, B.CFG["gestor_chat_id"], texto_resumo(d, base))


# ---------------- comandos ----------------
async def cmd_topico_bar(update: Update, context):
    msg = update.message
    nomes = cfg().get("nomes_topicos", {}) or {}
    if not B._eh_gestor(update):
        await msg.reply_text("Só o gestor pode configurar os tópicos do bar.")
        return
    if update.effective_chat.type == "private" or not context.args:
        await msg.reply_text("Envie DENTRO do tópico, com a chave dele. Exemplo: /topico_bar relatorios\n\n"
                             "Chaves: " + ", ".join(f"{k} ({v})" for k, v in nomes.items()))
        return
    chave = context.args[0].strip().lower()
    if chave not in nomes:
        await msg.reply_text("Chave desconhecida. Use uma destas: " + ", ".join(nomes))
        return
    top = dict(topicos())
    top[chave] = [update.effective_chat.id, msg.message_thread_id if msg.is_topic_message else 0]
    B.salvar_ajuste(bar_topicos=top)
    rs = [r["nome"] for r in rotinas() if r.get("topico") == chave]
    await B.enviar(context.bot, update.effective_chat.id,
                   f"✅ Tópico <b>{B.esc(nomes[chave])}</b> configurado."
                   + ("\n\nO robô vai acompanhar aqui:\n" + "\n".join(f"• {B.esc(n)}" for n in rs) if rs else ""),
                   message_thread_id=msg.message_thread_id if msg.is_topic_message else None)


async def cmd_bar(update: Update, context):
    """/bar no privado: situação de todas as rotinas agora + farol."""
    if not B._eh_gestor(update):
        await update.message.reply_text("Só o gestor pode usar /bar.")
        return
    agora = datetime.now(B.FUSO)
    d = dados()
    nomes = cfg().get("nomes_topicos", {}) or {}
    L = [f"🍸 <b>Bar – situação agora</b> ({agora:%d/%m %H:%M})", ""]
    falta_top = [nomes.get(k, k) for k in sorted({r["topico"] for r in rotinas() if r.get("topico")})
                 if k not in topicos()]
    for tipo, titulo in (("diaria", "Diárias"), ("semanal", "Semanais"), ("quinzenal", "Quinzenais"),
                         ("mensal", "Mensais"), ("diretor", "Só do diretor")):
        rs = [r for r in rotinas() if r.get("tipo") == tipo]
        if not rs:
            continue
        L += ["", f"<b>{titulo}</b>"]
        for r in rs:
            pch, fim, rotulo = periodo(r, agora)
            f = len(entregas(d, r["id"], pch))
            ok = f >= meta(r)
            L.append(f"{B.esc(r.get('nome_curto', r['nome']))}: {f}/{meta(r)} · prazo {fim:%d/%m %H:%M} "
                     f"{'✅' if ok else '⬜'}")
    if falta_top:
        L += ["", "⚠️ Tópicos ainda não configurados (/topico_bar dentro de cada um):",
              ", ".join(B.esc(x) for x in falta_top)]
    await B.enviar(context.bot, update.effective_chat.id, "\n".join(L))
    await enviar_farol(context.bot, d, agora, chat=update.effective_chat.id)


async def cmd_farol(update: Update, context):
    """/farol – publica o farol agora no tópico General (ou /farol aqui, para ver no privado)."""
    if not B._eh_gestor(update):
        await update.message.reply_text("Só o gestor pode publicar o farol.")
        return
    d = dados()
    agora = datetime.now(B.FUSO)
    if context.args and context.args[0].lower().startswith("aqui"):
        await enviar_farol(context.bot, d, agora, chat=update.effective_chat.id)
        return
    await enviar_farol(context.bot, d, agora)
    await update.message.reply_text("✅ Farol publicado no tópico General do bar.")


def registrar_handlers(app):
    from telegram.ext import CallbackQueryHandler, CommandHandler
    app.add_handler(CommandHandler("topico_bar", cmd_topico_bar))
    app.add_handler(CallbackQueryHandler(botao_palavra, pattern=r"^bp\|"))
    app.add_handler(CommandHandler("bar", cmd_bar))
    app.add_handler(CommandHandler("bar_planilha", cmd_bar_planilha))
    app.add_handler(CommandHandler("farol", cmd_farol))
    app.add_handler(CallbackQueryHandler(botao_classificar, pattern=r"^bc\|"))
    app.add_handler(CallbackQueryHandler(botao_duvida_data, pattern=r"^bd\|"))
    app.add_handler(CallbackQueryHandler(botao_quinzena, pattern=r"^bq\|"))
    app.add_handler(CommandHandler("quinzena", cmd_quinzena))
    app.add_handler(CallbackQueryHandler(botao_feito_bar, pattern=r"^bf\|"))
    app.add_handler(CallbackQueryHandler(botao_reenviar_bar, pattern=r"^bg\|"))
