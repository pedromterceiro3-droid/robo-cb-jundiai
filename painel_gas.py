"""Manoplas do gás medidas pela cor (27/12): na foto certa do Glauber o Gemini disse duas vezes "3 abertas".
Aqui não há opinião: acha as peças azuis compridas encostadas no cano amarelo e mede para onde apontam.
Os 3 canos com manopla são horizontais: manopla em pé = fechada; deitada = aberta."""
from __future__ import annotations

import io
import math

LADO = 480  # a foto é reduzida: rápido e sem ruído


def _pecas(mask, w, h):
    """Grupos de pontos vizinhos (8 direções), do maior para o menor."""
    visto, out = bytearray(w * h), []
    for ini in range(w * h):
        if not mask[ini] or visto[ini]:
            continue
        pilha, pts = [ini], []
        visto[ini] = 1
        while pilha:
            p = pilha.pop()
            x, y = p % w, p // w
            pts.append((x, y))
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    nx, ny = x + dx, y + dy
                    if 0 <= nx < w and 0 <= ny < h:
                        q = ny * w + nx
                        if mask[q] and not visto[q]:
                            visto[q] = 1
                            pilha.append(q)
        out.append(pts)
    return sorted(out, key=len, reverse=True)


def _emendar(mask, w, h, k: int = 5):
    out = bytearray(mask)
    for passo, n, linhas in ((1, w, h), (w, h, w)):  # deitado e em pé
        for L in range(linhas):
            base, ult = (L * w if passo == 1 else L), None
            for i in range(n):
                q = base + i * passo
                if mask[q]:
                    if ult is not None and 1 < i - ult <= k:
                        for z in range(ult + 1, i):
                            out[base + z * passo] = 1
                    ult = i
    return out


def medir(foto: bytes) -> dict:
    """{'fechadas', 'abertas', 'tortas', 'pecas'}. Só conta peça azul comprida encostada em cano amarelo."""
    from PIL import Image, ImageOps
    im = ImageOps.exif_transpose(Image.open(io.BytesIO(foto))).convert("RGB")
    im.thumbnail((LADO, LADO))
    w, h = im.size
    hsv = list(im.convert("HSV").getdata())  # 0-255 em cada canal
    azul = bytearray(1 if 142 <= a <= 172 and s >= 120 and v >= 55 else 0 for a, s, v in hsv)
    amarelo = bytearray(1 if 24 <= a <= 45 and s >= 140 and v >= 90 else 0 for a, s, v in hsv)
    # emenda falhas de até ~4 pontos (faixa branca, reflexo), que cortavam a manopla em duas
    azul = _emendar(azul, w, h)
    achadas = []
    for pts in _pecas(azul, w, h)[:15]:
        n = len(pts)
        if n < 25:
            break
        mx, my = sum(p[0] for p in pts) / n, sum(p[1] for p in pts) / n
        sxx = sum((p[0] - mx) ** 2 for p in pts) / n
        syy = sum((p[1] - my) ** 2 for p in pts) / n
        sxy = sum((p[0] - mx) * (p[1] - my) for p in pts) / n
        raiz = math.sqrt(((sxx - syy) / 2) ** 2 + sxy ** 2)
        g, m = (sxx + syy) / 2 + raiz, max((sxx + syy) / 2 - raiz, 0.05)
        comp = 3.46 * math.sqrt(g)
        if math.sqrt(g / m) < 2.2 or comp > 0.45 * max(w, h):  # curta demais ou grande demais para ser manopla
            continue
        ang = abs(math.degrees(0.5 * math.atan2(2 * sxy, sxx - syy)))  # 0 = deitada, 90 = em pé
        r = comp * 0.9
        x0, x1, y0, y1 = int(max(mx - r, 0)), int(min(mx + r, w - 1)), int(max(my - r, 0)), int(min(my + r, h - 1))
        am = sum(amarelo[y * w + x] for y in range(y0, y1 + 1) for x in range(x0, x1 + 1))
        if am < 0.05 * (x1 - x0 + 1) * (y1 - y0 + 1):
            continue
        achadas.append((comp, ang, round(mx), round(my)))
    if achadas:
        maior = max(a[0] for a in achadas)
        achadas = [a for a in achadas if a[0] >= 0.5 * maior]  # tira a alavanquinha do manômetro
    return {"fechadas": sum(a[1] >= 60 for a in achadas), "abertas": sum(a[1] <= 30 for a in achadas),
            "tortas": sum(30 < a[1] < 60 for a in achadas), "pecas": [tuple(round(x) for x in a) for a in achadas]}
