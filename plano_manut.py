"""Plano de manutenção mensal (GIA) a partir do Contas a Pagar.

BD do plano = linhas do Contas a Pagar com "Mês Despesado" = mês e plano de contas de água, gás, energia,
manutenção, frete e reinvestimentos (conferido com jul-out/2026: bate 100% em ago, set e out).
Classificação/equipamento (o que era manual na Detalhamento): regras + memória por fornecedor
(aprendida dos planos de jul-out e de cada resposta no Telegram). Acertou 187 de 190 nos testes.
"""
from __future__ import annotations

import io
import json
import re
import unicodedata
from datetime import date
from pathlib import Path

PLANOS = ["4.12.1Agua", "4.12.2Gas", "4.12.3Energia", "4.15.1Manutenção", "4.15.2Frete", "5.2REINVESTIMENTOS"]
MESES = ["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"]
MESES_EN = ["Jan", "Fev", "Mar", "Abr", "Mai", "Jun", "Jul", "Ago", "Set", "Out", "Nov", "Dez"]
CLASSES = ["Manutenção preventiva", "Serviço de manutenção", "Material de manutenção",
           "Equipamento de manutenção", "Frete de manutenção", "Reinvestimento"]
SERV = ["SERVIC", "CONSERTO", "REPARO", "REPARAC", "LOCACAO", "CALIBRAC", "RECARGA", "DESENTUP", "CHAVEIRO",
        "PROJET", "MAO DE OBRA", "INSTALAC"]
_P = Path(__file__).parent
MODELO = next((p for p in (_P / "modelos" / "plano_manutencao_modelo.xlsx", _P / "plano_manutencao_modelo.xlsx")
               if p.exists()), _P / "modelos" / "plano_manutencao_modelo.xlsx")

# contratos de preventiva conhecidos (fornecedor, valor mínimo) -> equipamento ("?" = perguntar)
PREVENTIVAS = [
    ("FULL TECH", 10000, "Contrato de manutenção preventiva geral da loja"),
    ("HELPLAR", 3000, "?"),
    ("DEBORA CRISTINA", 2000, "?"),
    ("FDI AR CONDICIONADO", 3000, "Ar condicionado"),
]


def norm(t) -> str:
    t = "".join(c for c in unicodedata.normalize("NFKD", str(t or "")) if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", t.upper()).strip()


def _num(v) -> float:
    try:
        return round(float(v or 0), 2)
    except Exception:
        return 0.0


# ------------------------------------------------------------------ contas a pagar
def ler_contas_a_pagar(bruto: bytes) -> list[tuple]:
    """Linhas (A..Z) da aba "Contas a Pagar" que interessam ao plano (qualquer mês)."""
    import openpyxl
    wb = openpyxl.load_workbook(io.BytesIO(bruto), read_only=True, data_only=True)
    ws = wb["Contas a Pagar"] if "Contas a Pagar" in wb.sheetnames else wb.worksheets[0]
    cab, out = None, []
    for r in ws.iter_rows(values_only=True):
        if cab is None:
            if r and r[2] and norm(r[2]) == "FORNECEDOR" and any(norm(x) == "MES DESPESADO" for x in r if x):
                cab = [norm(x) for x in r]
            continue
        if r and r[2] and r[12] in PLANOS:
            out.append(tuple(r))
    if cab is None:
        raise ValueError("não achei o cabeçalho da aba Contas a Pagar (coluna FORNECEDOR / Mês Despesado)")
    i_mes = cab.index("MES DESPESADO")
    return [r + (r[i_mes],) for r in out]  # último item = mês despesado


def meses(linhas) -> list[int]:
    return sorted({int(r[-1]) for r in linhas if str(r[-1]).isdigit() or isinstance(r[-1], (int, float))})


def do_mes(linhas, mes: int) -> list[tuple]:
    return [r for r in linhas if r[-1] not in (None, "") and int(r[-1]) == mes]


# ------------------------------------------------------------------ classificação
def classificar(r, memoria: dict) -> tuple[str, str, str]:
    """(classificação, equipamento, origem). equipamento "?" = precisa perguntar."""
    forn, desc, tipo, plano, val = norm(r[2]), norm(r[3]), norm(r[5]), str(r[12]), _num(r[9])
    if "REINVEST" in norm(plano):
        return "Reinvestimento", "N/A", "regra"
    if "FRETE" in norm(plano) or "FRETE" in desc:
        return "Frete de manutenção", "N/A", "regra"
    for chave, minimo, eq in PREVENTIVAS:
        if chave in forn and val >= minimo:
            lemb = memoria.get(f"prev|{chave}")
            return "Manutenção preventiva", lemb or eq, "contrato" + (" (lembrado)" if lemb else "")
    m = memoria.get(f"forn|{forn}")
    if m:
        return m[0], m[1], "lembrado"
    if any(k in desc for k in SERV) or tipo == "NFS-E":
        return "Serviço de manutenção", "N/A", "regra"
    return "Material de manutenção", "N/A", "regra"


def aprender_de_plano(bruto: bytes, memoria: dict) -> int:
    """Lê um plano já preenchido (Detalhamento) e guarda a escolha por fornecedor (a mais recente vale)."""
    import openpyxl
    ws = openpyxl.load_workbook(io.BytesIO(bruto), data_only=True)["Detalhamento"]
    n = 0
    for r in ws.iter_rows(min_row=3, values_only=True):
        cl, eq, rs, val = r[1], r[2], r[4], r[6]
        if not rs or cl not in CLASSES or not val:
            continue
        if cl in ("Material de manutenção", "Serviço de manutenção", "Equipamento de manutenção"):
            memoria[f"forn|{norm(rs)}"] = [cl, eq or "N/A"]
            n += 1
    return n


# ------------------------------------------------------------------ geração
def gerar(linhas_mes: list[tuple], mes: int, ano: int, classes: list[tuple[str, str]],
          faturamento: float | None, modelo: Path = MODELO, consumos: dict | None = None) -> bytes:
    """Preenche o modelo: BD (A..V), mês/título, Classificação/Equipamento na ordem da Detalhamento
    (manutenção, depois frete, depois reinvestimento) e faturamento."""
    import openpyxl
    from openpyxl.worksheet.formula import ArrayFormula
    wb = openpyxl.load_workbook(modelo)
    bd, det, ind, man = wb["BD"], wb["Detalhamento"], wb["Indiretos"], wb["Manutenção"]
    # BD: limpa A..V (as colunas X/Y/Z de numeração são fórmulas e ficam)
    for row in bd.iter_rows(min_row=3, max_row=500, max_col=22):
        for c in row:
            c.value = None
    for i, r in enumerate(linhas_mes):
        for j in range(22):
            bd.cell(3 + i, 1 + j).value = r[j]
    # ordem das linhas na Detalhamento
    ordem = ([k for k, r in enumerate(linhas_mes) if r[12] == "4.15.1Manutenção"]
             + [k for k, r in enumerate(linhas_mes) if r[12] == "4.15.2Frete"]
             + [k for k, r in enumerate(linhas_mes) if r[12] == "5.2REINVESTIMENTOS"])
    rotulo = f"{MESES[mes - 1]}.{str(ano)[2:]}"
    for ws, nome in ((det, "Detalhamento"), (man, "Manutenção"), (ind, "Indiretos")):
        t = ws["A1"].value
        if isinstance(t, str):
            ws["A1"] = re.sub(r"[A-Z][a-z]{2}-\d{4}", f"{MESES_EN[mes - 1]}-{ano}", t)
    # Detalhamento: fórmulas D..H passam a incluir o reinvestimento (coluna Y) depois do frete (Z)
    for lin in range(3, 144):
        det.cell(lin, 2).value = None
        det.cell(lin, 3).value = None
        for col in range(4, 9):
            c = det.cell(lin, col)
            txt = c.value.text if isinstance(c.value, ArrayFormula) else c.value
            if isinstance(txt, str) and "MATCH(_xlpm.n-_xlpm.m,BD!$Z$3:$Z$500,0)" in txt:
                novo = txt.replace(
                    "IF(_xlpm.n<=_xlpm.m,MATCH(_xlpm.n,BD!$X$3:$X$500,0),MATCH(_xlpm.n-_xlpm.m,BD!$Z$3:$Z$500,0))",
                    "IF(_xlpm.n<=_xlpm.m,MATCH(_xlpm.n,BD!$X$3:$X$500,0),IF(_xlpm.n-_xlpm.m<=COUNTIF(BD!$M$3:$M$500,"
                    "\"4.15.2Frete\"),MATCH(_xlpm.n-_xlpm.m,BD!$Z$3:$Z$500,0),MATCH(_xlpm.n-_xlpm.m-COUNTIF("
                    "BD!$M$3:$M$500,\"4.15.2Frete\"),BD!$Y$3:$Y$500,0)))")
                c.value = ArrayFormula(c.coordinate, novo) if isinstance(c.value, ArrayFormula) else novo
    # coluna A (mês) em TODAS as linhas usadas – as somas da aba Manutenção filtram por ela
    from copy import copy
    for lin in range(3, 144):
        usado = lin - 3 < len(ordem)
        det.cell(lin, 1).value = rotulo if lin == 3 else ("=$A$3" if usado else None)
        if usado and lin > 4:
            for col in (1, 2, 3):
                o, d = det.cell(4, col), det.cell(lin, col)
                d.font, d.border, d.alignment, d.fill = copy(o.font), copy(o.border), copy(o.alignment), copy(o.fill)
                d.number_format = o.number_format
    if len(ordem) > 141:
        raise ValueError(f"{len(ordem)} linhas de manutenção/frete/reinvestimento: o modelo só tem 141.")
    # Indiretos C13 (FULL TECH) olhava só até a linha 38
    c13 = ind["C13"].value
    if isinstance(c13, str):
        ind["C13"] = c13.replace("$38", "$143")
    for n, k in enumerate(ordem):
        cl, eq = classes[k]
        det.cell(3 + n, 2).value = cl
        det.cell(3 + n, 3).value = eq
    if faturamento is not None:
        ind["C8"] = faturamento
    for cel, v in (consumos or {}).items():  # ex.: {"C31": água m³, "C60": energia kWh}
        if v is not None:
            ind[cel] = round(v, 2)
    wb.calculation.fullCalcOnLoad = True
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def resumo(linhas_mes, classes) -> dict:
    tot = {}
    for r, (cl, _) in zip(linhas_mes, classes):
        if r[12] in ("4.15.1Manutenção", "4.15.2Frete", "5.2REINVESTIMENTOS"):
            tot[cl] = tot.get(cl, 0) + _num(r[9])
    por_plano = {}
    for r in linhas_mes:
        por_plano[r[12]] = por_plano.get(r[12], 0) + _num(r[9])
    avisos = [f"{r[2]} (doc {r[7]}): VALOR DESPESADO vazio/zero" for r in linhas_mes if not _num(r[9])]
    return {"por_classe": tot, "por_plano": por_plano, "linhas": len(linhas_mes), "avisos": avisos}


def memoria_inicial() -> dict:
    p = Path(__file__).parent / "modelos" / "plano_memoria_inicial.json"
    if not p.exists():
        p = Path(__file__).parent / "plano_memoria_inicial.json"
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return {}


# ------------------------------------------------------------------ consumo pelas leituras do Leankeep
def consumo_por_leituras(leituras, dias_mes: int, ref: float | None = None):
    """leituras: [(date, valor)]. Corrige vírgula/dígito digitado errado (escala ×10, ×100…) usando a
    referência (última leitura conhecida), descarta valores absurdos e fora de ordem e devolve
    (consumo do mês proporcional aos dias, nº de leituras aproveitadas, primeira, última) ou None."""
    from statistics import median
    leituras = sorted((d, v) for d, v in leituras if v and v > 0)
    if len(leituras) < 2:
        return None
    ref = ref or median(v for _, v in leituras)
    fix = []
    for d, v in leituras:
        k = min((0.001, 0.01, 0.1, 1, 10, 100, 1000), key=lambda k: abs(v * k - ref) / ref)
        w = v * k
        if abs(w - ref) / ref < 0.2:
            fix.append((d, w))
    if len(fix) < 2:
        return None
    difs = [b[1] - a[1] for a, b in zip(fix, fix[1:]) if b[1] >= a[1]]
    passo = median(difs) if difs else 0
    bons = [fix[0]]
    for d, w in fix[1:]:
        dd = max((d - bons[-1][0]).days, 1)
        if w >= bons[-1][1] and (passo == 0 or w - bons[-1][1] <= passo * dd * 4 + 1e-9):
            bons.append((d, w))
    span = (bons[-1][0] - bons[0][0]).days
    if len(bons) < 2 or not span:
        return None
    return round((bons[-1][1] - bons[0][1]) * dias_mes / span, 2), len(bons), bons[0], bons[-1]
