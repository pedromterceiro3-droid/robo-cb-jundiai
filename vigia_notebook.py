"""Vigia do robô no NOTEBOOK (o Agendador de Tarefas do Windows roda a cada 5 min; instalar com INSTALAR_VIGIA.bat).

Religa o robô (runner do GitHub) quando ele fecha, trava ou perde a conexão, e nunca deixa duas cópias abertas.
Não mexe em nada se a internet estiver fora. Só usa o Python e o psutil.
Diário: Downloads\\robo_diagnostico\\vigia_diario.txt
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

CASA = Path(os.path.expanduser("~"))
RUNNER = CASA / "actions-runner"
GUARDA = CASA / "robo_local"
ESTADO = GUARDA / "vigia_estado.json"
REPO = "pedromterceiro3-droid/robo-cb-jundiai"
SEM_SINAL_MIN = 15      # rodada aberta aqui e nada entregue há X min = travou
NUVEM_PARADA_MIN = 20   # ninguém entrega há X min e este robô está só esperando = conexão morta
FOLGA_MIN = 20          # intervalo mínimo entre dois religamentos


def diario(txt):
    try:
        d = CASA / "Downloads" / "robo_diagnostico"
        d.mkdir(parents=True, exist_ok=True)
        f = d / "vigia_diario.txt"
        ls = f.read_text(encoding="utf-8").splitlines()[-300:] if f.exists() else []
        f.write_text("\n".join(ls + [f"{datetime.now():%d/%m %H:%M:%S}  {txt}"]) + "\n", encoding="utf-8")
    except Exception:
        pass


def processos():
    """(ouvintes, trabalhadores, janelas) do robô deste notebook."""
    import psutil
    ouv, trab, jan = [], [], []
    for p in psutil.process_iter(["pid", "name", "cmdline", "create_time"]):
        try:
            nome = (p.info["name"] or "").lower()
            linha = " ".join(p.info["cmdline"] or []).lower()
        except Exception:
            continue
        if nome == "runner.listener.exe":
            ouv.append(p)
        elif nome == "runner.worker.exe":
            trab.append(p)
        elif nome == "cmd.exe" and ("robo_loja" in linha or ("actions-runner" in linha and "run" in linha)
                                    or re.search(r"\brun(-helper)?\.cmd\b", linha)):
            jan.append(p)
    return ouv, trab, jan


def ultimo_evento() -> tuple[str, float]:
    """("rodando"|"esperando"|"?", idade em min do evento) pelo registro mais novo do robô."""
    try:
        f = max((RUNNER / "_diag").glob("Runner_*.log"), key=lambda x: x.stat().st_mtime)
        with open(f, "rb") as h:
            h.seek(max(0, f.stat().st_size - 3_000_000))
            txt = h.read().decode("utf-8", "replace")
    except Exception:
        return "?", 0
    ev = re.findall(r"WRITE LINE: (\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)Z: (Running job|Listening for Jobs|Job .+? completed)", txt)
    if not ev:
        return "?", 0
    t = datetime.strptime(ev[-1][0], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    return ("rodando" if ev[-1][1].startswith("Running") else "esperando",
            (datetime.now(timezone.utc) - t).total_seconds() / 60)


def parado_em_erro() -> float:
    """23/12: minutos desde que o registro parou logo depois de "Back off … before next retry" (0 = não é o caso).
    O robô vivo tentaria de novo em segundos e escreveria; se o registro parou ali, ele congelou."""
    try:
        f = max((RUNNER / "_diag").glob("Runner_*.log"), key=lambda x: x.stat().st_mtime)
        with open(f, "rb") as h:
            h.seek(max(0, f.stat().st_size - 4000))
            fim = h.read().decode("utf-8", "replace").strip().splitlines()[-3:]
        if any("before next retry" in x or "Retrying until reconnected" in x for x in fim):
            return (time.time() - f.stat().st_mtime) / 60
    except Exception:
        pass
    return 0


def idade_local() -> float:
    try:
        return (time.time() - (GUARDA / "local.enc").stat().st_mtime) / 60
    except OSError:
        return 1e9


def idade_nuvem() -> float | None:
    """Minutos desde a última entrega de QUALQUER notebook. None = sem internet/GitHub (não religa nada)."""
    try:
        q = urllib.request.Request(f"https://api.github.com/repos/{REPO}/commits/local",
                                   headers={"User-Agent": "robo-vigia", "Accept": "application/vnd.github+json"})
        d = json.loads(urllib.request.urlopen(q, timeout=20).read())
        t = datetime.fromisoformat(d["commit"]["committer"]["date"].replace("Z", "+00:00"))
        return (datetime.now(timezone.utc) - t).total_seconds() / 60
    except Exception:
        return None


def decidir(n_ouv, n_trab, evento, idade_ev, local, nuvem, em_erro=0) -> str:
    """Motivo para religar ("" = está tudo bem)."""
    if n_ouv == 0:
        return "o robô estava fechado"
    if n_ouv > 1:
        return f"havia {n_ouv} cópias do robô abertas"
    if em_erro >= 10 and n_trab == 0:
        return f"congelou depois de uma queda da internet (sem registro há {int(em_erro)} min)"
    if evento == "rodando" and idade_ev >= SEM_SINAL_MIN and local >= SEM_SINAL_MIN:
        return f"rodada travada (nada entregue há {int(min(local, 9999))} min)"
    if evento == "rodando" and n_trab == 0 and idade_ev >= 5:
        return "recebeu a rodada mas não começou"
    if evento != "rodando" and nuvem is not None and nuvem >= NUVEM_PARADA_MIN:
        return f"esperando rodada, mas ninguém entrega há {int(nuvem)} min (conexão presa)"
    return ""


def religar(ouv, trab, jan):
    import psutil
    # primeiro as janelas (senão o laço reabre sozinho e ficam duas cópias)
    alvos = []
    for p in jan + ouv + trab:
        try:
            alvos += [p] + p.children(recursive=True)
        except Exception:
            pass
    eu = os.getpid()
    for p in {x.pid: x for x in alvos if x.pid != eu}.values():
        try:
            p.kill()
        except Exception:
            pass
    psutil.wait_procs(alvos, timeout=10)
    time.sleep(60 if ouv else 3)  # o GitHub demora ~1 min para soltar a sessão antiga
    if processos()[0]:  # alguém abriu nesse meio-tempo
        return
    bat = GUARDA / "ROBO_LOJA.bat"
    subprocess.Popen(["cmd", "/c", "start", "Robo da loja", "/min", str(bat), "min"], cwd=str(GUARDA),
                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def main():
    GUARDA.mkdir(exist_ok=True)
    try:
        st = json.loads(ESTADO.read_text(encoding="utf-8"))
    except Exception:
        st = {}
    ouv, trab, jan = processos()
    ev, idade_ev = ultimo_evento()
    nuvem = idade_nuvem()
    motivo = decidir(len(ouv), len(trab), ev, idade_ev, idade_local(), nuvem, parado_em_erro())
    if "--teste" in sys.argv:
        print(f"Robo aberto: {len(ouv)} | trabalhando: {len(trab)} | ultimo evento: {ev} ha {idade_ev:.0f} min | "
              f"ultima entrega na nuvem: {'sem resposta' if nuvem is None else f'{nuvem:.0f} min'}")
        print("Situacao: " + (motivo or "tudo certo"))
        return
    if not motivo:
        return
    if nuvem is None and ouv:
        diario(f"{motivo}, mas o GitHub não responde (internet?): não mexi")
        return
    if ouv and time.time() - st.get("religado", 0) < FOLGA_MIN * 60:
        return
    diario(f"religando: {motivo}")
    st["religado"] = time.time()
    ESTADO.write_text(json.dumps(st), encoding="utf-8")
    religar(ouv, trab, jan)
    diario("robô reaberto")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        diario(f"erro no vigia: {e}")
        if "--teste" in sys.argv:
            raise
