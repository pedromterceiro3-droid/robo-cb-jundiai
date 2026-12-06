"""Imagem da fila de espera no mesmo jeito da tela da Tagme (cartões por grupo)."""
from __future__ import annotations

import io
from datetime import datetime, timezone

from PIL import Image, ImageDraw

from cardapio_imagem import _fonte

L = 1000            # largura da imagem
M = 24              # margem
FUNDO = (248, 249, 251)
BRANCO = (255, 255, 255)
TEXTO = (17, 24, 39)
CINZA = (107, 114, 128)
LINHA = (229, 231, 235)
LARANJA = (249, 96, 22)
AMARELO = (245, 196, 81)
AMARELO_FUNDO = (255, 251, 235)
AZUL = (59, 130, 246)
AZUL_BARRA = (148, 163, 184)
VERDE = (22, 163, 74)

F = {}


def f(tipo, tam):
    k = (tipo, tam)
    if k not in F:
        F[k] = _fonte(tipo, tam)
    return F[k]


def _dt(s):
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except Exception:
        return None


def _hms(seg: float) -> str:
    seg = max(0, int(seg))
    return f"{seg // 3600}:{seg % 3600 // 60:02d}:{seg % 60:02d}"


def _hex(c: str, padrao):
    try:
        c = c.lstrip("#")
        return tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))
    except Exception:
        return padrao


def _origem(o: dict) -> str:
    lab = str(o.get("originLabel") or "").lower()
    if "host" in lab:
        return "Hostess"
    if "qr" in lab:
        return "QR Code"
    if "google" in lab:
        return "Google"
    if "widget" in lab or "site" in lab or "web" in lab:
        return "Site"
    return "Cliente" if lab else ""


def _chip(d: ImageDraw.ImageDraw, x, y, texto, borda, cor_txt, fundo=None, tam=17, negrito=False):
    fo = f("negrito" if negrito else "normal", tam)
    w = d.textlength(texto, font=fo) + 20
    d.rounded_rectangle([x, y, x + w, y + tam + 14], radius=(tam + 14) // 2, fill=fundo or BRANCO,
                        outline=borda, width=2)
    d.text((x + 10, y + 6), texto, font=fo, fill=cor_txt)
    return x + w + 8


def desenhar(itens: list[dict], nome_de, titulo="Fila de espera", agora: datetime | None = None,
             max_cartoes: int = 18, novos: set | None = None) -> bytes:
    """itens: entradas da fila (formato da Tagme). nome_de(o) -> primeiro nome do cliente."""
    agora = agora or datetime.now(timezone.utc)
    chamados = sorted([o for o in itens if str(o.get("status")).lower() == "notified"],
                      key=lambda o: o.get("position") or 999)
    aguardando = sorted([o for o in itens if str(o.get("status")).lower() != "notified"],
                        key=lambda o: o.get("position") or 999)
    grupos = [("Já avisados — aguardando chegada", chamados, True), ("Aguardando", aguardando, False)]
    mostrar = []
    resto = max_cartoes
    for nome, lst, cham in grupos:
        if lst and resto > 0:
            mostrar.append((nome, lst[:resto], cham, len(lst)))
            resto -= len(lst[:resto])
    total = len(itens)
    sobra = total - sum(len(x[1]) for x in mostrar)

    CARD, G, CW = 192, 14, 660      # altura do cartão, espaço entre cartões, largura do cartão
    n = sum(len(lst) for _, lst, _, _ in mostrar)
    # colunas para a imagem ficar perto de "quadrada" e aparecer inteira no Telegram
    cols = 1 if n <= 2 else 2 if n <= 6 else 3
    largura = 2 * M + cols * CW + (cols - 1) * G
    linhas = lambda k: -(-k // cols)
    altura = M + 70 + sum(60 + linhas(len(lst)) * (CARD + G) for _, lst, _, _ in mostrar) \
        + (50 if sobra > 0 else 0) + M
    img = Image.new("RGB", (largura, max(altura, 200)), FUNDO)
    d = ImageDraw.Draw(img)

    # cabeçalho
    pessoas = sum(int(o.get("partySize") or 0) for o in itens)
    d.text((M, M), titulo, font=f("negrito", 30), fill=TEXTO)
    hora = agora.astimezone(timezone.utc).timestamp() - 3 * 3600
    sub = f"{total} grupo{'s' if total != 1 else ''} · {pessoas} pessoa{'s' if pessoas != 1 else ''} · " \
          f"atualizado {datetime.fromtimestamp(hora, timezone.utc):%H:%M}"
    d.text((M, M + 40), sub, font=f("normal", 19), fill=CINZA)
    y = M + 82

    for nome, lst, cham, n in mostrar:
        # etiqueta da seção (como a da Tagme)
        fo = f("negrito", 18)
        w = d.textlength(nome, font=fo)
        d.rounded_rectangle([M, y, M + w + 70, y + 36], radius=18, fill=AMARELO_FUNDO, outline=AMARELO, width=2)
        d.text((M + 14, y + 8), nome, font=fo, fill=(120, 80, 10))
        d.ellipse([M + w + 26, y + 5, M + w + 56, y + 31], fill=(254, 240, 199))
        num = str(n)
        d.text((M + w + 41 - d.textlength(num, font=fo) / 2, y + 7), num, font=fo, fill=(120, 80, 10))
        y += 54
        y_sec = y
        for i, o in enumerate(lst):
            x0 = M + (i % cols) * (CW + G)
            x1 = x0 + CW
            y = y_sec + (i // cols) * (CARD + G)
            d.rounded_rectangle([x0, y, x1, y + CARD], radius=14,
                                fill=AMARELO_FUNDO if cham else BRANCO, outline=LINHA, width=2)
            d.rounded_rectangle([x0, y, x0 + 8, y + CARD], radius=4, fill=AMARELO if cham else AZUL_BARRA)
            cx, cy = x0 + 26, y + 16
            # status
            if cham:
                xx = _chip(d, cx, cy, "Chamado", AMARELO, (146, 64, 14), BRANCO, 16)
                t = _dt(o.get("lastNotifiedAt") or o.get("notifiedAt"))
                if t:
                    vezes = int(o.get("notifyCount") or 1)
                    d.text((xx + 4, cy + 6), f"Chamado há {_hms((agora - t).total_seconds())}"
                           + (f"  ({vezes}x)" if vezes > 1 else ""), font=f("negrito", 17), fill=LARANJA)
            else:
                _chip(d, cx, cy, "Aguardando", (147, 197, 253), (29, 78, 216), (239, 246, 255), 16)
            # linha tracejada
            for xx in range(cx, x1 - 24, 12):
                d.line([xx, cy + 42, xx + 6, cy + 42], fill=LINHA, width=2)
            # posição + nome
            ny = cy + 56
            pos = f"#{o.get('position') or '?'}"
            fo = f("negrito", 22)
            wp = d.textlength(pos, font=fo) + 18
            d.rounded_rectangle([cx, ny, cx + wp, ny + 32], radius=16, fill=LARANJA)
            d.text((cx + 9, ny + 3), pos, font=fo, fill=BRANCO)
            nome_cli = nome_de(o) or "Sem nome"
            while d.textlength(nome_cli, font=f("negrito", 27)) > x1 - cx - wp - 30 and len(nome_cli) > 3:
                nome_cli = nome_cli[:-2] + "…"
            d.text((cx + wp + 12, ny), nome_cli, font=f("negrito", 27), fill=TEXTO)
            # etiquetas
            ty = ny + 42
            xx = cx
            if novos and str(o.get("entryId") or o.get("id")) in novos:
                xx = _chip(d, xx, ty, "NOVO", LARANJA, BRANCO, LARANJA, 15, negrito=True)
            if o.get("publicCode"):
                xx = _chip(d, xx, ty, str(o["publicCode"]), (209, 213, 219), (55, 65, 81), BRANCO, 15)
            org = _origem(o)
            if org:
                xx = _chip(d, xx, ty, org, (134, 239, 172), (21, 128, 61), (240, 253, 244), 15)
            lista = (o.get("waitlist") or {}).get("name") if isinstance(o.get("waitlist"), dict) else None
            if lista:
                xx = _chip(d, xx, ty, str(lista), (254, 205, 211), (234, 88, 12), (255, 241, 242), 15)
            pr = o.get("priorityLabel")
            if isinstance(pr, dict):
                nm = pr.get("name")
                nm = (nm.get("ptBr") or nm.get("en")) if isinstance(nm, dict) else nm
                if nm:
                    cor = _hex(str(pr.get("color") or ""), VERDE)
                    xx = _chip(d, xx, ty, f"● {nm}", cor, cor, BRANCO, 15, negrito=True)
            if o.get("vip"):
                xx = _chip(d, xx, ty, "VIP", (250, 204, 21), (161, 98, 7), (254, 252, 232), 15, negrito=True)
            if o.get("isBirthdayToday"):
                xx = _chip(d, xx, ty, "Aniversário hoje", (244, 114, 182), (190, 24, 93), (253, 242, 248), 15,
                           negrito=True)
            # números
            sy = ty + 38
            partes = []
            p = int(o.get("partySize") or 0)
            partes.append(f"{p} pessoa{'s' if p != 1 else ''}")
            if o.get("estimatedWaitMinutes") not in (None, ""):
                partes.append(f"~{o['estimatedWaitMinutes']} min est.")
            t = _dt(o.get("joinedAt"))
            if t:
                partes.append(f"esperando {_hms((agora - t).total_seconds())}")
            xx = cx
            for i, ptxt in enumerate(partes):
                fo = f("negrito", 18)
                d.text((xx, sy), ptxt, font=fo, fill=(55, 65, 81))
                xx += d.textlength(ptxt, font=fo) + 16
                if i < len(partes) - 1:
                    d.line([xx - 8, sy + 2, xx - 8, sy + 22], fill=LINHA, width=2)
                    xx += 8
        y = y_sec + linhas(len(lst)) * (CARD + G) + 6
    if sobra > 0:
        d.text((M, y + 6), f"+ {sobra} grupo(s) na fila (veja na Tagme)", font=f("negrito", 19), fill=CINZA)

    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    return buf.getvalue()
