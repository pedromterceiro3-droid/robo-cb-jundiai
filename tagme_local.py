"""Tagme pelo notebook da loja.

A Tagme bloqueia os servidores da nuvem do GitHub. Então:
  • No NOTEBOOK (automação "Local", runner próprio): o robô entra na Tagme, lê a fila de espera e as
    reservas e publica um "retrato" CRIPTOGRAFADO (local.enc) no ramo "local" do repositório.
  • Na NUVEM (robô principal): em vez de falar com a Tagme, lê esse retrato. Todas as funções da
    Tagme do robô (alertas da fila, /tagme, relatórios) continuam iguais, com atraso de até ~5 minutos.
Se o notebook ficar desligado, o retrato fica velho e o robô avisa uma vez (sem travar o resto).
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import time
from datetime import date, datetime, timedelta, timezone

import httpx

ARQ = "local.enc"
RAMO = "local"
VALIDADE_MIN = 20  # retrato mais velho que isso = notebook parado


def _chave() -> bytes:
    base = (os.getenv("CHAVE_ESTADO") or "").strip()
    if not base:
        raise RuntimeError("falta CHAVE_ESTADO no ROBO_ENV")
    return hashlib.sha256(("tagme-local:" + base).encode()).digest()


def cifrar(dados: dict) -> bytes:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    nonce = secrets.token_bytes(12)
    bruto = json.dumps(dados, ensure_ascii=False, default=str).encode("utf-8")
    return b"LOC1" + nonce + AESGCM(_chave()).encrypt(nonce, bruto, b"local1")


def decifrar(b: bytes) -> dict:
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    if not b.startswith(b"LOC1"):
        raise RuntimeError("arquivo do notebook inválido")
    return json.loads(AESGCM(_chave()).decrypt(b[4:16], b[16:], b"local1").decode("utf-8"))


# ------------------------------------------------------------------ nuvem: lê o retrato
class TagmeCache:
    """Mesmo jeito de usar que a classe Tagme (fila, reservas), mas lendo o retrato do notebook."""

    def __init__(self, repo: str | None = None):
        self.repo = repo or os.getenv("GITHUB_REPOSITORY") or "pedromterceiro3-droid/robo-cb-jundiai"
        self._dados = None
        self._lido = 0.0
        self.falhas, self.pausa_ate, self.ultimo_erro = 0, 0.0, ""

    def baixar(self, max_idade_seg: int = 50) -> dict:
        """O retrato inteiro do notebook (Tagme + ar-condicionado), sem validar a parte da Tagme."""
        if getattr(self, "_bruto", None) is not None and time.time() - self._bruto_em < max_idade_seg:
            return self._bruto
        tok = os.getenv("GITHUB_TOKEN")
        if tok:  # pela API: sem o cache de ~5 min do raw.githubusercontent
            r = httpx.get(f"https://api.github.com/repos/{self.repo}/contents/{ARQ}?ref={RAMO}", timeout=30,
                          follow_redirects=True, headers={"Authorization": f"Bearer {tok}",
                                                          "Accept": "application/vnd.github.raw"})
            if r.status_code not in (200, 404):
                tok = None
        if not tok:
            url = f"https://raw.githubusercontent.com/{self.repo}/{RAMO}/{ARQ}?t={int(time.time())}"
            r = httpx.get(url, timeout=30, follow_redirects=True)
        if r.status_code == 404:
            raise RuntimeError("o notebook ainda não enviou dados da Tagme (automação Local não rodou)")
        r.raise_for_status()
        d = decifrar(r.content)
        self._bruto, self._bruto_em = d, time.time()
        return d

    def _carregar(self) -> dict:
        if self._dados is not None and time.time() - self._lido < 60:
            return self._dados
        d = self.baixar()
        if d.get("erro") and not d.get("fila_ok"):
            raise RuntimeError(f"o notebook não conseguiu ler a Tagme: {d['erro']}")
        gerado = datetime.fromisoformat(d["gerado"])
        idade = (datetime.now(timezone.utc) - gerado).total_seconds() / 60
        if idade > VALIDADE_MIN:
            hora = gerado.astimezone(timezone(timedelta(hours=-3))).strftime("%d/%m %H:%M")
            raise RuntimeError(f"dados da Tagme parados desde {hora}: o notebook da loja parece desligado "
                               f"ou sem a janela do robô aberta")
        self._dados, self._lido = d, time.time()
        return d

    def fila(self) -> list[dict]:
        return self._carregar().get("fila") or []

    def reservas(self, dia: date) -> list[dict]:
        d = self._carregar()
        chave = dia.isoformat()
        if chave not in (d.get("reservas") or {}):
            raise RuntimeError(f"o notebook não buscou as reservas de {dia:%d/%m} (só de ontem até 7 dias à frente)")
        return d["reservas"][chave]

    def login(self):
        self._carregar()

    def estado_falha(self) -> dict:
        return {"falhas": 0, "pausa_ate": 0, "ultimo_erro": ""}


# ------------------------------------------------------------------ notebook: monta o retrato
def montar_retrato(tg, anterior: dict | None, hoje: date) -> dict:
    """Fila + reservas de hoje e amanhã a cada rodada; ontem e os próximos 7 dias a cada 30 minutos."""
    anterior = anterior or {}
    agora = datetime.now(timezone.utc)
    d = {"gerado": agora.isoformat(), "fila": [], "reservas": dict(anterior.get("reservas") or {}),
         "dias_em": dict(anterior.get("dias_em") or {})}
    d["fila"] = tg.fila()
    d["fila_ok"] = True
    dias = [hoje - timedelta(days=1)] + [hoje + timedelta(days=i) for i in range(0, 8)]
    validos = {x.isoformat() for x in dias}
    d["reservas"] = {k: v for k, v in d["reservas"].items() if k in validos}
    d["dias_em"] = {k: v for k, v in d["dias_em"].items() if k in validos}
    for dia in dias:
        k = dia.isoformat()
        ultimo = d["dias_em"].get(k)
        sempre = dia in (hoje, hoje + timedelta(days=1))
        velho = not ultimo or (agora - datetime.fromisoformat(ultimo)).total_seconds() > 30 * 60
        if sempre or velho or k not in d["reservas"]:
            d["reservas"][k] = tg.reservas(dia)
            d["dias_em"][k] = agora.isoformat()
    return d


def b64(b: bytes) -> str:
    return base64.b64encode(b).decode()
