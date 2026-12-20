"""iFood (Portal do Parceiro) pelo notebook da loja.

O portal exige login com verificação anti-robô ("clique e segure") e código por e-mail. Por isso:
  • Uma PESSOA entra uma vez no navegador do robô (ENTRAR_NO_IFOOD.bat → login_ifood.py). O acesso
    fica guardado na pasta robo_local\\ifood_perfil do notebook.
  • A rodada do notebook (rodada_local.py, a cada ~1 min) usa esse mesmo navegador para:
      - executar os pedidos do Telegram (tempo/taxa do CB Jundiaí, voltar ao padrão, atualizar);
      - ler as 3 lojas de Jundiaí a cada ~15 min (tempo, taxa, avisos como "área reduzida").
  • Se o iFood pedir login ou a verificação anti-robô, o robô NÃO tenta passar: avisa o gestor para
    rodar o ENTRAR_NO_IFOOD.bat e espera.
Só o CB Jundiaí (entrega própria) tem tempo/taxa alteráveis. Express e Dani usam Entrega Parceira
(o iFood define tempo e taxa): só consulta.
"""
from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path

PORTAL = "https://portal.ifood.com.br"
URL_ENTREGA = PORTAL + "/merchant-delivery-core-portal-experience"
VALIDADE_PEDIDO_MIN = 10
LEITURA_MIN = 15            # leitura completa das lojas a cada X min (sem pedido novo)
ESPERA_SEM_LOGIN_MIN = 30   # sem login: não fica abrindo o portal a cada minuto

LOJAS = {
    "1641213": {"nome": "Coco Bambu Jundiaí", "curto": "CB Jundiaí", "tipo": "propria"},
    "3620540": {"nome": "Coco Bambu Express Jundiaí", "curto": "CB Express", "tipo": "parceira"},
    "3620539": {"nome": "Dani Cozinha Brasileira Jundiaí", "curto": "Dani", "tipo": "parceira"},
}
ALTERAVEL = "1641213"

# Tabela padrão do CB Jundiaí (lida no portal em 20/12/2026). Raios na ordem da tela.
PADRAO = {
    "tempos": [40, 40, 40, 40, 40, 40, 45, 45, 50, 60, 65, 65, 70],
    "taxas": [0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 20],
}
LIMITES = {"tempo_min": 20, "tempo_max": 150, "taxa_min": 0, "taxa_max": 30}


def _cfg() -> dict:
    try:
        import tomllib
        return tomllib.loads((Path(__file__).resolve().parent / "config.toml").read_text(encoding="utf-8-sig")).get("ifood", {}) or {}
    except Exception:
        return {}


def perfil(guarda: Path) -> Path:
    p = guarda / "ifood_perfil"
    p.mkdir(parents=True, exist_ok=True)
    return p


def _diag_dir() -> Path:
    d = Path(os.getenv("ROBO_DIAG") or (Path(os.path.expanduser("~")) / "Downloads" / "robo_diagnostico"))
    d.mkdir(parents=True, exist_ok=True)
    return d


def _diario(txt: str):
    """Últimas ~300 linhas do que o iFood fez, em Downloads\\robo_diagnostico\\ifood_diario.txt (sem senhas)."""
    try:
        f = _diag_dir() / "ifood_diario.txt"
        linhas = f.read_text(encoding="utf-8").splitlines()[-300:] if f.exists() else []
        linhas.append(f"{datetime.now().strftime('%d/%m %H:%M:%S')}  {txt}")
        f.write_text("\n".join(linhas) + "\n", encoding="utf-8")
    except Exception:
        pass


def _foto(page, nome: str):
    try:
        page.screenshot(path=str(_diag_dir() / f"ifood_{nome}.png"))
    except Exception:
        pass


def abrir(pw, guarda: Path, visivel: bool | None = None):
    """Navegador do robô (Edge do próprio Windows) com o perfil guardado."""
    cfg = _cfg()
    if visivel is None:
        visivel = bool(cfg.get("visivel", False))
    args = [] if visivel else ["--window-position=-2400,-2400", "--window-size=1280,900"]
    return pw.chromium.launch_persistent_context(
        str(perfil(guarda)), channel=cfg.get("canal", "msedge"),
        headless=bool(cfg.get("headless", False)) and not visivel, args=args,
        viewport={"width": 1280, "height": 900}, locale="pt-BR", timezone_id="America/Sao_Paulo")


class PrecisaLogin(RuntimeError):
    pass


class Verificacao(RuntimeError):
    pass


def _texto(page) -> str:
    try:
        return page.evaluate("document.body ? document.body.innerText : ''") or ""
    except Exception:
        return ""


def _checar_bloqueio(page):
    t = _texto(page).lower()
    if "não é um robô" in t or "clique e segure" in t or "press & hold" in t:
        raise Verificacao("o iFood pediu a verificação anti-robô (clique e segure)")
    if "partners-auth.ifood.com.br" in page.url or "/login" in page.url:
        raise PrecisaLogin("o iFood pediu login de novo")


def _esperar_texto(page, padrao: str, seg: float = 30) -> bool:
    fim = time.time() + seg
    rx = re.compile(padrao, re.I)
    while time.time() < fim:
        _checar_bloqueio(page)
        if rx.search(_texto(page)):
            return True
        page.wait_for_timeout(700)
    return False


JS_LOJA_ATUAL = r"""
() => {
  const nomes = [...document.querySelectorAll('button')]
    .filter(b => !b.closest('[role="dialog"]'))
    .map(b => (b.innerText || b.getAttribute('aria-label') || '').trim())
    .filter(t => /^(Coco Bambu|Dani Cozinha)/i.test(t) && t.length < 60);
  return nomes[0] || '';
}
"""


def loja_atual(page) -> str:
    """Nome da loja no botão do cabeçalho (não a 1ª linha da página: lá fica a barra lateral)."""
    try:
        return page.evaluate(JS_LOJA_ATUAL) or ""
    except Exception:
        return ""


def _bate_nome(atual: str, loja_id: str) -> bool:
    n = LOJAS[loja_id]["nome"].lower().replace(" ", "")
    a = atual.lower().replace("-", "").replace("–", "").replace(" ", "").replace("í", "i")
    return n.replace("í", "i") == a


def _abrir_menu_loja(page):
    """O nome da loja no cabeçalho é um botão: abre o balão (situação + "Trocar loja")."""
    atual = loja_atual(page)
    if not atual:
        raise RuntimeError("não achei o nome da loja no topo do portal")
    bt = page.locator("button").filter(has_text=atual)
    bt.first.click()
    page.wait_for_timeout(1200)


def trocar_loja(page, loja_id: str):
    """Balão do cabeçalho → Trocar loja → opção com "ID xxxx" (passa as páginas da lista)."""
    if _bate_nome(loja_atual(page), loja_id):
        return
    _abrir_menu_loja(page)
    page.get_by_role("button", name=re.compile(r"Trocar loja", re.I)).first.click()
    page.wait_for_timeout(1500)
    for _ in range(6):
        op = page.get_by_role("option").filter(has_text=f"ID {loja_id}")
        if op.count():
            op.first.click()
            break
        prox = page.locator('[role="dialog"] button[aria-label="page-next"]')
        if not prox.count() or prox.first.is_disabled():
            raise RuntimeError(f"não achei a loja ID {loja_id} na lista do iFood")
        prox.first.click()
        page.wait_for_timeout(1000)
    page.wait_for_timeout(3000)
    _checar_bloqueio(page)
    if not _bate_nome(loja_atual(page), loja_id):
        raise RuntimeError(f"tentei abrir {LOJAS[loja_id]['nome']} mas o portal mostra '{loja_atual(page)[:40]}'")


def status_loja(page) -> dict:
    """Abre o balão do cabeçalho e lê "Loja aberta/fechada" e avisos (ex.: área reduzida)."""
    out = {"situacao": "", "aviso": ""}
    try:
        _abrir_menu_loja(page)
        t = _texto(page)
        m = re.search(r"(Loja (?:aberta|fechada)[^\n]*)\n([^\n]*)", t)
        if m:
            out["situacao"] = (m.group(1) + " · " + m.group(2)).strip(" ·")
        m = re.search(r"(Área reduzida[^\n]*)\n([^\n]+)", t)
        if m:
            out["aviso"] = (m.group(1) + ": " + m.group(2)).strip()
        page.keyboard.press("Escape")
        page.wait_for_timeout(400)
    except Exception as e:
        out["erro"] = str(e)[:120]
    return out


JS_TABELA = r"""
() => {
  const ins = [...document.querySelectorAll('input[name^="parameters"]')];
  if (ins.length) {
    const linhas = {};
    for (const i of ins) {
      const m = i.name.match(/\[(\d+)\]\.(time|fee)/); if (!m) continue;
      const k = +m[1]; linhas[k] = linhas[k] || {};
      linhas[k][m[2]] = i.value;
      if (!linhas[k].raio) {
        let el = i; while (el && !/km/.test(el.innerText || '')) el = el.parentElement;
        const r = el ? (el.innerText.match(/[\d.]+ km/g) || []) : [];
        linhas[k].raio = r.slice(0, 2).join('–');
      }
    }
    return {editavel: true, linhas: Object.keys(linhas).sort((a,b)=>a-b).map(k => linhas[k])};
  }
  const t = document.body.innerText;
  const re = /([\d.]+ km(?:\s*\n\s*[\d.]+ km)?)\s*\n\s*(\d+) min\s*\n\s*R\$ ?([\d.,]+)/g;
  const out = []; let m;
  while ((m = re.exec(t))) out.push({raio: m[1].replace(/\s*\n\s*/, '–'), time: m[2], fee: m[3]});
  return {editavel: false, parceira: /Entrega Parceira/i.test(t), linhas: out};
}
"""


def _num(v) -> float:
    try:
        return float(str(v).replace(".", "").replace(",", ".")) if "," in str(v) else float(v)
    except Exception:
        return 0.0


def ler_entrega(page) -> dict:
    page.goto(URL_ENTREGA, wait_until="domcontentloaded", timeout=60000)
    if not _esperar_texto(page, r"Tempo e taxa", 45):
        _foto(page, "entrega_nao_carregou")
        raise RuntimeError("a tela de entrega do iFood não carregou")
    page.wait_for_timeout(1500)
    d = page.evaluate(JS_TABELA)
    linhas = [{"raio": x.get("raio", ""), "tempo": int(_num(x.get("time"))), "taxa": round(_num(x.get("fee")), 2)}
              for x in d.get("linhas", [])]
    out = {"editavel": bool(d.get("editavel")), "parceira": bool(d.get("parceira")), "linhas": linhas}
    foto = foto_tempo_taxa(page)
    if foto:
        out["foto"] = foto
    return out


JS_RECORTE = r"""
() => {
  const h = [...document.querySelectorAll('h1,h2,h3,h4,div,span,p')]
    .find(e => (e.innerText || '').trim() === 'Tempo e taxa' && e.children.length === 0)
    || [...document.querySelectorAll('*')].find(e => (e.innerText || '').trim() === 'Tempo e taxa');
  if (!h) return null;
  const r0 = h.getBoundingClientRect();
  let fim = r0.bottom;
  const ins = document.querySelectorAll('input[name^="parameters"]');
  if (ins.length) fim = Math.max(...[...ins].map(i => i.getBoundingClientRect().bottom));
  else {
    const taxas = [...document.querySelectorAll('*')].filter(e => e.children.length === 0 && /^R\$ ?[\d.,]+$/.test((e.innerText || '').trim()));
    if (taxas.length) fim = Math.max(...taxas.map(e => e.getBoundingClientRect().bottom));
  }
  return {x: Math.max(0, r0.left - 16), y: Math.max(0, r0.top - 16), w: 720, h: Math.min(2400, fim - r0.top + 32)};
}
"""


def foto_tempo_taxa(page) -> str | None:
    """Recorte da seção "Tempo e taxa" (JPEG em base64) para o Telegram. Aumenta a janela para caber a tabela."""
    import base64
    try:
        page.set_viewport_size({"width": 1280, "height": 2600})
        page.wait_for_timeout(1200)
        r = page.evaluate(JS_RECORTE)
        if not r or r["h"] < 60:
            return None
        jpg = page.screenshot(type="jpeg", quality=60, clip={"x": r["x"], "y": r["y"], "width": r["w"], "height": r["h"]})
        return base64.b64encode(jpg).decode()
    except Exception as e:
        _diario(f"foto da tabela falhou: {str(e)[:120]}")
        return None
    finally:
        try:
            page.set_viewport_size({"width": 1280, "height": 900})
        except Exception:
            pass


def ler_loja(page, loja_id: str) -> dict:
    trocar_loja(page, loja_id)
    ent = ler_entrega(page)
    st = status_loja(page)
    return {"id": loja_id, **LOJAS[loja_id], **ent, **st,
            "lido": datetime.now(timezone.utc).isoformat()}


def _clicar_ajuste(page, rotulo: str, vezes: int):
    """rotulo: 'add 5 min' / 'subtract 5 min' / 'add R$ 1' / 'subtract R$ 1'."""
    bt = page.locator(f'button[aria-label="{rotulo}"]')
    if not bt.count():
        raise RuntimeError(f"não achei o botão '{rotulo}' no Ajuste Rápido")
    for _ in range(vezes):
        bt.first.click()
        page.wait_for_timeout(350)


def _valores_form(page) -> tuple[list[int], list[float]]:
    d = page.evaluate(JS_TABELA)
    return ([int(_num(x.get("time"))) for x in d["linhas"]], [round(_num(x.get("fee")), 2) for x in d["linhas"]])


def _visivel(loc):
    for k in range(loc.count()):
        if loc.nth(k).is_visible():
            return loc.nth(k)
    return None


def _salvar(page):
    bt = _visivel(page.get_by_role("button", name=re.compile(r"^Salvar$", re.I)))
    if not bt:
        raise RuntimeError("não achei o botão Salvar")
    bt.click()
    page.wait_for_timeout(1500)
    dlg = page.locator('[role="dialog"]').get_by_role("button", name=re.compile(r"^(Salvar|Confirmar|Sim)", re.I))
    if dlg.count() and dlg.first.is_visible():
        dlg.first.click()
        page.wait_for_timeout(1500)
    page.wait_for_timeout(2500)


def _cancelar(page):
    try:
        bt = _visivel(page.get_by_role("button", name=re.compile(r"^Cancelar$", re.I)))
        if bt:
            bt.click()
    except Exception:
        pass


def executar(page, p: dict) -> dict:
    """Um pedido do Telegram. Devolve {"ok", "msg", "loja"(leitura depois)}."""
    acao = p.get("acao")
    loja_id = str(p.get("loja") or ALTERAVEL)
    if acao == "ler":
        lojas = {}
        for lid in LOJAS:
            lojas[lid] = ler_loja(page, lid)
        return {"ok": True, "msg": "lido agora", "lojas": lojas}
    if loja_id != ALTERAVEL:
        return {"ok": False, "msg": "esta loja usa Entrega Parceira: tempo e taxa são do iFood (só consulta)"}
    trocar_loja(page, loja_id)
    antes = ler_entrega(page)
    if not antes["editavel"]:
        return {"ok": False, "msg": "o portal não deixou editar a tabela desta loja agora"}
    t0 = [x["tempo"] for x in antes["linhas"]]
    f0 = [x["taxa"] for x in antes["linhas"]]
    passos = int(p.get("passos") or 0)
    if acao == "tempo":
        esperado_t = [t + 5 * passos for t in t0]
        esperado_f = f0
        if min(esperado_t) < LIMITES["tempo_min"] or max(esperado_t) > LIMITES["tempo_max"]:
            return {"ok": False, "msg": f"fora do limite do robô ({LIMITES['tempo_min']}–{LIMITES['tempo_max']} min): "
                                        f"ficaria {min(esperado_t)}–{max(esperado_t)} min"}
        _clicar_ajuste(page, "add 5 min" if passos > 0 else "subtract 5 min", abs(passos))
    elif acao == "taxa":
        esperado_t = t0
        esperado_f = [max(0.0, round(f + passos, 2)) for f in f0]
        if max(esperado_f) > LIMITES["taxa_max"]:
            return {"ok": False, "msg": f"fora do limite do robô (taxa até R$ {LIMITES['taxa_max']})"}
        _clicar_ajuste(page, "add R$ 1" if passos > 0 else "subtract R$ 1", abs(passos))
    elif acao == "padrao":
        pad = (_cfg().get("padrao") or PADRAO)
        esperado_t, esperado_f = list(pad["tempos"]), [float(x) for x in pad["taxas"]]
        if len(esperado_t) != len(t0):
            return {"ok": False, "msg": f"a tabela do portal tem {len(t0)} raios e o padrão guardado tem "
                                        f"{len(esperado_t)}: confira no portal (o robô não mexeu)"}
        for i, (t, f) in enumerate(zip(esperado_t, esperado_f)):
            page.locator(f'input[name="parameters.[{i}].time"]').fill(str(int(t)))
            page.locator(f'input[name="parameters.[{i}].fee"]').fill(f"{f:.2f}".replace(".", ","))
            page.wait_for_timeout(150)
    else:
        return {"ok": False, "msg": f"ação desconhecida: {acao}"}
    t1, f1 = _valores_form(page)
    if t1 == t0 and f1 == f0:
        _cancelar(page)
        return {"ok": True, "msg": "já estava assim (nada a salvar)", "lojas": {loja_id: ler_loja(page, loja_id)}}
    if acao != "padrao" and (t1 != esperado_t or [round(x, 2) for x in f1] != esperado_f):
        _foto(page, "ajuste_diferente")
        _cancelar(page)
        return {"ok": False, "msg": "o Ajuste Rápido não deu o resultado esperado; cancelei sem salvar"}
    _salvar(page)
    depois = ler_loja(page, loja_id)
    t2 = [x["tempo"] for x in depois["linhas"]]
    f2 = [x["taxa"] for x in depois["linhas"]]
    if t2 == esperado_t and f2 == esperado_f:
        return {"ok": True, "msg": "salvo e conferido no portal", "lojas": {loja_id: depois}}
    if t2 == t0 and f2 == f0:
        _foto(page, "nao_salvou")
        return {"ok": False, "msg": "apertei Salvar mas o portal continua com os valores antigos", "lojas": {loja_id: depois}}
    return {"ok": False, "msg": "salvou, mas o portal ficou diferente do esperado: confira", "lojas": {loja_id: depois}}


def _ler_json(f: Path, padrao):
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except Exception:
        return padrao


def rodada_notebook(guarda: Path, pedidos: list[dict] | None = None) -> dict:
    """Executa pedidos novos do iFood e (de tempos em tempos) lê as lojas. Devolve a parte "ifood" do retrato."""
    agora = datetime.now(timezone.utc)
    arq = guarda / "ifood_estado.json"
    est = _ler_json(arq, {})
    feitos = est.get("feitos", {})
    out = {"gerado": agora.isoformat(), "lojas": est.get("lojas", {}), "login": est.get("login", "?"),
           "erro": est.get("erro"), "feitos": feitos, "ultima_leitura": est.get("ultima_leitura")}
    if (guarda / "ifood_login_em_uso").exists() and time.time() - (guarda / "ifood_login_em_uso").stat().st_mtime < 20 * 60:
        out["erro"] = "alguém está entrando no iFood pelo ENTRAR_NO_IFOOD (aguardando terminar)"
        return out
    if pedidos is None:
        try:
            import ac_local
            pedidos = ac_local.ler_pedidos_notebook()
        except Exception as e:
            pedidos = []
            _diario(f"não li os pedidos: {str(e)[:150]}")
    novos = []
    for p in pedidos:
        if p.get("tipo") != "ifood" or p["id"] in feitos:
            continue
        idade = (agora - datetime.fromisoformat(p["ts"])).total_seconds() / 60
        if idade > VALIDADE_PEDIDO_MIN:
            feitos[p["id"]] = {"ok": False, "msg": "pedido expirou (o notebook demorou a ver)", "em": out["gerado"]}
            continue
        novos.append(p)
    ult = est.get("ultima_leitura")
    idade_leitura = (agora - datetime.fromisoformat(ult)).total_seconds() / 60 if ult else 1e9
    sem_login_ha = time.time() - est.get("bloqueio_em", 0)
    bloqueado = est.get("login") in ("precisa", "verificacao") and sem_login_ha < ESPERA_SEM_LOGIN_MIN * 60
    if bloqueado and not novos:
        return out
    if not novos and idade_leitura < LEITURA_MIN:
        return out
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        out["erro"] = "falta instalar o playwright no notebook (requirements.txt)"
        return out
    try:
        with sync_playwright() as pw:
            ctx = abrir(pw, guarda)
            try:
                page = ctx.pages[0] if ctx.pages else ctx.new_page()
                page.goto(PORTAL + "/home", wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(4000)
                _checar_bloqueio(page)
                if re.search(r"Escolha a loja", _texto(page)):
                    page.get_by_role("option").filter(has_text=f"ID {ALTERAVEL}").first.click()
                    page.wait_for_timeout(3000)
                _checar_bloqueio(page)
                out["login"] = "ok"
                est["login"] = "ok"
                for p in novos:
                    try:
                        r = executar(page, p)
                    except (PrecisaLogin, Verificacao):
                        raise
                    except Exception as e:
                        _foto(page, "pedido_erro")
                        r = {"ok": False, "msg": f"erro no portal: {str(e)[:150]}"}
                    for lid, l in (r.pop("lojas", None) or {}).items():
                        out["lojas"][lid] = l
                    r["em"] = out["gerado"]
                    feitos[p["id"]] = r
                    _diario(f"pedido {p['id']} {p.get('acao')} {p.get('passos', '')}: {r['msg']}")
                if idade_leitura >= LEITURA_MIN and not any(p.get("acao") == "ler" for p in novos):
                    for lid in LOJAS:
                        try:
                            out["lojas"][lid] = ler_loja(page, lid)
                        except (PrecisaLogin, Verificacao):
                            raise
                        except Exception as e:
                            _diario(f"leitura {lid} falhou: {str(e)[:150]}")
                            _foto(page, f"leitura_{lid}")
                est["ultima_leitura"] = out["gerado"]
                out["ultima_leitura"] = out["gerado"]
                out["erro"] = None
            finally:
                ctx.close()
    except PrecisaLogin as e:
        out["login"] = est["login"] = "precisa"
        out["erro"] = str(e)
        est["bloqueio_em"] = time.time()
    except Verificacao as e:
        out["login"] = est["login"] = "verificacao"
        out["erro"] = str(e)
        est["bloqueio_em"] = time.time()
    except Exception as e:
        out["erro"] = f"não consegui abrir o portal: {str(e)[:200]}"
        _diario(f"ERRO {out['erro']}")
    for p in novos:  # pedidos que não rodaram por falta de login
        if p["id"] not in feitos and out["login"] in ("precisa", "verificacao"):
            feitos[p["id"]] = {"ok": False, "msg": out["erro"] + " — rode o ENTRAR_NO_IFOOD no notebook",
                               "em": out["gerado"]}
    corte = time.time() - 2 * 86400
    feitos = {k: v for k, v in feitos.items() if datetime.fromisoformat(v["em"]).timestamp() > corte}
    est.update({"feitos": feitos, "lojas": out["lojas"], "erro": out["erro"]})
    arq.write_text(json.dumps(est, ensure_ascii=False), encoding="utf-8")
    out["feitos"] = feitos
    print(f"iFood: login {out['login']} | lojas {len(out['lojas'])}" + (f" | {out['erro']}" if out["erro"] else ""))
    return out
