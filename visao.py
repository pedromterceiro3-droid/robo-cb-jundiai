"""Leitura de fotos com o Gemini (Google) – 19/12.

A chave fica só no segredo GEMINI_API_KEY do GitHub (nunca no config.toml: o repositório é público).
Sem chave, ou se o Gemini falhar, tudo devolve None e o robô segue como antes (botões / digitar).
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
import time

import httpx

log = logging.getLogger("visao")

API = "https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent"
# o primeiro que existir na conta é usado (nomes de modelo mudam com o tempo)
# 20/12: no plano grátis o Flash só aceita ~20 fotos/dia; o Flash-Lite aceita ~500/dia (cotas separadas).
# Então o Lite lê quase tudo e o Flash fica para o que é mais delicado (fechamento e conclusões),
# e cada um serve de reserva do outro quando bate o limite.
_EXTRA = [m.strip() for m in (os.getenv("GEMINI_MODELO") or "").split(",") if m.strip()]
LITE = ["gemini-flash-lite-latest", "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"]
FLASH = ["gemini-flash-latest"]
TAGS_FORTES = {"relogio", "conclusao", "medidor"}
MODELOS = _EXTRA + LITE + FLASH  # (só para exibir no /gemini_uso)
_MODELO_OK: list[str] = []
_PAUSA_ATE = [0.0]           # pausa geral (chave recusada)
_PAUSA_MOD: dict[str, float] = {}  # pausa por modelo (limite atingido naquele modelo)


def _ordem(tag: str) -> list[str]:
    base = (FLASH + LITE) if tag in TAGS_FORTES else (LITE + FLASH)
    lst = _EXTRA + [m for m in base if m not in _EXTRA]
    agora = time.time()
    return [m for m in lst if _PAUSA_MOD.get(m, 0) < agora]


# ------------------------------------------------------------------ 19/12: contador de uso (/gemini_uso)
ARQ_USO = None            # o bot define: DADOS / "gemini_uso.json"
AO_LIMITE = None          # o bot define: async fn(texto) para avisar o gestor (1x por dia)


def _registrar(resultado: str, modelo: str | None = None, tag: str = "outros"):
    """resultado: ok | limite | erro. Conta por dia e por função."""
    if not ARQ_USO:
        return None
    try:
        from datetime import datetime
        from zoneinfo import ZoneInfo
        agora = datetime.now(ZoneInfo("America/Sao_Paulo"))
        try:
            d = json.loads(open(ARQ_USO, encoding="utf-8").read())
        except Exception:
            d = {}
        dia = d.setdefault("dias", {}).setdefault(agora.date().isoformat(), {})
        f = dia.setdefault(tag, {"ok": 0, "limite": 0, "erro": 0})
        f[resultado] = f.get(resultado, 0) + 1
        if modelo:
            d["modelo"] = modelo
        primeiro_limite = False
        if resultado == "limite":
            d.setdefault("limites", {})
            if agora.date().isoformat() not in d["limites"]:
                d["limites"][agora.date().isoformat()] = agora.strftime("%H:%M")
                primeiro_limite = True
        d["dias"] = dict(sorted(d["dias"].items())[-40:])
        d["limites"] = dict(sorted((d.get("limites") or {}).items())[-40:])
        with open(ARQ_USO, "w", encoding="utf-8") as fh:
            json.dump(d, fh, ensure_ascii=False)
        if primeiro_limite:
            total = sum(x.get("ok", 0) for x in dia.values())
            return f"⚠️ O Gemini recusou uma leitura por limite hoje às {agora:%H:%M}, depois de {total} leitura(s). " \
                   "Se for o limite por minuto, volta em instantes; se for o diário, só depois das 5h–6h. " \
                   "Enquanto isso o robô usa os botões e o digitar. Veja /gemini_uso."
    except Exception:
        log.info("Gemini: não consegui contar o uso", exc_info=True)
    return None


async def _contar(resultado: str, modelo: str | None = None, tag: str = "outros"):
    aviso = _registrar(resultado, modelo, tag)
    if aviso and AO_LIMITE:
        try:
            await AO_LIMITE(aviso)
        except Exception:
            pass


def disponivel() -> bool:
    return bool((os.getenv("GEMINI_API_KEY") or "").strip())


def _json_da_resposta(txt: str):
    txt = (txt or "").strip()
    m = re.search(r"\{.*\}", txt, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except Exception:
        return None


async def perguntar(foto: bytes, pergunta: str, mime: str = "image/jpeg", timeout: float = 40,
                    tag: str = "outros", evitar: str = "") -> dict | None:
    """Manda a foto + pergunta e devolve o JSON da resposta (ou None)."""
    if not foto:
        return None
    return await perguntar_partes([foto, pergunta], mime, timeout, tag=tag, evitar=evitar)


async def perguntar_partes(partes: list, mime: str = "image/jpeg", timeout: float = 60,
                          tag: str = "outros", evitar: str = "") -> dict | None:
    """19/12: várias fotos e textos intercalados (bytes = foto, str = texto)."""
    chave = (os.getenv("GEMINI_API_KEY") or "").strip()
    if not chave or time.time() < _PAUSA_ATE[0]:
        return None
    pp = []
    for x in partes:
        if isinstance(x, (bytes, bytearray)):
            pp.append({"inline_data": {"mime_type": mime, "data": base64.b64encode(bytes(x)).decode()}})
        elif x:
            pp.append({"text": str(x)})
    pp.append({"text": "Responda SOMENTE com um objeto JSON, sem texto fora dele."})
    corpo = {"contents": [{"parts": pp}],
             "generationConfig": {"temperature": 0, "responseMimeType": "application/json"}}
    modelos = _ordem(tag)
    if evitar:  # 25/12: segunda leitura só vale se for de OUTRO tipo de modelo (Lite x Flash)
        modelos = [m for m in modelos if ("lite" in m) != ("lite" in evitar)]
    if not modelos:
        await _contar("limite", tag=tag)
        return None
    async with httpx.AsyncClient(timeout=timeout) as cli:
        for mod in modelos:
            r = None
            for tentativa in range(3):  # 20/12: 500/503 = Google sobrecarregado: espera e tenta de novo
                try:
                    r = await cli.post(API.format(m=mod), json=corpo, headers={"x-goog-api-key": chave})
                except Exception as e:
                    log.info("Gemini: sem conexão (%s)", str(e)[:80])
                    r = None
                if r is not None and r.status_code not in (500, 502, 503, 504):
                    break
                log.info("Gemini: %s ocupado (%s); nova tentativa", mod, r.status_code if r is not None else "rede")
                await asyncio.sleep(4 + 6 * tentativa)
            if r is None or r.status_code in (500, 502, 503, 504):
                continue  # este modelo está fora do ar agora: tenta o próximo da lista
            if r.status_code == 404:
                continue  # modelo não existe mais: tenta o próximo
            if r.status_code == 429:  # limite deste modelo: pausa só ele e tenta o outro
                diario = "PerDay" in r.text or "per day" in r.text.lower()
                log.info("Gemini: limite do %s (%s); tentando o próximo", mod, "diário" if diario else "por minuto")
                _PAUSA_MOD[mod] = time.time() + (3 * 3600 if diario else 90)
                await _contar("limite", mod, tag)
                continue
            if r.status_code in (400, 401, 403):
                log.warning("Gemini recusou (%s): %s", r.status_code, r.text[:160])
                if r.status_code in (401, 403):
                    _PAUSA_ATE[0] = time.time() + 3600
                await _contar("erro", mod, tag)
                return None
            if r.status_code != 200:
                log.info("Gemini: erro %s", r.status_code)
                await _contar("erro", mod, tag)
                return None
            _MODELO_OK[:] = [mod]
            await _contar("ok", mod, tag)
            try:
                partes = r.json()["candidates"][0]["content"]["parts"]
                return _json_da_resposta(" ".join(p.get("text", "") for p in partes))
            except Exception:
                return None
    log.info("Gemini: nenhum modelo respondeu agora")
    await _contar("erro", tag=tag)
    return None


# ------------------------------------------------------------------ relógio do fechamento
# 25/12: refeito com as fotos certas do fechamento. A HORA não é mais lida (o segmento apagado do display
# confundia: 4:04 virava 14:04). Só contam a data, o painel da exaustão e as manoplas do gás.
P_RELOGIO = """Foto do FECHAMENTO de um restaurante. Primeiro classifique em "tipo":
- "exaustao": a CAIXA BEGE de comando da exaustão/insuflamento, com etiqueta "SEQUÊNCIA DE PARTIDA 1-2-3-4", botões
  redondos VERMELHOS grandes e chaves seletoras PRETAS com risco branco. Ao lado costuma haver um relógio de LED.
- "gas": a tubulação AMARELA de gás na parede, com 3 MANOPLAS AZUIS compridas. Costuma haver um relógio de LED acima.
- "outro": qualquer outra coisa. São "outro": portão/porta de enrolar, bandeira, portas, câmara fria, caixas cinzas
  com visor digital de temperatura (mesmo com luz ou número vermelho), quadro de disjuntores, medidor de gás na caixa
  amarela com grade (sem manoplas azuis), cozinha e salão. Sem a caixa bege com os botões vermelhos e sem as manoplas
  azuis, é "outro".
Depois, leia sem adivinhar:
1) DATA do relógio de LED: os números PEQUENOS da linha de baixo, em cima de DIA, MÊS e ANO. IGNORE a hora (números
   grandes) e a temperatura. Se a data não estiver nítida, legivel = false.
2) Só em "exaustao": olhe SOMENTE a caixa bege com a etiqueta "SEQUÊNCIA DE PARTIDA". IGNORE as outras caixas ao lado
   (BOQUETA, FOGÃO, CHAPA, com a marca MELTING): elas têm chaves e uma luzinha vermelha próprias, que não contam. Dos botões redondos vermelhos (normalmente 5), quantos estão ACESOS e quantos APAGADOS.
   Este é o item MAIS IMPORTANTE. Aceso é inconfundível: luz vermelha MUITO FORTE, com clarão em volta e o centro quase
   branco. Vermelho fosco, mesmo vivo ou com um reflexo pequeno da lâmpada do teto, é APAGADO. Das chaves pretas com risco branco (normalmente
   4), veja para onde vai o RISCO BRANCO: ESQUERDA = a ponta de cima do risco fica à esquerda do centro da chave, como "\\"
   (10 a 11 horas de um relógio); DIREITA = a ponta de cima fica à direita, como "/" (1 a 2 horas). A sombra da chave na
   caixa e a etiqueta "LIGA" embaixo dela não dizem a posição. Ignore a fechadura pequena da lateral.
3) Só em "gas": das 3 manoplas azuis grandes, quantas estão FECHADAS (a ponta azul PENDURADA PARA BAIXO, formando um T
   com o cano amarelo deitado) e quantas ABERTAS (a ponta azul DEITADA, paralela ao cano). Ignore a alavanca pequena perto do manômetro.
JSON: {"tipo": "exaustao"|"gas"|"outro", "tem_relogio": true/false, "legivel": true/false, "dia": int|null,
"mes": int|null, "ano": int|null (4 dígitos), "certeza": "alta"|"media"|"baixa", "luzes_acesas": int|null,
"luzes_apagadas": int|null, "chaves_esquerda": int|null, "chaves_direita": int|null,
"registros_fechados": int|null, "registros_abertos": int|null}."""


async def ler_relogio(foto: bytes) -> dict | None:
    """{'tipo','painel','dia','mes','ano'} (a data só vem se foi lida com segurança); {'outro': True} para foto que
    não é do controle; None = o Gemini não respondeu."""
    j = await perguntar(foto, P_RELOGIO, tag="relogio")
    if not j:
        return None
    tipo = str(j.get("tipo") or "").lower()
    if tipo == "exaustao":
        painel = {k: j.get(k) for k in ("luzes_acesas", "luzes_apagadas", "chaves_esquerda", "chaves_direita")}
        if not any(painel.values()):  # disse que é o painel, mas não viu nenhum botão nem chave
            return {"outro": True}
    elif tipo == "gas":
        painel = {"gas": True, "registros_fechados": j.get("registros_fechados"),
                  "registros_abertos": j.get("registros_abertos")}
        if not (painel["registros_fechados"] or painel["registros_abertos"]):
            return {"outro": True}
    else:
        return {"outro": True}
    r = {"tipo": tipo, "painel": painel, "_modelo": (_MODELO_OK or [""])[0]}
    try:
        d, m, a = int(j["dia"]), int(j["mes"]), int(j["ano"])
        a += 2000 if a < 100 else 0
        if (j.get("tem_relogio") and j.get("legivel") and (j.get("certeza") or "").lower() != "baixa"
                and 1 <= d <= 31 and 1 <= m <= 12 and 2000 <= a <= 2100):
            r.update(dia=d, mes=m, ano=a)
    except Exception:
        pass
    return r


# 25/12: na foto certa do Rinaldo o robô viu "1 chave para a direita". Agora nada vira alerta com uma leitura só.
P_CONF_EXAUSTAO = """Nesta foto há uma CAIXA BEGE com a etiqueta "SEQUÊNCIA DE PARTIDA 1-2-3-4". Olhe só essa caixa e ignore
as outras caixas da parede. Ela tem 4 chaves pretas redondas, cada uma com um RISCO BRANCO, ao lado dos números 1º, 2º, 3º
e 4º, e 5 botões vermelhos grandes.
MAIS IMPORTANTE, os 5 botões vermelhos: "aceso" emite luz MUITO FORTE, com clarão em volta e o centro quase branco, é
inconfundível; vermelho fosco, mesmo vivo ou com um reflexo pequeno da lâmpada do teto, é "apagado". Conte cada um.
Depois, para CADA chave, compare a ponta de CIMA do risco branco com o centro da chave: à esquerda do centro (como "\\") =
"esquerda"; à direita do centro (como "/") = "direita"; não dá para ver = "nao_vi". Sombra e etiqueta não contam.
JSON: {"chave_1": "...", "chave_2": "...", "chave_3": "...", "chave_4": "...", "luzes_acesas": int|null,
"luzes_apagadas": int|null}."""

P_CONF_GAS = """Nesta foto há canos AMARELOS de gás com MANOPLAS (alavancas) AZUIS compridas, normalmente 3: duas no cano de cima e
uma no de baixo. Para cada manopla azul comprida, da esquerda para a direita, diga só PARA ONDE A PONTA AZUL APONTA na foto:
"baixo" (pendurada, em pé, formando um T com o cano deitado), "cima" ou "lado" (deitada, junto e paralela ao cano).
Não julgue se está aberta ou fechada. Ignore a alavanquinha perto do manômetro redondo. Se não der para ver: "nao_vi".
JSON: {"manoplas": ["...", "..."]}."""


async def conferir_painel(foto: bytes, tipo: str, evitar: str = "", tag: str = "relogio2") -> dict | None:
    """Leitura independente, peça por peça. Mesmo formato do 'painel' de ler_relogio; None = não deu para ler."""
    j = await perguntar(foto, P_CONF_GAS if tipo == "gas" else P_CONF_EXAUSTAO, tag=tag, evitar=evitar)
    if not j:
        return None
    if tipo == "gas":
        v = [str(x).lower() for x in (j.get("manoplas") or [])]
        fe, ab = v.count("baixo") + v.count("cima"), v.count("lado")
        return {"gas": True, "registros_fechados": fe, "registros_abertos": ab} if fe or ab else None
    v = [str(j.get(f"chave_{i}") or "").lower() for i in range(1, 5)]
    ac, ap = j.get("luzes_acesas"), j.get("luzes_apagadas")
    if not isinstance(ac, int) or not (ac or ap):
        return None  # não viu as luzes: não serve para desmentir nem para confirmar
    return {"luzes_acesas": ac, "luzes_apagadas": ap, "chaves_esquerda": v.count("esquerda"), "chaves_direita": v.count("direita")}


# ------------------------------------------------------------------ medidores (água / gás / energia)
def _candidatos(inteiros: str, decimais: str) -> list[float]:
    inteiros = re.sub(r"\D", "", inteiros or "")
    decimais = re.sub(r"\D", "", decimais or "")
    out = []
    if inteiros:
        out.append(float(f"{int(inteiros)}.{(decimais or '0')[:2]}"))
        out.append(float(int(inteiros)))
        tudo = inteiros + decimais
        for k in (1, 2, 3):  # vírgula em outra posição (decimais não separados na foto)
            if len(tudo) > k:
                out.append(int(tudo[:-k]) + int(tudo[-k:][:2].ljust(2, "0")) / 100)
    return list(dict.fromkeys(out))


async def ler_medidor(foto: bytes, nome: str, anterior: float | None = None) -> dict | None:
    """{'valor': float, 'consumo': float|None, 'certeza', 'confere': bool}.
    Com a leitura anterior, escolhe a interpretação que dá consumo positivo e mais plausível."""
    j = await qual_medidor(foto, nome)
    if not j or j.get("tipo") == "outro" or not j.get("legivel"):
        return None
    return casar_leitura(j, anterior)


# 24/12: escrito a partir das fotos reais dos 4 medidores da loja
P_QUAL_MEDIDOR = """A foto deveria mostrar UM dos medidores de um restaurante. {legenda}
1) GÁS DA COZINHA: medidor Itron G25, etiqueta "REGISTRO COZINHA", muitas vezes atrás de uma grade amarela.
   Visor de roletes: 6 dígitos em fundo preto, vírgula, 2 dígitos em fundo vermelho. A grade pode cobrir parte de um dígito.
2) GÁS DO AR-CONDICIONADO: medidor LAO G10, etiqueta "GAS ARCONDICIONADO".
   Visor de roletes: 6 dígitos em fundo preto (o primeiro costuma ser 0), vírgula, 2 dígitos em fundo vermelho.
3) ENERGIA: painel digital Schneider EasyLogic com números vermelhos em TRÊS LINHAS. As três linhas formam UM número só.
   Copie cada linha exatamente como está, com o ponto. Exemplo: ["12","3456","7.890"].
   Uma setinha vermelha acesa embaixo do visor mostra a grandeza: kWh, kVAh ou kVARh.
4) ÁGUA: hidrômetro azul redondo Accell. Visor de roletes: 5 dígitos pretos e 1 dígito VERMELHO (decimal), depois "m³".
   Ignore os dois relógios de ponteiro.
5) PRESSÃO DE GÁS (não é medidor de consumo): manômetro redondo de fundo branco, com UM ponteiro grande e escala até 1000,
   num cano amarelo; às vezes há um relógio digital atrás. Aí tipo = "pressao" e o resto null: não leia o número.
Regras: leia dígito por dígito, sem adivinhar. Rolete parado entre dois números: use o que está SAINDO (o menor;
entre 9 e 0, use 9). Ignore número de série, código de barras, Qmax, Qmin, Pmax, temperatura, data e hora.
Se um dígito estiver coberto ou borrado e não der para ter certeza, legivel = false.
JSON: {{"tipo": "agua"|"energia"|"gas"|"pressao"|"outro", "local": "cozinha"|"ar"|null (só para gás, pela etiqueta ou marca),
"legivel": true/false, "inteiros": "só dígitos pretos"|null, "decimais": "só dígitos vermelhos"|null,
"linhas": ["linha 1","linha 2","linha 3"]|null (só para energia), "grandeza": "kWh"|"kVAh"|"kVARh"|null (só energia),
"certeza": "alta"|"media"|"baixa", "visor": [y_min, x_min, y_max, x_max] (retângulo só dos dígitos do visor, de 0 a 1000)
|null}}."""


def realcar(foto: bytes, visor=None, modo: int = 1) -> bytes:
    """26/12: a mesma foto preparada de outro jeito para uma nova leitura: recorte ampliado do visor (se o modelo disse
    onde ele está) e, no modo 2, com mais contraste."""
    import io
    from PIL import Image, ImageEnhance, ImageOps
    im = Image.open(io.BytesIO(foto)).convert("RGB")
    try:
        y0, x0, y1, x1 = (min(max(float(v), 0), 1000) / 1000 for v in visor)
        if x1 - x0 > 0.02 and y1 - y0 > 0.01:
            fx, fy = (x1 - x0) * 0.5, max((y1 - y0) * 0.9, 0.04)  # folga: o retângulo pode vir um pouco torto
            W, H = im.size
            im = im.crop((int(max(x0 - fx, 0) * W), int(max(y0 - fy, 0) * H), int(min(x1 + fx, 1) * W), int(min(y1 + fy, 1) * H)))
    except Exception:
        pass
    f = min(1600 / max(im.size), 4)
    if f > 1.05:
        im = im.resize((round(im.width * f), round(im.height * f)), Image.LANCZOS)
    if modo == 2:
        im = ImageOps.autocontrast(im, cutoff=1, preserve_tone=True)  # mantém a cor: o vermelho mostra a casa decimal
    im = ImageEnhance.Sharpness(ImageEnhance.Contrast(im).enhance(1.15)).enhance(1.6)
    b = io.BytesIO()
    im.save(b, "JPEG", quality=92)
    return b.getvalue()


def _juntar_linhas(j: dict) -> dict:
    """Painel de energia: 17 / 9552 / 9.158 = 1795529,158. As linhas de baixo têm sempre 4 dígitos."""
    if j.get("tipo") != "energia" or not isinstance(j.get("linhas"), list):
        return j
    ls = [re.sub(r"[^0-9.]", "", str(x or "").replace(",", ".")) for x in j["linhas"]]
    while ls and not ls[0]:
        ls.pop(0)
    if not ls or any(not x for x in ls):
        return j
    for i in range(1, len(ls)):
        ls[i] = "0" * (4 - len(ls[i].replace(".", ""))) + ls[i]
    if len(ls) == 3 and "." in ls[2]:  # 29/12: no kWh o ponto fica só na linha de baixo; ponto visto acima é reflexo
        ls[:2] = [x.replace(".", "") for x in ls[:2]]
    inteiros, _, dec = "".join(ls).partition(".")
    return dict(j, inteiros=inteiros, decimais=dec.replace(".", "") or None)


async def qual_medidor(foto: bytes, legenda: str = "", tag: str = "medidor",
                       evitar: str = "") -> dict | None:
    """24/12 (tópico de consumos): que medidor é e que número aparece. None = o Gemini não respondeu."""
    leg = f"Quem mandou escreveu: \"{re.sub(r'[^0-9A-Za-zÀ-ÿ .,/()-]', ' ', legenda)[:150]}\"." if legenda else ""
    j = await perguntar(foto, P_QUAL_MEDIDOR.format(legenda=leg), tag=tag, evitar=evitar)
    if not j:
        return None
    j["_modelo"] = (_MODELO_OK or [""])[0]
    j = _juntar_linhas(j)
    g = str(j.get("grandeza") or "").lower()
    if j.get("tipo") == "energia" and g and g != "kwh":  # painel em outra tela: o número não serve
        j.update(legivel=False, tela_errada=j["grandeza"])
    return j


def casar_leitura(j: dict, anterior: float | None) -> dict | None:
    """Escolhe a interpretação do número que combina com a leitura anterior."""
    cands = _candidatos(j.get("inteiros"), j.get("decimais"))
    if not cands:
        return None
    if anterior is None:
        v = cands[0]
        return {"valor": v, "consumo": None, "certeza": j.get("certeza"), "confere": False}
    cert = (j.get("certeza") or "").lower()
    teto = max(anterior * 0.2, 5000)  # consumo acima disso entre duas leituras é suspeito
    plaus = lambda c: 0 <= c - anterior <= teto
    v = cands[0] if plaus(cands[0]) else next((c for c in cands[1:] if plaus(c)), None)
    if v is None:
        return {"valor": cands[0], "consumo": round(cands[0] - anterior, 2), "certeza": cert, "confere": False}
    return {"valor": v, "consumo": round(v - anterior, 2), "certeza": cert, "confere": cert != "baixa"}


# ------------------------------------------------------------------ ocorrências (descrição sugerida)
P_OCORRENCIA = (
    "Foto de uma ocorrência de manutenção num restaurante (algo quebrado, sujo, vazando, faltando etc.). "
    "Descreva em português, em UMA frase curta e objetiva (até 15 palavras), o problema visível e o local/"
    "equipamento, como um técnico de manutenção escreveria no chamado. Não invente o que não aparece. "
    "JSON: {\"problema_visivel\": true/false, \"descricao\": \"...\"}.")


async def descrever_ocorrencia(foto: bytes) -> str | None:
    j = await perguntar(foto, P_OCORRENCIA, tag="batidao")
    if not j or not j.get("problema_visivel"):
        return None
    d = (j.get("descricao") or "").strip().rstrip(".")
    return d[:200] or None


# ------------------------------------------------------------------ bar: o que foi postado (checklists etc.)
P_BAR = (
    "Foto postada no grupo do BAR de um restaurante, num tópico com estas rotinas possíveis:\n{opcoes}\n"
    "Legenda/texto da postagem: \"{texto}\".\n"
    "Diga qual rotina a foto comprova (use o id), ou null se não der para saber. Se for um checklist (print do "
    "app ou papel), leia também a data que aparece nele e liste os itens marcados como NÃO conformes / não "
    "feitos (no máximo 8, curtos). JSON: {{\"rotina\": \"id\"|null, \"certeza\": \"alta\"|\"media\"|\"baixa\", "
    "\"data_no_documento\": \"dd/mm/aaaa\"|null, \"nao_conformes\": [\"...\"], \"resumo\": \"até 12 palavras\"}}.")


async def classificar_bar(foto: bytes, opcoes: dict, texto: str = "") -> dict | None:
    """opcoes = {id: nome}. Devolve {'rotina','certeza','data','nao_conformes','resumo'} ou None."""
    lst = "\n".join(f"- {k}: {v}" for k, v in opcoes.items())
    j = await perguntar(foto, P_BAR.format(opcoes=lst, texto=(texto or "")[:200].replace('"', "'")), tag="bar")
    if not j:
        return None
    rid = j.get("rotina")
    if rid not in opcoes or (j.get("certeza") or "").lower() == "baixa":
        rid = None
    nc = [str(x)[:80] for x in (j.get("nao_conformes") or []) if str(x).strip()][:8]
    return {"rotina": rid, "certeza": j.get("certeza"), "data": j.get("data_no_documento"),
            "nao_conformes": nc, "resumo": (j.get("resumo") or "")[:120]}


# ------------------------------------------------------------------ print da baixa no Leankeep
P_PRINT_LK = (
    "A imagem pode ser um PRINT (captura de tela) ou foto da tela do aplicativo/site Leankeep (gestão de "
    "manutenção) mostrando atividades/checklists. Se for, liste os nomes dos planos/atividades que aparecem "
    "e diga se aparecem como baixadas/realizadas/concluídas ou ainda pendentes, e a data mostrada. "
    "JSON: {\"eh_print_leankeep\": true/false, \"atividades\": [{\"nome\": \"...\", \"baixada\": true/false}], "
    "\"data\": \"dd/mm/aaaa\"|null}. No máximo 15 atividades.")


async def ler_print_leankeep(foto: bytes) -> dict | None:
    j = await perguntar(foto, P_PRINT_LK, tag="print_leankeep")
    if not j or not j.get("eh_print_leankeep"):
        return None
    ats = [{"nome": str(a.get("nome", ""))[:120], "baixada": bool(a.get("baixada"))}
           for a in (j.get("atividades") or []) if isinstance(a, dict) and a.get("nome")][:15]
    if not ats:
        return None
    return {"atividades": ats, "data": j.get("data")}


# ------------------------------------------------------------------ itens e quantidades (desperdício, contagens)
P_ITENS = (
    "Foto postada no bar de um restaurante, rotina: {rotina}. Legenda: \"{texto}\".\n"
    "Leia os itens e as quantidades que aparecem (etiquetas, garrafas contadas, visor da balança, papel ou "
    "planilha escrita à mão). Use a legenda para saber o produto quando a foto só mostra a balança. Não "
    "invente: se não der para ler um número, não inclua o item. Em etiquetas de produção, leia também a "
    "validade. JSON: {{\"itens\": [{{\"item\": \"...\", \"quantidade\": número, "
    "\"unidade\": \"kg|g|L|ml|un|garrafa|dose|...\", \"validade\": \"dd/mm\"|null}}], "
    "\"observacao\": \"até 15 palavras\"}}. "
    "No máximo 40 itens.")


async def ler_itens(foto: bytes, rotina: str, texto: str = "") -> list[dict] | None:
    j = await perguntar(foto, P_ITENS.format(rotina=rotina, texto=(texto or "")[:200].replace('"', "'")), tag="bar_itens")
    if not j:
        return None
    out = []
    for x in (j.get("itens") or [])[:40]:
        try:
            q = float(str(x.get("quantidade")).replace(",", "."))
        except Exception:
            continue
        nome = str(x.get("item") or "").strip()[:80]
        if nome:
            out.append({"item": nome, "quantidade": q, "unidade": str(x.get("unidade") or "")[:12],
                        "validade": str(x.get("validade") or "")[:10] or None})
    return out  # [] = o Gemini leu e não achou itens; None (acima) = o Gemini não respondeu



# ------------------------------------------------------------------ foto da correção → qual ocorrência foi resolvida
async def identificar_resolucao(foto_nova: bytes, candidatos: list[dict]) -> dict | None:
    """candidatos = [{'num': '31', 'texto': 'descrição', 'foto': bytes|None}]. Devolve
    {'num': '31'|None, 'certeza', 'corrigido': bool, 'motivo'}."""
    partes = ["FOTO NOVA (depois do conserto), tirada pela manutenção de um restaurante:", foto_nova,
              "Ocorrências de manutenção em aberto (com a foto do problema, quando houver):"]
    for c in candidatos:
        partes.append(f"Ocorrência {c['num']}: {c.get('texto') or '(sem descrição)'}")
        if c.get("foto"):
            partes.append(c["foto"])
    partes.append(
        "Qual dessas ocorrências a FOTO NOVA mostra (mesmo local/equipamento)? Compare o lugar, o equipamento e "
        "o problema. Diga também se o problema parece CORRIGIDO na foto nova. Se nenhuma bater, num=null. "
        "JSON: {\"num\": \"...\"|null, \"certeza\": \"alta\"|\"media\"|\"baixa\", \"corrigido\": true/false, "
        "\"motivo\": \"até 15 palavras\"}.")
    j = await perguntar_partes(partes, tag="conclusao")
    if not j:
        return None
    nums = {str(c["num"]) for c in candidatos}
    num = str(j.get("num")) if j.get("num") is not None else None
    if num not in nums or (j.get("certeza") or "").lower() == "baixa":
        num = None
    return {"num": num, "certeza": j.get("certeza"), "corrigido": bool(j.get("corrigido")),
            "motivo": (j.get("motivo") or "")[:120]}



def dias_de_diferenca(texto_data: str | None, hoje) -> tuple | None:
    """19/12: (data_lida, dias) comparando com hoje. A leitura do ANO em papel escrito à mão costuma errar
    (26 lido como 24), então o ano é ignorado: vale o mesmo dia/mês no ano atual (ou vizinho, na virada)."""
    from datetime import date, datetime as _dt
    if not texto_data:
        return None
    try:
        dd = _dt.strptime(texto_data.strip(), "%d/%m/%Y").date()
    except ValueError:
        try:
            dd = _dt.strptime(texto_data.strip(), "%d/%m/%y").date()
        except ValueError:
            return None
    cands = []
    for a in (hoje.year - 1, hoje.year, hoje.year + 1):
        try:
            cands.append(date(a, dd.month, dd.day))
        except ValueError:
            pass
    if not cands:
        return None
    melhor = min(cands, key=lambda x: abs((x - hoje).days))
    return melhor, abs((melhor - hoje).days)
