"""Cliente da Tagme: login, fila de espera e reservas (mesma API do painel apps.tagme.com.br)."""
from __future__ import annotations

import html as _html
import json
import logging
import re
import secrets
import time
from urllib.parse import parse_qs, urljoin, urlparse
from datetime import date

import httpx

log = logging.getLogger("robo")
API = "https://api.apps.tagme.com.br"
SSO_AUTH = "https://sso.tagme.com.br/realms/ditti-painel-realm/protocol/openid-connect/auth"
REDIRECT = "https://apps.tagme.com.br/auth"
NAVEGADOR = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"),
    "Accept-Language": "pt-BR,pt;q=0.9,en;q=0.8",
}


def _cliente(cabecalhos: dict, seguir: bool = True):
    """Cliente HTTP. Usa curl_cffi imitando o Chrome de verdade (o firewall da Tagme recusa
    o "jeito" de conectar das bibliotecas comuns de Python com 403); se não tiver, usa httpx."""
    try:
        from curl_cffi import requests as cr
        cab = {k: v for k, v in cabecalhos.items() if k.lower() != "user-agent"}  # o Chrome imitado manda o dele
        return cr.Session(impersonate="chrome", headers=cab, allow_redirects=seguir, timeout=40)
    except ImportError:
        return httpx.Client(timeout=httpx.Timeout(40, connect=20), headers=cabecalhos, follow_redirects=seguir)


def _procurar(obj, *chaves):
    """Procura a primeira chave (em qualquer nível) com valor texto."""
    if isinstance(obj, dict):
        for k in chaves:
            if isinstance(obj.get(k), str) and obj[k].strip():
                return obj[k]
        for v in obj.values():
            r = _procurar(v, *chaves)
            if r:
                return r
    elif isinstance(obj, list):
        for v in obj:
            r = _procurar(v, *chaves)
            if r:
                return r
    return None


def _itens(resp):
    """Aceita lista direta ou {data|items|entries|results: [...]}."""
    if isinstance(resp, list):
        return resp
    if isinstance(resp, dict):
        for k in ("data", "items", "entries", "results", "reservations", "docs", "rows"):
            v = resp.get(k)
            if isinstance(v, list):
                return v
            if isinstance(v, dict):
                r = _itens(v)
                if r:
                    return r
    return []


def _total(resp):
    if isinstance(resp, dict):
        for k in ("total", "totalItems", "count", "totalCount"):
            if isinstance(resp.get(k), int):
                return resp[k]
        for k in ("meta", "pagination", "data"):
            if isinstance(resp.get(k), dict):
                t = _total(resp[k])
                if t is not None:
                    return t
    return None


class TagmePausa(RuntimeError):
    """Login da Tagme em pausa depois de uma recusa (não insistir a cada 5 minutos)."""


class TagmeCodigoEmail(RuntimeError):
    """O Portal de acesso pediu o código de uso único enviado por e-mail (17/12)."""


def codigo_do_gmail(desde: float, espera: int = 180, remetente: str = "usetagme.com") -> str:
    """17/12: lê o código de 6 dígitos que a Tagme mandou por e-mail, na caixa do Gmail do robô
    (o Gmail do Pedro encaminha só os e-mails de noreply@usetagme.com para lá). Usa a senha de app
    dos segredos ROBO_GMAIL / ROBO_GMAIL_SENHA_APP. Só lê e-mails da Tagme chegados depois de `desde`."""
    import email as _email
    import imaplib
    import os
    from email.utils import parsedate_to_datetime
    conta = (os.getenv("ROBO_GMAIL") or "").strip()
    senha = (os.getenv("ROBO_GMAIL_SENHA_APP") or "").replace(" ", "").strip()
    if not (conta and senha):
        return ""
    fim = time.time() + espera
    while time.time() < fim:
        time.sleep(10)
        try:
            M = imaplib.IMAP4_SSL("imap.gmail.com", 993, timeout=30)
            try:
                M.login(conta, senha)
                M.select("INBOX", readonly=True)
                dia = time.strftime("%d-%b-%Y", time.gmtime(desde - 86400))
                _, ids = M.search(None, f'(FROM "{remetente}" SINCE {dia})')
                melhor = None
                for i in reversed((ids[0] or b"").split()[-10:]):
                    _, dados = M.fetch(i, "(INTERNALDATE RFC822)")
                    bruto = next((d for d in dados if isinstance(d, tuple)), None)
                    if not bruto:
                        continue
                    quando = imaplib.Internaldate2tuple(bruto[0])
                    ts = time.mktime(quando) if quando else 0
                    msg = _email.message_from_bytes(bruto[1])
                    try:
                        ts = max(ts, parsedate_to_datetime(msg.get("Date")).timestamp())
                    except Exception:
                        pass
                    if ts < desde - 30:
                        continue
                    partes = []
                    for parte in msg.walk():
                        if parte.get_content_type() in ("text/plain", "text/html"):
                            try:
                                partes.append(parte.get_payload(decode=True).decode(
                                    parte.get_content_charset() or "utf-8", "replace"))
                            except Exception:
                                pass
                    txt = " ".join(partes)
                    txt = re.sub(r"(?is)<(style|script|head)[^>]*>.*?</\1>", " ", txt)
                    txt = _html.unescape(re.sub(r"<[^>]+>", " ", txt))
                    txt = re.sub(r"\s+", " ", txt)
                    m = re.search(r"c[óo]digo[^0-9]{0,80}?\b(\d{6})\b", txt, re.I) or \
                        re.search(r"(?<![#\d])\b(\d{6})\b(?!\d)", txt)
                    if m and (melhor is None or ts > melhor[0]):
                        melhor = (ts, m.group(1))
                if melhor:
                    log.info("Tagme: código do e-mail encontrado no Gmail do robô")
                    return melhor[1]
            finally:
                try:
                    M.logout()
                except Exception:
                    pass
        except imaplib.IMAP4.error as e:
            normal = "application-specific password" in str(e).lower()
            raise TagmeCodigoEmail("o Gmail do robô recusou a senha: " + (
                "no segredo ROBO_GMAIL_SENHA_APP está a senha normal, e o Google exige a SENHA DE APP (16 letras)" if normal else
                f"confira os segredos ROBO_GMAIL e ROBO_GMAIL_SENHA_APP ({str(e)[:80]})")) from None
        except Exception as e:
            log.info("Tagme: Gmail do robô indisponível agora (%s)", str(e)[:100])
    return ""


# Mudou o jeito de entrar? Troque este número: a pausa das falhas antigas é esquecida e o robô tenta na hora.
VERSAO_LOGIN = "27/12-d"
_ACOES = {"UPDATE_PASSWORD": "trocar a senha", "UPDATE_PROFILE": "completar o cadastro", "VERIFY_EMAIL": "confirmar o e-mail",
          "CONFIGURE_TOTP": "cadastrar o aplicativo autenticador", "TERMS_AND_CONDITIONS": "aceitar os termos de uso",
          "UPDATE_EMAIL": "atualizar o e-mail"}


def _versao() -> str:
    """Trocou a senha da Tagme ou a senha de app do Gmail nos segredos? Também esquece a pausa e tenta na hora.
    Só um resumo curto e irreversível fica no arquivo, nunca a senha."""
    import hashlib
    import os
    base = "|".join((os.getenv(k) or "").replace(" ", "") for k in ("TAGME_SENHA", "ROBO_GMAIL", "ROBO_GMAIL_SENHA_APP"))
    return VERSAO_LOGIN + ":" + hashlib.sha256(("robo-tagme|" + base).encode()).hexdigest()[:6]


def _cookie_util(nome: str) -> bool:
    return not nome.upper().startswith(("AUTH_SESSION_ID", "KC_RESTART", "KC_AUTH_SESSION_HASH", "KC_STATE_CHECKER"))


def _sem_internet(e) -> bool:
    t = f"{type(e).__name__} {e}".lower()
    return any(x in t for x in ("could not resolve host", "could not contact dns", "getaddrinfo", "connecterror", "connection was reset",
                                "failed to connect", "connection timed out", "connecttimeout", "network is unreachable"))


class TagmeCirculo(RuntimeError):
    """O Portal ficou redirecionando para ele mesmo (sessão velha)."""


class Tagme:
    def __init__(self, email: str, senha: str, venue_id: str, arquivo_sessao=None,
                 venue_slug: str = "coco-bambu-jundiai", pedir_codigo=None):
        self.email, self.senha, self.venue_id, self.venue_slug = email, senha, venue_id, venue_slug
        # pedir_codigo(texto) -> str: só no LOGIN_TAGME (pessoa digitando o código do autenticador)
        self.pedir_codigo = pedir_codigo
        self.arquivo_sessao = arquivo_sessao
        self.token: str | None = None
        self.refresh: str | None = None
        self.http = _cliente({**NAVEGADOR, "Accept": "application/json",
                              "Origin": "https://apps.tagme.com.br",
                              "Referer": "https://apps.tagme.com.br/",
                              "X-Venue-Id": venue_id, "X-Venue-Slug": venue_slug})
        self._campos_logados = set()
        self.falhas, self.pausa_ate, self.ultimo_erro = 0, 0.0, ""
        self.sso_cookies: dict = {}
        try:
            d = json.loads(open(arquivo_sessao, encoding="utf-8").read())
            if (d.get("email") or "").strip().lower() == email.strip().lower():
                self.token, self.refresh = d.get("token"), d.get("refresh")
                self.falhas = int(d.get("falhas", 0))
                self.pausa_ate = float(d.get("pausa_ate", 0))
                self.ultimo_erro = d.get("ultimo_erro", "")
                if d.get("versao_login") != _versao():
                    self.falhas, self.pausa_ate, self.ultimo_erro = 0, 0.0, ""
                for k, v in (d.get("cookies") or {}).items():  # "lembrar este dispositivo" da Tagme
                    self.http.cookies.set(k, v, domain="api.apps.tagme.com.br")
                # 17/12: sessão do Portal de acesso. 27/12: só o que identifica a pessoa; os cookies de um login pela
                # metade (AUTH_SESSION_ID, KC_RESTART...) faziam o Portal mandar o robô em círculos
                self.sso_cookies = {k: v for k, v in (d.get("sso_cookies") or {}).items() if _cookie_util(k)}
                if d.get("versao_login") != _versao():
                    self.sso_cookies = {}
        except Exception:
            pass

    # ---------- acesso ----------
    def _salvar(self):
        if self.arquivo_sessao:
            try:
                with open(self.arquivo_sessao, "w", encoding="utf-8") as f:
                    json.dump({"email": self.email, "token": self.token, "refresh": self.refresh,
                               "falhas": self.falhas, "pausa_ate": self.pausa_ate,
                               "ultimo_erro": self.ultimo_erro, "versao_login": _versao(),
                               "cookies": {c.name: c.value for c in self.http.cookies.jar},
                               "sso_cookies": self.sso_cookies}, f)
            except Exception:
                pass

    def _guardar(self, corpo):
        tok = _procurar(corpo, "token", "accessToken", "access_token")
        if not tok:
            raise RuntimeError("a Tagme não devolveu o acesso (token).")
        self.token = tok
        self.refresh = _procurar(corpo, "refreshToken", "refresh_token") or self.refresh
        self._salvar()

    def login(self):
        agora = time.time()
        if agora < self.pausa_ate:
            raise TagmePausa(f"login em pausa até {time.strftime('%H:%M', time.gmtime(self.pausa_ate - 3 * 3600))} "
                             f"(último erro: {self.ultimo_erro})")
        try:
            try:
                self._login_direto()
            except Exception as e:
                log.info("Tagme: login direto não funcionou (%s); tentando pelo Portal de acesso", str(e)[:120])
                self._login_sso()
        except Exception as e:
            # Recusou: espera 30 min, depois 1 h, 2 h, até 4 h antes de tentar de novo.
            # Insistir a cada rodada (5 em 5 min) faz o firewall da Tagme bloquear o robô ainda mais.
            if _sem_internet(e):  # 27/12: o site nem respondeu: não é recusa, tenta de novo em 2 min sem contar falha
                self.pausa_ate, self.ultimo_erro = agora + 120, "sem internet no notebook: " + str(e)[:120]
                self._salvar()
                raise RuntimeError(self.ultimo_erro) from None
            self.falhas += 1
            self.pausa_ate = agora + 60 * min(30 * 2 ** (self.falhas - 1), 240)
            if isinstance(e, TagmeCodigoEmail):  # cada tentativa manda um e-mail novo: espera alguém rodar o LOGIN_TAGME
                self.pausa_ate = agora + 12 * 3600
            self.ultimo_erro = str(e)[:200]
            self.token = None
            self._salvar()
            raise
        if self.falhas:
            log.info("Tagme: voltou a funcionar depois de %s falha(s)", self.falhas)
        self.falhas, self.pausa_ate, self.ultimo_erro = 0, 0.0, ""
        self._salvar()

    def estado_falha(self) -> dict:
        return {"falhas": self.falhas, "pausa_ate": self.pausa_ate, "ultimo_erro": self.ultimo_erro}

    def _checar_mfa(self, dados):
        if _procurar(dados, "challengeToken") or (isinstance(dados, dict) and (
                dados.get("mfaRequired") or (dados.get("data") or {}).get("mfaRequired"))):
            raise RuntimeError("a conta da Tagme pede verificação em duas etapas (MFA); "
                               "o robô não consegue entrar sozinho com ela.")

    def _login_direto(self):
        log.info("Tagme: fazendo login direto")
        r = None
        for corpo in ({"username": self.email, "password": self.senha}, {"email": self.email, "password": self.senha}):
            r = self.http.post(API + "/auth/login", json=corpo)
            log.info("Tagme: login direto -> %s", r.status_code)
            if r.status_code < 300:
                break
        if r.status_code >= 300:
            raise RuntimeError(f"{r.status_code}")
        dados = r.json()
        base = dados.get("data") if isinstance(dados.get("data"), dict) else dados
        if base.get("mfaRequired") and base.get("challengeToken"):
            if not self.pedir_codigo:
                raise RuntimeError("a Tagme pediu o código do autenticador: rode o LOGIN_TAGME no notebook "
                                   "e digite o código uma vez")
            metodo = "aplicativo autenticador" if base.get("method") != "otp" else \
                f"código enviado para {base.get('maskedDestination') or 'seu contato'}"
            codigo = self.pedir_codigo(f"Digite o código de 6 dígitos ({metodo}): ").strip()
            corpo = {"challengeToken": base["challengeToken"], "code": codigo}
            if base.get("trustedDeviceOffered"):
                corpo["rememberDevice"] = int(base.get("trustedDeviceTtlDays") or 30)
            r = self.http.post(API + "/auth/login/mfa", json=corpo)
            log.info("Tagme: código do autenticador -> %s", r.status_code)
            if r.status_code >= 300:
                raise RuntimeError(f"a Tagme não aceitou o código ({r.status_code}): {r.text[:150]}")
            dados = r.json()
        self._checar_mfa(dados)
        self._guardar(dados)
        log.info("Tagme: login OK")

    def _login_sso(self):
        try:
            self._login_portal()
        except TagmeCirculo as e:
            log.info("Tagme: %s; tentando de novo com a sessão limpa", e)
            self.sso_cookies = {}
            time.sleep(3)
            try:
                self._login_portal()
            except TagmeCirculo:
                raise RuntimeError("o Portal da Tagme fica voltando para a mesma página, mesmo com a sessão limpa") from None

    def _login_portal(self):
        """Mesmo caminho do navegador: tela do Portal de acesso -> código -> troca pelo acesso."""
        sso = _cliente(NAVEGADOR, seguir=False)
        for k, v in (self.sso_cookies or {}).items():  # sessão já aberta no Portal: entra sem senha/código
            try:
                sso.cookies.set(k, v, domain="sso.tagme.com.br")
            except Exception:
                pass

        def guardar_sso():
            try:
                self.sso_cookies = {c.name: c.value for c in sso.cookies.jar if _cookie_util(c.name)}
                self._salvar()
            except Exception:
                pass

        acao_pedida = []

        def seguir(r):
            """27/12: depois da senha ou do código, o Portal às vezes manda para outra página DELE antes de liberar.
            Segue só dentro do próprio Portal, até a liberação (code=) ou uma tela."""
            for _ in range(8):
                loc = r.headers.get("location", "")
                if r.status_code not in (301, 302, 303, 307, 308) or not loc or "code=" in urlparse(loc).query:
                    break
                url = urljoin(str(r.url), loc)
                if urlparse(url).hostname != "sso.tagme.com.br":
                    break
                acao_pedida[:] = parse_qs(urlparse(url).query).get("execution", [])
                log.info("Tagme: o Portal mandou para %s %s", urlparse(url).path[-60:],
                         " ".join(a for a in acao_pedida if a in _ACOES))
                r = sso.get(url)
            else:
                raise TagmeCirculo("o Portal ficou em círculos")
            return r

        state = secrets.token_hex(16)
        r = sso.get(SSO_AUTH, params={"client_id": "tagme-reservation", "redirect_uri": REDIRECT,
                                      "response_type": "code", "scope": "openid profile email",
                                      "state": state})
        log.info("Tagme: portal de acesso -> %s", r.status_code)
        if r.status_code in (301, 302, 303) and "code=" in r.headers.get("location", ""):
            log.info("Tagme: Portal de acesso ainda lembrava a sessão (sem senha nem código)")
            guardar_sso()
            return self._trocar_codigo(r.headers["location"])
        m = re.search(r'<form[^>]*action="([^"]+)"', r.text)
        if not m:
            raise RuntimeError(f"não achei o formulário do Portal de acesso (HTTP {r.status_code}).")
        acao = urljoin(str(r.url), _html.unescape(m.group(1)))
        campos = dict(re.findall(r'<input[^>]*type="hidden"[^>]*name="([^"]+)"[^>]*value="([^"]*)"', r.text))
        campos.update({"username": self.email, "password": self.senha, "credentialId": ""})
        if re.search(r'name="rememberMe"', r.text):  # 27/12: "Lembrar-me", para o acesso durar mais e pedir menos código
            campos["rememberMe"] = "on"
        inicio_login = time.time()
        r = seguir(sso.post(acao, data=campos))
        log.info("Tagme: envio do login -> %s", r.status_code)
        if r.status_code == 200 and re.search(r'name="(otp|totp)"', r.text):
            if not self.pedir_codigo:
                raise RuntimeError("o Portal de acesso pediu o código do autenticador: rode o LOGIN_TAGME no "
                                   "notebook e digite o código uma vez")
            m2 = re.search(r'<form[^>]*action="([^"]+)"', r.text)
            campo = re.search(r'name="(otp|totp)"', r.text).group(1)
            ocultos = dict(re.findall(r'<input[^>]*type="hidden"[^>]*name="([^"]+)"[^>]*value="([^"]*)"', r.text))
            if campo == "totp":  # primeiro cadastro: mostra a chave para colocar no aplicativo
                chave = ocultos.get("totpSecret", "")
                print("\nA Tagme pediu para CADASTRAR o autenticador. No aplicativo (Google/Microsoft Authenticator),"
                      " adicione uma conta por CHAVE e digite:\n   " + re.sub(r"(.{4})", r"\1 ", chave).strip() + "\n")
            ocultos[campo] = self.pedir_codigo("Digite o código de 6 dígitos do autenticador: ").strip()
            r = seguir(sso.post(urljoin(str(r.url), _html.unescape(m2.group(1))), data=ocultos))
            log.info("Tagme: código do autenticador -> %s", r.status_code)
        if r.status_code == 200 and 'name="emailCode"' in r.text:  # 17/12: código de uso único por e-mail
            pedir = self.pedir_codigo
            if not pedir:  # robô sozinho: pega o código no Gmail do robô (se configurado)
                cod_auto = codigo_do_gmail(inicio_login)
                if cod_auto:
                    pedir = lambda _t, _c=[cod_auto]: (_c.pop() if _c else "")
            if not pedir:
                raise TagmeCodigoEmail(
                    "a Tagme passou a pedir um código enviado por e-mail para entrar. Rode o LOGIN_TAGME no "
                    "notebook da loja e digite o código que chegar no e-mail (o robô para de tentar até lá, "
                    "para não encher o e-mail de códigos)")
            m2 = re.search(r'<form[^>]*id="kc-email-code-form"[^>]*action="([^"]+)"', r.text, re.S) or \
                re.search(r'<form[^>]*action="([^"]+)"', r.text)
            for tent in range(3):
                cod = pedir("Digite o código de 6 dígitos que chegou no E-MAIL da Tagme: ").strip()
                if not cod:
                    raise TagmeCodigoEmail("a Tagme não aceitou o código lido do e-mail; rode o LOGIN_TAGME no notebook")
                r2 = seguir(sso.post(urljoin(str(r.url), _html.unescape(m2.group(1))), data={"emailCode": cod, "login": ""}))
                log.info("Tagme: código do e-mail -> %s", r2.status_code)
                if r2.status_code == 200 and 'name="emailCode"' in r2.text and tent < 2:
                    print("A Tagme não aceitou esse código. Confira o último e-mail e tente de novo.")
                    m3 = re.search(r'<form[^>]*id="kc-email-code-form"[^>]*action="([^"]+)"', r2.text, re.S)
                    if m3:
                        m2, r = m3, r2
                    continue
                r = r2
                break
        guardar_sso()
        destino = r.headers.get("location", "")
        if r.status_code not in (301, 302, 303) or "code=" not in destino:
            try:  # guarda a tela que voltou (sem senha) para diagnóstico, só no computador onde rodou
                import os as _os
                from pathlib import Path as _P
                pasta = _os.getenv("ROBO_DIAG") or (str(_P(self.arquivo_sessao).parent) if self.arquivo_sessao else "")
                if pasta:
                    _P(pasta).mkdir(parents=True, exist_ok=True)
                    (_P(pasta) / "tagme_login_resposta.html").write_text(
                        f"<!-- HTTP {r.status_code} location={destino[:200]} -->\n" + r.text, encoding="utf-8")
            except Exception:
                pass
            self.sso_cookies = {}  # sessão velha pela metade atrapalha a próxima tentativa
            pede = next((_ACOES[a] for a in acao_pedida if a in _ACOES), "")
            if pede:
                raise RuntimeError(f"a Tagme está pedindo para {pede} antes de liberar o acesso. Entre uma vez no site da "
                                   "Tagme com a conta do robô e conclua esse passo; depois o robô volta a entrar sozinho")
            para = urlparse(destino)
            onde = f", foi para {para.hostname or ''}{para.path[-50:]}" if destino else ""
            titulo = re.search(r"<title>([^<]{1,80})", r.text or "")
            erro = re.search(r'(?:kc-feedback-text|alert-error|input-error)[^>]*>\s*([^<]{3,120})', r.text)
            raise RuntimeError("o Portal de acesso não aceitou o login"
                               + (f" [HTTP {r.status_code}, tela: {titulo.group(1).strip() if titulo else '?'}{onde}]")
                               + (f": {erro.group(1).strip()}" if erro else
                                  " (confira e-mail e senha no .env; se a conta usa código no celular, "
                                  "o robô não consegue entrar)."))
        return self._trocar_codigo(destino)

    def _trocar_codigo(self, destino):
        code = parse_qs(urlparse(destino).query).get("code", [""])[0]
        ultimo = None
        for corpo in ({"authorizationCode": code, "redirectUri": REDIRECT},):
            r = self.http.post(API + "/auth/sso/exchange", json=corpo)
            log.info("Tagme: troca do código -> %s", r.status_code)
            if r.status_code < 300:
                dados = r.json()
                self._checar_mfa(dados)
                self._guardar(dados)
                log.info("Tagme: login OK (Portal de acesso)")
                return
            ultimo = r
            if r.status_code not in (400, 422):
                break
        txt = ultimo.text or ""
        if ultimo.status_code == 403 and ("<html" in txt.lower() or txt.lstrip().lower().startswith("<!doctype")):
            raise RuntimeError("o servidor da Tagme bloqueou o acesso do robô (403 do firewall, não é senha errada)")
        raise RuntimeError(f"a Tagme recusou a troca do código ({ultimo.status_code}): {txt[:150]}")

    def renovar(self):
        if self.refresh:
            r = self.http.post(API + "/auth/refresh", json={"refreshToken": self.refresh})
            if r.status_code < 300:
                try:
                    self._guardar(r.json())
                    return
                except Exception:
                    pass
        self.login()

    def _get(self, caminho, params=None):
        if not self.token:
            self.login()
        for tentativa in range(2):
            r = self.http.get(API + caminho, params=params,
                              headers={"Authorization": f"Bearer {self.token}"})
            if r.status_code in (401, 403) and tentativa == 0:
                self.renovar()
                continue
            if r.status_code >= 400:
                raise RuntimeError(f"Tagme respondeu {r.status_code} em {caminho}: {r.text[:200]}")
            return r.json()

    def _logar_campos(self, tipo, itens):
        if tipo in self._campos_logados or not itens:
            return
        self._campos_logados.add(tipo)
        a = itens[0]

        def resumo(d, prof=0):
            out = {}
            for k, v in d.items():
                if isinstance(v, dict) and prof < 2:
                    out[k] = resumo(v, prof + 1)
                elif isinstance(v, list):
                    out[k] = [resumo(v[0], prof + 1)] if v and isinstance(v[0], dict) and prof < 2 else "lista"
                elif any(p in k.lower() for p in ("name", "nome", "phone", "email", "cpf", "doc", "tel", "mail")):
                    out[k] = "…" if v else "(vazio)"
                else:
                    out[k] = type(v).__name__
            return out
        log.info("Tagme: campos de %s (sem dados pessoais): %s", tipo, json.dumps(resumo(a), ensure_ascii=False))

    # ---------- consultas ----------
    def fila(self) -> list[dict]:
        resp = self._get(f"/v2/waitlist/admin/venues/{self.venue_id}/entries")
        itens = _itens(resp)
        self._logar_campos("fila", itens)
        return itens

    def reservas(self, dia: date) -> list[dict]:
        todas, pagina = [], 1
        while True:
            resp = self._get(f"/reservations/list/venue/{self.venue_id}", params={
                "from": f"{dia.isoformat()}T00:00:00.000Z", "to": f"{dia.isoformat()}T23:59:59.999Z",
                "page": pagina, "limit": 100, "order": json.dumps({"time": "asc", "size": "asc"},
                                                                  separators=(",", ":"))})
            itens = _itens(resp)
            todas += itens
            total = _total(resp)
            if not itens or len(itens) < 100 or (total is not None and len(todas) >= total):
                break
            pagina += 1
            time.sleep(0.3)
        self._logar_campos("reserva", todas)
        return todas
