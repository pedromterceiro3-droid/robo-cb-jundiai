"""Imagem com o estado dos ar-condicionados (um quadrinho por aparelho, agrupado por área)."""
from __future__ import annotations

import io
import unicodedata
from datetime import datetime, timedelta, timezone

from PIL import Image, ImageDraw

from cardapio_imagem import _fonte

M, G, TW, TH, COLS = 26, 14, 300, 150, 6
FUNDO = (246, 247, 249)
BRANCO = (255, 255, 255)
TEXTO = (17, 24, 39)
CINZA = (107, 114, 128)
LINHA = (229, 231, 235)
VERDE = (22, 163, 74)
VERDE_F = (240, 253, 244)
VERMELHO = (220, 38, 38)
VERMELHO_F = (254, 242, 242)
AMARELO = (202, 138, 4)
AMARELO_F = (254, 249, 195)
AZUL = (37, 99, 235)

MODOS = {"COOL": "Frio", "HEAT": "Quente", "FAN": "Ventilar", "DRY": "Desumidificar", "AUTO": "Automático"}
VENT = {"LOW": "baixa", "MED": "média", "MID": "média", "HIGH": "alta", "AUTO": "auto", "POWER": "turbo"}

# códigos LG mais comuns (o manual do aparelho é a referência final)
ERROS = {"1": "sensor de temperatura do ambiente", "2": "sensor do tubo (entrada)",
         "3": "comunicação com o controle com fio", "4": "bomba de dreno / boia (água)",
         "5": "comunicação entre unidade interna e externa", "6": "sensor do tubo (saída)",
         "9": "memória da placa (EEPROM)", "10": "motor do ventilador",
         "242": "comunicação de rede com a central"}

_F = {}


def f(tipo, tam):
    if (tipo, tam) not in _F:
        _F[(tipo, tam)] = _fonte(tipo, tam)
    return _F[(tipo, tam)]


def erro_txt(cod: str) -> str:
    cod = str(cod or "0").lstrip("0") or "0"
    return f"CH{cod.zfill(2)}" + (f" ({ERROS[cod]})" if cod in ERROS else "")


def _norm(t):
    return "".join(c for c in unicodedata.normalize("NFKD", t or "") if not unicodedata.combining(c)).upper()


def area(nome: str) -> str:
    n = _norm(nome)
    for chave, rotulo in (("JERI", "Salão Jeri"), ("CANOA", "Salão Canoa"), ("EVENTO", "Eventos"),
                          ("RECEP", "Recepção"), ("BAR", "Bar")):
        if n.startswith(chave):
            return rotulo
    return "Apoio e escritórios"


ORDEM = ["Salão Jeri", "Salão Canoa", "Eventos", "Recepção", "Bar", "Apoio e escritórios"]


def _num(x):
    return "—" if x is None else (f"{x:.1f}".replace(".", ",").replace(",0", "") + "°")


def _pill(d, x, y, txt, cor, fundo, tam=16):
    fo = f("negrito", tam)
    w = d.textlength(txt, font=fo) + 22
    d.rounded_rectangle([x, y, x + w, y + tam + 12], radius=(tam + 12) // 2, fill=fundo)
    d.ellipse([x + 8, y + (tam + 12) // 2 - 4, x + 16, y + (tam + 12) // 2 + 4], fill=cor)
    d.text((x + 20, y + 5), txt, font=fo, fill=cor)
    return x + w + 6


def desenhar(unidades: list[dict], gerado: str | None = None) -> bytes:
    grupos = {}
    for u in sorted(unidades, key=lambda u: _norm(u["nome"])):
        grupos.setdefault(area(u["nome"]), []).append(u)
    ordem = [a for a in ORDEM if a in grupos]
    altura = M + 96 + sum(48 + -(-len(grupos[a]) // COLS) * (TH + G) for a in ordem) + M
    largura = 2 * M + COLS * TW + (COLS - 1) * G
    img = Image.new("RGB", (largura, altura), FUNDO)
    d = ImageDraw.Draw(img)

    lig = sum(1 for u in unidades if u.get("ligado"))
    err = sum(1 for u in unidades if str(u.get("erro", "0")) not in ("0", ""))
    d.text((M, M), "Ar-condicionado – CB Jundiaí", font=f("negrito", 32), fill=TEXTO)
    hora = ""
    if gerado:
        try:
            hora = (datetime.fromisoformat(gerado) - timedelta(hours=3)).strftime("%d/%m %H:%M")
        except Exception:
            pass
    x = _pill(d, M, M + 48, f"{lig} ligado{'s' if lig != 1 else ''}", VERDE, VERDE_F, 18)
    x = _pill(d, x, M + 48, f"{len(unidades) - lig} desligado{'s' if len(unidades) - lig != 1 else ''}",
              CINZA, (243, 244, 246), 18)
    if err:
        x = _pill(d, x, M + 48, f"{err} com erro", VERMELHO, VERMELHO_F, 18)
    if hora:
        d.text((x + 10, M + 52), f"atualizado {hora}", font=f("normal", 18), fill=CINZA)
    y = M + 96

    for a in ordem:
        lst = grupos[a]
        on = sum(1 for u in lst if u.get("ligado"))
        d.text((M, y + 6), a, font=f("negrito", 22), fill=TEXTO)
        d.text((M + d.textlength(a, font=f("negrito", 22)) + 12, y + 10), f"{on}/{len(lst)} ligados",
               font=f("normal", 17), fill=CINZA)
        y += 48
        for i, u in enumerate(lst):
            x0 = M + (i % COLS) * (TW + G)
            y0 = y + (i // COLS) * (TH + G)
            tem_erro = str(u.get("erro", "0")) not in ("0", "")
            ligado = u.get("ligado")
            borda = VERMELHO if tem_erro else (VERDE if ligado else LINHA)
            fundo = VERMELHO_F if tem_erro else (VERDE_F if ligado else BRANCO)
            d.rounded_rectangle([x0, y0, x0 + TW, y0 + TH], radius=14, fill=fundo, outline=borda,
                                width=3 if (ligado or tem_erro) else 2)
            nome = u["nome"]
            while d.textlength(nome, font=f("negrito", 21)) > TW - 30 and len(nome) > 4:
                nome = nome[:-2] + "…"
            d.text((x0 + 16, y0 + 12), nome, font=f("negrito", 21), fill=TEXTO)
            if tem_erro:
                _pill(d, x0 + 14, y0 + 44, f"Erro CH{str(u['erro']).zfill(2)}", VERMELHO, BRANCO, 15)
            elif ligado:
                _pill(d, x0 + 14, y0 + 44, "Ligado", VERDE, BRANCO, 15)
            else:
                _pill(d, x0 + 14, y0 + 44, "Desligado", CINZA, (243, 244, 246), 15)
            d.text((x0 + 16, y0 + 82), f"Ambiente {_num(u.get('temp'))}  ·  ajuste {_num(u.get('alvo'))}",
                   font=f("negrito", 17), fill=(55, 65, 81))
            linha = MODOS.get(str(u.get("modo")).upper(), str(u.get("modo") or "").title())
            if u.get("vent"):
                linha += f" · vent. {VENT.get(str(u['vent']).upper(), str(u['vent']).lower())}"
            d.text((x0 + 16, y0 + 110), linha, font=f("normal", 16), fill=CINZA)
            if u.get("filtro"):
                fo = f("negrito", 13)
                t = "limpar filtro"
                w = d.textlength(t, font=fo) + 14
                d.rounded_rectangle([x0 + TW - w - 12, y0 + 112, x0 + TW - 12, y0 + 134], radius=10,
                                    fill=AMARELO_F)
                d.text((x0 + TW - w - 5, y0 + 115), t, font=fo, fill=AMARELO)
        y += -(-len(lst) // COLS) * (TH + G)

    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    return buf.getvalue()
