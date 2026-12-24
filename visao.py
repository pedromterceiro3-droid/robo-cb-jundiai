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
                    tag: str = "outros") -> dict | None:
    """Manda a foto + pergunta e devolve o JSON da resposta (ou None)."""
    if not foto:
        return None
    return await perguntar_partes([foto, pergunta], mime, timeout, tag=tag)


async def perguntar_partes(partes: list, mime: str = "image/jpeg", timeout: float = 60,
                          tag: str = "outros") -> dict | None:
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
P_RELOGIO = (
    "Foto do FECHAMENTO da cozinha de um restaurante. Normalmente mostra um relógio digital de LED vermelho "
    "(hora HH:MM:SS em cima; embaixo DIA, MÊS, ANO e temperatura; indicador AM/PM à esquerda da hora) e, às vezes, "
    "o PAINEL ELÉTRICO da exaustão/insuflamento (caixa bege com botões-luz vermelhos redondos e chaves seletoras "
    "pretas giratórias). Leia exatamente o que aparece, sem corrigir nem adivinhar.\n"
    "1) Relógio: data e hora. Diga se o indicador AM ou PM está aceso.\n"
    "2) Painel (se aparecer): quantas luzes vermelhas estão ACESAS (brilhando) e quantas APAGADAS; quantas chaves "
    "pretas estão viradas para a ESQUERDA e quantas para a DIREITA (o risco/marca branca da chave indica a posição).\n"
    "3) Registros de GÁS (se aparecer a tubulação amarela de gás): são 3 manoplas azuis grandes na tubulação "
    "principal (ignore a valvulinha pequena do manômetro). Para cada uma, diga se está VIRADA PARA BAIXO, "
    "atravessada/contra o sentido do cano (= FECHADO, o padrão do fechamento) ou ALINHADA ao cano (= ABERTO).\n"
    "0) ANTES DE TUDO, classifique a foto em \"tipo\": \"exaustao\" = o quadro/painel de comando da "
    "exaustão e insuflamento (botões-luz vermelhos e chaves pretas); \"gas\" = a tubulação/cavalete AMARELO de gás "
    "com as 3 MANOPLAS AZUIS; \"outro\" = qualquer outra coisa (portas, medidor/relógio de consumo de gás na "
    "caixa amarela SEM manoplas azuis, quadros de disjuntores, câmaras, cozinha, salão etc.). Na dúvida, \"outro\".\n"
    "JSON: {\"tipo\": \"exaustao\"|\"gas\"|\"outro\", \"tem_relogio\": true/false, \"legivel\": true/false, \"dia\": int|null, \"mes\": int|null, "
    "\"ano\": int|null (4 dígitos), \"hora\": \"HH:MM\"|null, \"am_pm\": \"AM\"|\"PM\"|null, "
    "\"certeza\": \"alta\"|\"media\"|\"baixa\", \"tem_painel\": true/false, \"luzes_acesas\": int|null, "
    "\"luzes_apagadas\": int|null, \"chaves_esquerda\": int|null, \"chaves_direita\": int|null, "
    "\"tem_gas\": true/false, \"registros_fechados\": int|null, \"registros_abertos\": int|null}. "
    "Se não houver data visível no display, use legivel=false.")


async def ler_relogio(foto: bytes) -> dict | None:
    """{'dia','mes','ano','hora','am_pm','certeza','painel'} quando a data foi lida com segurança;
    se só o painel aparecer, devolve {'painel': {...}} sem data."""
    j = await perguntar(foto, P_RELOGIO, tag="relogio")
    if not j:
        return None
    if str(j.get("tipo") or "").lower() == "outro":  # 21/12: porta, medidor, quadro de disjuntores…: não é do controle
        return {"outro": True}
    painel = None
    if j.get("tem_painel"):
        painel = {k: j.get(k) for k in ("luzes_acesas", "luzes_apagadas", "chaves_esquerda", "chaves_direita")}
    if j.get("tem_gas"):  # 20/12: registros de gás (alavanca atravessada = fechado)
        painel = dict(painel or {}, gas=True, registros_fechados=j.get("registros_fechados"),
                      registros_abertos=j.get("registros_abertos"))
    ok_data = j.get("tem_relogio") and j.get("legivel") and (j.get("certeza") or "").lower() != "baixa"
    try:
        d, m, a = int(j["dia"]), int(j["mes"]), int(j["ano"])
        if a < 100:
            a += 2000
        ok_data = ok_data and 1 <= d <= 31 and 1 <= m <= 12 and 2000 <= a <= 2100
    except Exception:
        ok_data = False
    if not ok_data:
        return {"painel": painel} if painel else None
    return {"dia": d, "mes": m, "ano": a, "hora": j.get("hora"), "am_pm": j.get("am_pm"),
            "certeza": j.get("certeza"), "painel": painel}


def diferenca_hora(hora: str | None, am_pm: str | None, postada) -> int | None:
    """19/12: minutos entre a hora do relógio e a hora da foto (o relógio pode estar em 12h com AM/PM)."""
    import re as _re
    m = _re.match(r"\s*(\d{1,2})[:h.](\d{2})", str(hora or ""))
    if not m:
        return None
    h, mi = int(m.group(1)), int(m.group(2))
    cands = {h % 24}
    if (am_pm or "").upper() == "PM" and h < 12:
        cands = {h + 12}
    elif (am_pm or "").upper() == "AM":
        cands = {h % 12}
    elif h <= 12:
        cands = {h % 12, (h % 12) + 12}
    alvo = postada.hour * 60 + postada.minute
    melhor = None
    for c in cands:
        dif = abs(c * 60 + mi - alvo)
        dif = min(dif, 1440 - dif)
        melhor = dif if melhor is None else min(melhor, dif)
    return melhor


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
P_QUAL_MEDIDOR = """A foto deveria mostrar UM dos 4 medidores de consumo de um restaurante. {legenda}
1) GÁS DA COZINHA: medidor Itron G25, etiqueta "REGISTRO COZINHA", muitas vezes atrás de uma grade amarela.
   Visor de roletes: 6 dígitos em fundo preto, vírgula, 2 dígitos em fundo vermelho. A grade pode cobrir parte de um dígito.
2) GÁS DO AR-CONDICIONADO: medidor LAO G10, etiqueta "GAS ARCONDICIONADO".
   Visor de roletes: 6 dígitos em fundo preto (o primeiro costuma ser 0), vírgula, 2 dígitos em fundo vermelho.
3) ENERGIA: painel digital Schneider EasyLogic com números vermelhos em TRÊS LINHAS. As três linhas formam UM número só.
   Copie cada linha exatamente como está, com o ponto. Exemplo: ["12","3456","7.890"].
   Uma setinha vermelha acesa embaixo do visor mostra a grandeza: kWh, kVAh ou kVARh.
4) ÁGUA: hidrômetro azul redondo Accell. Visor de roletes: 5 dígitos pretos e 1 dígito VERMELHO (decimal), depois "m³".
   Ignore os dois relógios de ponteiro.
Regras: leia dígito por dígito, sem adivinhar. Rolete parado entre dois números: use o que está SAINDO (o menor;
entre 9 e 0, use 9). Ignore número de série, código de barras, Qmax, Qmin, Pmax, temperatura, data e hora.
Se um dígito estiver coberto ou borrado e não der para ter certeza, legivel = false.
JSON: {{"tipo": "agua"|"energia"|"gas"|"outro", "local": "cozinha"|"ar"|null (só para gás, pela etiqueta ou marca),
"legivel": true/false, "inteiros": "só dígitos pretos"|null, "decimais": "só dígitos vermelhos"|null,
"linhas": ["linha 1","linha 2","linha 3"]|null (só para energia), "grandeza": "kWh"|"kVAh"|"kVARh"|null (só energia),
"certeza": "alta"|"media"|"baixa"}}."""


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
    inteiros, _, dec = "".join(ls).partition(".")
    return dict(j, inteiros=inteiros, decimais=dec.replace(".", "") or None)


async def qual_medidor(foto: bytes, legenda: str = "") -> dict | None:
    """24/12 (tópico de consumos): que medidor é e que número aparece. None = o Gemini não respondeu."""
    leg = f"Quem mandou escreveu: \"{re.sub(r'[^0-9A-Za-zÀ-ÿ .,/()-]', ' ', legenda)[:150]}\"." if legenda else ""
    j = await perguntar(foto, P_QUAL_MEDIDOR.format(legenda=leg), tag="medidor")
    if not j:
        return None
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
