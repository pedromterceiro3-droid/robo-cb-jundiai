"""NF Stock (Alterdata) → BDs da planilha "Análise de NF stock".

1) Entra no portal nfstock.alterdata.com.br (CNPJ + senha do .env / segredo ROBO_ENV).
2) Baixa os relatórios do período (os mesmos do botão "Emitir relatório" do site):
   NF-e recebidas, Natureza da Operação (CFOP), NF-e emitidas, CT-e recebidos, NFS-e recebidas
   e o ZIP de XML das NF-e recebidas (para tirar as parcelas / vencimentos).
3) Reescreve só as abas BD da planilha, mexendo direto no XML do .xlsx
   (nada mais da planilha é tocado: fórmulas, links externos, filtros e formatação ficam iguais).
"""
from __future__ import annotations

import csv
import io
import re
import zipfile
from datetime import date, datetime, timedelta
from html import escape, unescape
from html.parser import HTMLParser
from xml.etree import ElementTree as ET

import httpx

BASE = "https://nfstock.alterdata.com.br"
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"


class ErroNFStock(RuntimeError):
    pass


# ---------------------------------------------------------------- leitura do portal
class _Tabela(HTMLParser):
    """Pega a primeira <table> do relatório: lista de linhas (lista de textos das células)."""

    def __init__(self):
        super().__init__()
        self.linhas, self._lin, self._cel, self._dentro, self._fim = [], None, None, 0, False

    def handle_starttag(self, tag, attrs):
        if self._fim:
            return
        if tag == "table":
            self._dentro += 1
        elif self._dentro and tag == "tr":
            self._lin = []
        elif self._dentro and tag in ("td", "th") and self._lin is not None:
            self._cel = []
        elif self._cel is not None and tag == "br":
            self._cel.append(" ")

    def handle_endtag(self, tag):
        if self._fim:
            return
        if tag in ("td", "th") and self._cel is not None:
            self._lin.append(re.sub(r"\s+", " ", "".join(self._cel)).strip())
            self._cel = None
        elif tag == "tr" and self._lin is not None:
            if self._lin:
                self.linhas.append(self._lin)
            self._lin = None
        elif tag == "table" and self._dentro:
            self._dentro -= 1
            self._fim = self._dentro == 0

    def handle_data(self, data):
        if self._cel is not None:
            self._cel.append(data)


def _tabela(html_txt: str) -> list[list[str]]:
    p = _Tabela()
    p.feed(html_txt)
    return p.linhas


def _num(txt: str) -> float | None:
    t = re.sub(r"[^\d,.-]", "", txt or "")
    if not t:
        return None
    if "," in t:  # formato brasileiro: 1.384,50
        return float(t.replace(".", "").replace(",", "."))
    return float(t)


def _cnpj_nome(txt: str) -> tuple[str, str]:
    """'77.595.395/0003-09 FRIMESA COOPERATIVA' -> ('77.595.395/0003-09', 'FRIMESA COOPERATIVA')"""
    m = re.match(r"\s*([\d./-]{11,18})\s*(.*)$", txt or "")
    return (m.group(1), m.group(2).strip()) if m else ("", (txt or "").strip())


def _data(txt: str) -> date | None:
    try:
        return datetime.strptime((txt or "").strip()[:10], "%d/%m/%Y").date()
    except ValueError:
        return None


class NFStock:
    def __init__(self, cnpj: str, senha: str):
        self.cnpj = re.sub(r"\D", "", cnpj)
        self.senha = senha
        # Accept-Language pt-BR: sem isso o site responde em inglês (datas mm/dd, ponto decimal, "Authorized"...)
        self.c = httpx.Client(base_url=BASE, headers={"User-Agent": UA, "Accept-Language": "pt-BR,pt;q=0.9"},
                              follow_redirects=True, timeout=90)
        self.logado = False

    def entrar(self):
        r = self.c.get("/Autenticacao/Login")
        tok = re.search(r'name="__RequestVerificationToken"[^>]*value="([^"]+)"', r.text)
        dados = {"Cnpj": self.cnpj, "Password": self.senha, "RememberMe": "false"}
        if tok:
            dados["__RequestVerificationToken"] = tok.group(1)
        r = self.c.post("/Autenticacao/Login", data=dados)
        if "/Autenticacao/Login" in str(r.url) or 'name="Password"' in r.text:
            msg = re.search(r'validation-summary-errors[^>]*>(.*?)</div>', r.text, re.S)
            txt = re.sub(r"<[^>]+>", " ", msg.group(1)) if msg else "CNPJ ou senha não aceitos"
            raise ErroNFStock("NF Stock não aceitou o login: " + re.sub(r"\s+", " ", unescape(txt)).strip())
        self.logado = True

    def _csv(self, caminho: str, de: date, ate: date, **extra) -> list[list[str]]:
        """Baixa o relatório em CSV (o mesmo botão "Arquivo .csv" do site) e devolve as linhas sem o cabeçalho."""
        if not self.logado:
            self.entrar()
        p = {"CpfCnpjUsuario": self.cnpj, "DataDe": de.strftime("%m/%d/%Y 00:00:00"),
             "DataAte": ate.strftime("%m/%d/%Y 00:00:00"), "OrdernarPor": "0", "ConsideraDataImportacao": "False"}
        p.update(extra)
        r = self.c.get(caminho, params=p)
        if "/Autenticacao/Login" in str(r.url):
            raise ErroNFStock("a sessão do NF Stock caiu no meio da busca")
        r.raise_for_status()
        if "html" in (r.headers.get("content-type") or ""):
            raise ErroNFStock(f"o NF Stock não devolveu o CSV de {caminho}")
        txt = r.content.decode("utf-8-sig", errors="replace")
        linhas = [l for l in csv.reader(io.StringIO(txt)) if any(c.strip() for c in l)]
        return linhas[1:]

    # cada função devolve as linhas exatamente nas colunas do CSV do site (= colunas da aba BD)
    def nfe(self, de, ate):
        # Série, Número, CPF/CNPJ, Fornecedor, UF, Chave de acesso, Origem, Status, Emissão, Total
        return [l[:9] + [_num(l[9])] for l in self._csv("/Nfe/Imprimir", de, ate, Tipo="Recebidas", Modelo="55", csv="true")
                if len(l) >= 10]

    def cfop(self, de, ate):
        # Número, CPF/CNPJ, Fornecedor, Emissão, Natureza da Operação, Total
        out = []
        for l in self._csv("/Nfe/ImprimirNaturezaOperacao", de, ate, Tipo="Recebidas", Modelo="55", csv="true"):
            if len(l) >= 6:
                n = re.sub(r"\D", "", l[0])
                out.append([int(n) if n else l[0], l[1], l[2], _data(l[3]), l[4], _num(l[5])])
        return out

    def emitidas(self, de, ate):
        # Série, Número, CPF/CNPJ, Destinatário, Chave de acesso, Origem, Status, Emissão, Total
        return [l[:8] + [_num(l[8])] for l in self._csv("/Nfe/Imprimir", de, ate, Tipo="Emitidas", Modelo="55", csv="true")
                if len(l) >= 9]

    def cte(self, de, ate):
        # Modelo, Série, Número, CPF/CNPJ, Fornecedor, UF, Chave de acesso, Origem, Status, Emissão,
        # Valor de Mercadoria, Valor da Prestação
        return [l[:10] + [_num(l[10]), _num(l[11])]
                for l in self._csv("/Cte/Imprimir", de, ate, Tipo="Recebidos", Status="CTe", csv="true") if len(l) >= 12]

    def nfse(self, de, ate):
        # Número, CPF/CNPJ, Prestador, Origem, Emissão, Valor da Prestação, Município, UF
        return [l[:5] + [_num(l[5])] + l[6:8] for l in self._csv("/Nfse/Imprimir", de, ate, Tipo="Recebidas",
                                                                  PorCompetencia="False", exportar="csv")
                if len(l) >= 8]

    def xml_nfe(self, de, ate) -> bytes:
        if not self.logado:
            self.entrar()
        dados = {"Tipo": "Recebidas", "StatusNfe": "Autorizada", "Destinatario": "", "Emissor": "",
                 "PeriodoNotas": "Customizado", "De": de.strftime("%d/%m/%Y"), "Ate": ate.strftime("%d/%m/%Y"),
                 "ArquivoXml": "true", "ArquivoPdf": "false", "ArquivoPdfUnico": "false",
                 "StatusManifestacao": "-1", "NomeArquivoComNumero": "True"}
        r = self.c.post("/Downloads/Nfes", data=dados, timeout=300)
        r.raise_for_status()
        if not r.content.startswith(b"PK"):
            return b""  # período sem notas (o site devolve a página de novo)
        return r.content

    def notas_xml(self, de, ate) -> list:
        """XML de todas as NF-e recebidas do período (já sem namespace)."""
        return _ler_xmls(self.xml_nfe(de, ate))


def _ler_xmls(z: bytes) -> list:
    if not z:
        return []
    out = []
    with zipfile.ZipFile(io.BytesIO(z)) as zf:
        for nome in sorted(zf.namelist()):
            if not nome.lower().endswith(".xml"):
                continue
            try:
                raiz = _sem_ns(ET.fromstring(zf.read(nome)))
            except ET.ParseError:
                continue
            if raiz.find(".//infNFe") is not None:
                out.append(raiz)
    return out


def parcelas(notas: list) -> list[list]:
    """Uma linha por parcela (duplicata) das NF-e recebidas, no formato da aba 'BD arquivo PDF'."""
    out = []
    for raiz in notas:
        if _eh_devolucao(raiz):
            continue
        out.extend(_parcelas_xml(raiz, ""))
    return out


def _eh_devolucao(raiz) -> bool:
    inf = raiz.find(".//infNFe")
    return (inf.findtext("ide/tpNF") or "").strip() == "0" or (inf.findtext("ide/finNFe") or "").strip() == "4"


def _br(v: float) -> str:
    return f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _num_chave(ch: str) -> str:
    return str(int(ch[25:34])) if len(ch) == 44 and ch[25:34].isdigit() else ""


def devolucoes(notas: list, nfs: list[list]) -> list[list]:
    """Notas de devolução/anulação emitidas pelo fornecedor em formulário próprio (NF-e de ENTRADA),
    ligadas à NF de venda de origem. nfs = linhas do CSV de NF-e recebidas (de um período maior),
    no formato da aba 'BD NF stock NF'. Colunas da aba 'BD devoluções':
    Chave devolução, Nº, Série, CPF/CNPJ, Fornecedor, Emissão, Natureza, Valor, Chave NF origem,
    Nº NF origem, Emissão origem, Valor NF origem, Tipo, Como achou, Justificativa (devolução), Justificativa (origem)"""
    por_chave = {l[5]: l for l in nfs if len(l) >= 10}
    usadas = set()
    devs = []
    for raiz in notas:
        if not _eh_devolucao(raiz):
            continue
        inf = raiz.find(".//infNFe")
        t = lambda c: (inf.findtext(c) or "").strip()
        chave = (inf.get("Id") or "").replace("NFe", "")
        cnpj = re.sub(r"\D", "", t("emit/CNPJ") or t("emit/CPF"))
        em = _data_iso(t("ide/dhEmi") or t("ide/dEmi"))
        valor = _f(t("total/ICMSTot/vNF")) or 0.0
        refs = [r.text.strip() for r in inf.findall("ide/NFref/refNFe") if r.text]
        como = "Chave referenciada na nota"
        if not refs:
            obs = t("infAdic/infCpl") + " " + t("infAdic/infAdFisco")
            refs = [k for k in re.findall(r"(?<!\d)\d{44}(?!\d)", obs) if k != chave]
            como = "Chave citada nas observações"
        refs = list(dict.fromkeys(refs))
        if not refs:  # sem chave: mesma empresa (raiz do CNPJ), mesmo valor, venda anterior ainda não ligada
            cands = []
            for l in nfs:
                if len(l) < 10 or l[5] == chave or l[5] in usadas:
                    continue
                if re.sub(r"\D", "", l[2])[:8] != cnpj[:8] or l[9] is None or abs(l[9] - valor) >= 0.01:
                    continue
                d = _data(l[8])
                if em and d and d > em:
                    continue
                cands.append((d or date.min, l[5]))
            if cands:
                refs = [max(cands)[1]]
                como = "Mesmo fornecedor e mesmo valor"
        usadas.update(refs)
        devs.append({"chave": chave, "num": t("ide/nNF"), "serie": t("ide/serie"), "cnpj": _fmt_doc(cnpj),
                     "nome": t("emit/xNome"), "em": em, "nat": t("ide/natOp"), "valor": valor,
                     "refs": refs, "como": como if refs else "Não achei a NF de origem"})
    # soma das devoluções por NF de origem (pode haver mais de uma devolução para a mesma venda)
    grupo = {}
    for d in devs:
        if d["refs"]:
            grupo.setdefault(d["refs"][0], []).append(d)
    out = []
    for d in devs:
        ref = d["refs"][0] if d["refs"] else ""
        orig = por_chave.get(ref)
        n_orig = ", ".join(str(por_chave[r][1]) if r in por_chave else _num_chave(r) for r in d["refs"])
        v_orig = orig[9] if orig else None
        irmas = grupo.get(ref, [d])
        soma = sum(x["valor"] for x in irmas)
        nums_dev = ", ".join(x["num"] for x in irmas)
        if not ref:
            tipo, j_dev, j_orig = "Sem NF de origem", "Devolução própria - NF de origem não identificada", ""
        elif v_orig is None:
            tipo = "Origem fora do período"
            j_dev = f"Devolução própria - NF origem nº {n_orig}"
            j_orig = f"Devolução própria - NF nº {nums_dev}"
        elif abs(soma - v_orig) < 0.01:
            tipo = "Total"
            j_dev = f"Devolução própria - NF origem nº {n_orig}"
            j_orig = f"Devolução própria - anulada pela NF nº {nums_dev}"
        else:
            tipo = "Parcial"
            j_dev = f"Devolução própria parcial - NF origem nº {n_orig}"
            j_orig = f"Devolução própria parcial (R$ {_br(soma)} de R$ {_br(v_orig)}) - NF nº {nums_dev}"
        out.append([d["chave"], d["num"], d["serie"], d["cnpj"], d["nome"],
                    d["em"].strftime("%d/%m/%Y") if d["em"] else "", d["nat"], d["valor"], ref, n_orig,
                    orig[8] if orig else "", v_orig, tipo, d["como"], j_dev, j_orig])
    return out


def _sem_ns(raiz):
    for el in raiz.iter():
        if isinstance(el.tag, str) and "}" in el.tag:
            el.tag = el.tag.split("}", 1)[1]
    return raiz


def _fmt_doc(d: str) -> str:
    d = re.sub(r"\D", "", d or "")
    if len(d) == 14:
        return f"{d[:2]}.{d[2:5]}.{d[5:8]}/{d[8:12]}-{d[12:]}"
    if len(d) == 11:
        return f"{d[:3]}.{d[3:6]}.{d[6:9]}-{d[9:]}"
    return d


def _parcelas_xml(raiz, arquivo: str) -> list[list]:
    raiz = _sem_ns(raiz)
    inf = raiz.find(".//infNFe")
    if inf is None:
        return []
    t = lambda caminho: (inf.findtext(caminho) or "").strip()
    chave = (inf.get("Id") or "").replace("NFe", "")
    numero = int(t("ide/nNF") or 0) or t("ide/nNF")
    serie = t("ide/serie").zfill(3)
    emit = _fmt_doc(t("emit/CNPJ") or t("emit/CPF"))
    nome = t("emit/xNome")
    emissao = _data_iso(t("ide/dhEmi") or t("ide/dEmi"))
    total = _f(t("total/ICMSTot/vNF"))
    dups = inf.findall("cobr/dup")
    if not dups:
        return [[chave, numero, serie, emit, nome, emissao, total, "", None, None, "", "XML"]]
    return [[chave, numero, serie, emit, nome, emissao, total, (d.findtext("nDup") or "").strip(),
             _data_iso(d.findtext("dVenc") or ""), _f(d.findtext("vDup") or ""), "", "XML"] for d in dups]


def _data_iso(txt: str) -> date | None:
    try:
        return date.fromisoformat(txt.strip()[:10])
    except ValueError:
        return None


def _f(txt: str) -> float | None:
    try:
        return float(txt)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------- escrita na planilha
# aba -> (linha onde começam os dados, tipo de cada coluna: s=texto, n=número, d=data)
ABAS = {
    "BD NF stock CTE": (3, "ssssssssssnn"),
    "BD NF stock NFSE": (3, "sssssnss"),
    "BD NF stock NF": (3, "sssssssssn"),
    "BD de CFOP": (3, "nssdsn"),
    "BD emitidas": (3, "ssssssssn"),
    "BD arquivo PDF": (2, "snsssdnsdnss"),
    "BD devoluções": (3, "sssssssnsssnssss"),
}

_NS = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_RNS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def _col(n: int) -> str:
    s = ""
    n += 1
    while n:
        n, r = divmod(n - 1, 26)
        s = chr(65 + r) + s
    return s


def _serial(d: date) -> int:
    return (d - date(1899, 12, 30)).days


def _abas_arquivos(z: zipfile.ZipFile) -> dict[str, str]:
    wb = z.read("xl/workbook.xml").decode("utf-8")
    rels = z.read("xl/_rels/workbook.xml.rels").decode("utf-8")
    alvo = {m.group(1): m.group(2) for m in re.finditer(r'<Relationship [^>]*?Id="([^"]+)"[^>]*?Target="([^"]+)"', rels)}
    alvo.update({m.group(2): m.group(1) for m in re.finditer(r'<Relationship [^>]*?Target="([^"]+)"[^>]*?Id="([^"]+)"', rels)})
    out = {}
    for m in re.finditer(r'<sheet [^>]*?name="([^"]+)"[^>]*?r:id="([^"]+)"', wb):
        t = alvo.get(m.group(2), "")
        t = t.lstrip("/")
        out[unescape(m.group(1))] = t if t.startswith("xl/") else "xl/" + t
    return out


def _filtros_visiveis(xml: str) -> dict[int, set[str]]:
    """autoFilter com <filters><filter val> → coluna (0-based) → valores que ficam visíveis."""
    out = {}
    af = re.search(r"<autoFilter\b.*?</autoFilter>", xml, re.S)
    if not af:
        return out
    for fc in re.finditer(r'<filterColumn colId="(\d+)"[^>]*>(.*?)</filterColumn>', af.group(0), re.S):
        corpo = fc.group(2)
        if "<filters" not in corpo:
            continue
        vals = {unescape(v).strip().lower() for v in re.findall(r'<filter val="([^"]*)"', corpo)}
        if 'blank="1"' in corpo:
            vals.add("")
        out[int(fc.group(1))] = vals
    return out


def _reescrever_aba(xml: str, inicio: int, tipos: str, linhas: list[list]) -> str:
    i = xml.find("<sheetData")
    j = xml.find("</sheetData>")
    if i < 0:
        raise ErroNFStock("aba sem dados no formato esperado")
    abre = xml[i:xml.find(">", i) + 1]
    if abre.endswith("/>"):  # <sheetData/>
        corpo, j = "", i + len(abre)
        abre = "<sheetData>"
    else:
        corpo = xml[i + len(abre):j]
        j += len("</sheetData>")
    linhas_xml = re.findall(r"<row\b[^>]*?(?:/>|>.*?</row>)", corpo, re.S)
    num = lambda r: int(re.search(r'\br="(\d+)"', r).group(1))
    cab = [r for r in linhas_xml if num(r) < inicio]
    modelo = next((r for r in linhas_xml if num(r) >= inicio), None)
    # estilo de cada coluna (pega da 1ª linha de dados que já existia)
    estilos, extras = {}, []
    if modelo:
        for c in re.finditer(r'<c r="([A-Z]+)\d+"([^>]*?)(?:/>|>.*?</c>)', modelo, re.S):
            s = re.search(r'\bs="(\d+)"', c.group(2))
            estilos[c.group(1)] = f' s="{s.group(1)}"' if s else ""
        ncol = len(tipos)
        extras = [k for k in estilos if k not in {_col(x) for x in range(ncol)}]
        extras.sort(key=lambda k: (len(k), k))
    attr_lin = ""
    if modelo:
        a = re.match(r"<row\b([^>]*?)/?>", modelo).group(1)
        a = re.sub(r'\s(r|hidden|spans)="[^"]*"', "", a)
        attr_lin = a
    filtros = _filtros_visiveis(xml)
    novas = []
    ultimo = len(tipos)
    for k, lin in enumerate(linhas):
        r = inicio + k
        cel = []
        oculta = False
        for ci, tipo in enumerate(tipos):
            v = lin[ci] if ci < len(lin) else None
            ref = f"{_col(ci)}{r}"
            st = estilos.get(_col(ci), "")
            if ci in filtros and str(v if v is not None else "").strip().lower() not in filtros[ci]:
                oculta = True
            if v is None or v == "":
                cel.append(f'<c r="{ref}"{st}/>')
            elif tipo == "n" and isinstance(v, (int, float)):
                cel.append(f'<c r="{ref}"{st}><v>{repr(float(v)) if isinstance(v, float) else v}</v></c>')
            elif tipo == "d" and isinstance(v, date):
                cel.append(f'<c r="{ref}"{st}><v>{_serial(v)}</v></c>')
            else:
                txt = escape(str(v), quote=False)
                cel.append(f'<c r="{ref}"{st} t="inlineStr"><is><t xml:space="preserve">{txt}</t></is></c>')
        for col in extras:  # colunas vazias formatadas que já existiam ao lado
            cel.append(f'<c r="{col}{r}"{estilos[col]}/>')
        ultimo = max(ultimo, len(tipos) + len(extras))
        hid = ' hidden="1"' if oculta else ""
        novas.append(f'<row r="{r}"{attr_lin}{hid}>{"".join(cel)}</row>')
    if not linhas and modelo:  # mantém uma linha vazia formatada para servir de modelo na próxima vez
        cel = [f'<c r="{_col(ci)}{inicio}"{estilos.get(_col(ci), "")}/>' for ci in range(len(tipos))]
        cel += [f'<c r="{col}{inicio}"{estilos[col]}/>' for col in extras]
        novas.append(f'<row r="{inicio}"{attr_lin}>{"".join(cel)}</row>')
    novo = xml[:i] + abre + "".join(cab) + "".join(novas) + "</sheetData>" + xml[j:]
    fim = inicio + len(linhas) - 1 if linhas else inicio
    ult_col = _col(max(len(tipos), ultimo) - 1)
    novo = re.sub(r'<dimension ref="[^"]*"/>', f'<dimension ref="A1:{ult_col}{max(fim, inicio)}"/>', novo, count=1)
    # filtro automático acompanha o tamanho novo
    novo = re.sub(r'(<autoFilter ref=")([A-Z]+)(\d+):([A-Z]+)\d+(")',
                  lambda m: f"{m.group(1)}{m.group(2)}{m.group(3)}:{m.group(4)}{max(fim, int(m.group(3)) + 1)}{m.group(5)}",
                  novo, count=1)
    return novo


def preencher_planilha(xlsx: bytes, bds: dict[str, list[list]]) -> bytes:
    """Devolve o .xlsx com as abas BD trocadas pelos dados novos. Nada mais é alterado."""
    zin = zipfile.ZipFile(io.BytesIO(xlsx))
    arquivos = _abas_arquivos(zin)
    faltam = [a for a in bds if a not in arquivos]
    if faltam:
        raise ErroNFStock("a planilha não tem as abas: " + ", ".join(faltam))
    trocar = {}
    for aba, linhas in bds.items():
        inicio, tipos = ABAS[aba]
        caminho = arquivos[aba]
        trocar[caminho] = _reescrever_aba(zin.read(caminho).decode("utf-8"), inicio, tipos, linhas)
    wb = zin.read("xl/workbook.xml").decode("utf-8")
    if "<calcPr" in wb:
        wb = re.sub(r"<calcPr\b([^>]*?)/>", lambda m: "<calcPr" + re.sub(r'\sfullCalcOnLoad="[^"]*"', "", m.group(1))
                    + ' fullCalcOnLoad="1"/>', wb, count=1)
    else:
        wb = wb.replace("</workbook>", '<calcPr fullCalcOnLoad="1"/></workbook>')
    trocar["xl/workbook.xml"] = wb
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            dado = trocar[item.filename].encode("utf-8") if item.filename in trocar else zin.read(item.filename)
            zout.writestr(item, dado)
    return out.getvalue()


def buscar_bds(cnpj: str, senha: str, de: date, ate: date, dest_nome: str = "") -> dict[str, list[list]]:
    nf = NFStock(cnpj, senha)
    nf.entrar()
    nfe = nf.nfe(de, ate)
    notas = nf.notas_xml(de, ate)
    # para achar a venda de origem das devoluções, olha também os 90 dias antes do período
    nfe_ampla = nf.nfe(de - timedelta(days=90), ate) if notas else []
    return {
        "BD NF stock CTE": nf.cte(de, ate),
        "BD NF stock NFSE": nf.nfse(de, ate),
        "BD NF stock NF": nfe,
        "BD de CFOP": nf.cfop(de, ate),
        "BD emitidas": nf.emitidas(de, ate),
        "BD arquivo PDF": parcelas(notas),
        "BD devoluções": devolucoes(notas, nfe_ampla),
    }


def resumo(bds: dict[str, list[list]]) -> list[tuple[str, int, float]]:
    """(aba, quantidade de linhas, soma da última coluna de valor)"""
    col_valor = {"BD NF stock CTE": 11, "BD NF stock NFSE": 5, "BD NF stock NF": 9, "BD de CFOP": 5,
                 "BD emitidas": 8, "BD arquivo PDF": 9, "BD devoluções": 7}
    out = []
    for aba, linhas in bds.items():
        c = col_valor.get(aba)
        soma = sum(l[c] for l in linhas if c is not None and isinstance(l[c], (int, float)))
        out.append((aba, len(linhas), soma))
    return out
