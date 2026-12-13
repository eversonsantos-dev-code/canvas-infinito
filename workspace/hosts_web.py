"""
hosts_web.py
Tela de servidores SSH (navegador). Servidor local so com stdlib, em 127.0.0.1,
porta efemera e token gerado na hora — mesmo modelo do canvas. Usa so o
ssh_hosts.py. Sobe sozinho, sem depender do back do canvas.

    python3 workspace/hosts_web.py [--sem-navegador]

A senha chega no corpo de UMA requisicao, vai direto para o paramiko e nao e
gravada nem logada. A chave privada nunca sai do disco; so a publica e exibida.

Acesso: login so com senha (hosts_acesso.py) com cookie de sessao. O token
da URL impressa no terminal segue valendo como token de servico (testes e CLI).
Porta fixa 11585 (HOSTS_WEB_PORTA muda); se estiver ocupada, usa uma livre.

O atalho da Area de Trabalho nao roda no console: `abrir` (hosts_cli.py) sobe
este servidor DESGRUDADO, atras de um arquivo de endpoint, e reaproveita o que
ja esta de pe; `parar` derruba. Assim fechar a janela do terminal nao deixa a
aba aberta respondendo "Failed to fetch" em tudo. O modo antigo continua em
`web` (console, Ctrl+C encerra).
"""

import http.server
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import threading
import time
import traceback
import urllib.request
import webbrowser

import hosts_acesso
import ssh_hosts

AQUI = os.path.dirname(os.path.abspath(__file__))
HTML = os.path.join(AQUI, "hosts_web.html")
TOKEN = secrets.token_urlsafe(32)
PORTA = 11585
COOKIE = "cw_hosts"
CSP = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
       "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
TRAVA = threading.Lock()          # hosts.json e ssh/config: um escritor por vez

_RE_HOST = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.\-:]*$")
_RE_USER = re.compile(r"^[A-Za-z_][A-Za-z0-9_.\-]*$")
_RE_CAMINHO = re.compile(r"^[\w./~\-]*$")


class Erro(Exception):
    def __init__(self, msg, codigo=400):
        super().__init__(msg)
        self.codigo = codigo


def validar(corpo):
    """Campo que vira linha do ~/.ssh/config tem que ser inofensivo (sem
    quebra de linha nem espaco): senao vira injecao de diretiva."""
    host = {
        "label": str(corpo.get("label") or corpo.get("alias") or "").strip(),
        "hostname": str(corpo.get("hostname") or "").strip(),
        "user": str(corpo.get("user") or "root").strip(),
        "key": str(corpo.get("key") or "").strip(),
        "remote_path": str(corpo.get("remote_path") or "").strip(),
        "notes": str(corpo.get("notes") or "").strip()[:500],
    }
    if not host["label"] or len(host["label"]) > 60 or "\n" in host["label"]:
        raise Erro("apelido vazio ou invalido")
    if not _RE_HOST.match(host["hostname"]):
        raise Erro("hostname/ip invalido")
    if not _RE_USER.match(host["user"]):
        raise Erro("usuario invalido")
    if not _RE_CAMINHO.match(host["key"]):
        raise Erro("caminho da chave invalido (sem espacos)")
    if "\n" in host["remote_path"] or "\r" in host["remote_path"]:
        raise Erro("pasta remota invalida")
    try:
        host["port"] = int(corpo.get("port") or 22)
    except (TypeError, ValueError):
        raise Erro("porta invalida")
    if not 1 <= host["port"] <= 65535:
        raise Erro("porta invalida")
    return host


def _publico(data, h):
    kp = ssh_hosts.key_for(data, h)
    return dict(h, chave_existe=os.path.exists(kp), chave_caminho=kp,
                comando="ssh " + h["alias"])


def estado():
    data = ssh_hosts.load_hosts()
    kp = ssh_hosts.expand(data["default_key"])
    pub = ""
    if os.path.exists(kp + ".pub"):
        pub = ssh_hosts.read_pub(kp)
    return {"hosts": [_publico(data, h) for h in data["hosts"]],
            "chave_padrao": {"caminho": kp, "existe": os.path.exists(kp),
                             "publica": pub},
            "paramiko": _tem_paramiko()}


def _tem_paramiko():
    try:
        ssh_hosts._paramiko()
        return True
    except RuntimeError:
        return False


def _achar(data, hid):
    h = ssh_hosts.get(data, hid)
    if not h:
        raise Erro("servidor nao encontrado", 404)
    return h


def salvar(corpo):
    campos = validar(corpo)
    with TRAVA:
        data = ssh_hosts.load_hosts()
        hid = corpo.get("id")
        if hid:
            h = dict(_achar(data, hid), **campos)
            h["alias"] = ssh_hosts.slug(h["label"])
        else:
            h = dict(campos, id=ssh_hosts.new_id(data, campos["label"]),
                     alias=ssh_hosts.slug(campos["label"]))
        if any(o["alias"] == h["alias"] and o["id"] != h.get("id")
               for o in data["hosts"]):
            raise Erro("ja existe um servidor com esse apelido")
        ssh_hosts.upsert(data, h)
        ssh_hosts.save_hosts(data)
        ssh_hosts.sync_ssh_config(data)
    return {"ok": True, "id": h["id"]}


def remover(corpo):
    with TRAVA:
        data = ssh_hosts.load_hosts()
        ssh_hosts.remove(data, _achar(data, corpo.get("id"))["id"])
        ssh_hosts.save_hosts(data)
        ssh_hosts.sync_ssh_config(data)
    return {"ok": True}


def gerar_chave(_corpo):
    data = ssh_hosts.load_hosts()
    caminho, criada = ssh_hosts.ensure_key(data["default_key"])
    return {"ok": True, "criada": criada, "publica": ssh_hosts.read_pub(caminho)}


def instalar(corpo):
    senha = corpo.get("senha") or ""
    if not senha:
        raise Erro("informe a senha")
    data = ssh_hosts.load_hosts()
    h = _achar(data, corpo.get("id"))
    try:
        ssh_hosts.install_key(h, senha, ssh_hosts.key_for(data, h))
    except RuntimeError as exc:
        raise Erro(str(exc), 502)
    except Exception as exc:                  # noqa: BLE001 — auth/rede viram mensagem
        raise Erro(ssh_hosts.explicar_erro(exc, por_senha=True), 502)
    with TRAVA:
        data = ssh_hosts.load_hosts()
        h = _achar(data, corpo.get("id"))
        h["key_installed"] = True
        ssh_hosts.upsert(data, h)
        ssh_hosts.save_hosts(data)
        ssh_hosts.sync_ssh_config(data)
    return {"ok": True}


def testar(corpo):
    data = ssh_hosts.load_hosts()
    h = _achar(data, corpo.get("id"))
    ok, msg, codigo = ssh_hosts.test_connection_detalhado(h, ssh_hosts.key_for(data, h))
    if ok != h.get("key_installed"):
        with TRAVA:
            data = ssh_hosts.load_hosts()
            h = _achar(data, corpo.get("id"))
            h["key_installed"] = ok
            ssh_hosts.upsert(data, h)
            ssh_hosts.save_hosts(data)
    return {"ok": ok, "mensagem": msg, "codigo": codigo}


def confiar(corpo):
    """Servidor reinstalado: esquece a impressao digital antiga e testa de novo
    (o teste grava a nova). So age se o teste mesmo acusar mudanca."""
    data = ssh_hosts.load_hosts()
    h = _achar(data, corpo.get("id"))
    _ok, _msg, codigo = ssh_hosts.test_connection_detalhado(h, ssh_hosts.key_for(data, h))
    if codigo != "host_key_mudou":
        raise Erro("a impressao digital deste servidor nao mudou")
    ssh_hosts.esquecer_host_key(h)
    return testar(corpo)


def importar(_corpo):
    with TRAVA:
        data = ssh_hosts.load_hosts()
        novos = ssh_hosts.import_ssh_config(data)
        for h in novos:
            ssh_hosts.upsert(data, h)
        ssh_hosts.save_hosts(data)
    return {"ok": True, "importados": len(novos)}


def sessao(_corpo):
    return {"logado": True}


def sincronizar_win(_corpo):
    r = ssh_hosts.sincronizar_windows(ssh_hosts.load_hosts())
    if not r:
        raise Erro("Windows nao encontrado (sem /mnt/c/Users/*/.ssh)", 404)
    return {"ok": True, "config": r["config"], "chaves": r["chaves_copiadas"]}


ROTAS = {"/api/sessao": sessao, "/api/salvar": salvar, "/api/remover": remover,
         "/api/chave": gerar_chave, "/api/instalar": instalar,
         "/api/testar": testar, "/api/confiar": confiar, "/api/importar": importar,
         "/api/windows": sincronizar_win}


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = "hosts-web"

    def log_message(self, *a):               # nada de log: corpo pode ter senha
        pass

    def _host_ok(self):
        # Barra DNS rebinding: so aceita o nome que o proprio servidor anunciou.
        porta = self.server.server_address[1]
        return self.headers.get("Host") in ("127.0.0.1:%d" % porta,
                                            "localhost:%d" % porta)

    def _json(self, codigo, obj, extra=()):
        corpo = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(codigo)
        for k, v in extra:
            self.send_header(k, v)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(corpo)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(corpo)

    def _origem_ok(self):
        # Barra POST vindo de outro site. SameSite=Strict ja cobre; isto e a 2a trava.
        origem = self.headers.get("Origin")
        if not origem:
            return True
        porta = self.server.server_address[1]
        return origem in ("http://127.0.0.1:%d" % porta, "http://localhost:%d" % porta)

    def _token_sessao(self):
        for parte in (self.headers.get("Cookie") or "").split(";"):
            nome, _, valor = parte.strip().partition("=")
            if nome == COOKIE:
                return valor
        return ""

    def _autorizado(self):
        if not self._host_ok():
            return False
        tok = self.headers.get("X-Token") or ""
        return (secrets.compare_digest(tok.encode("utf-8"), TOKEN.encode("utf-8"))
                or hosts_acesso.sessao_valida(self._token_sessao()))

    def _login(self, corpo):
        if not hosts_acesso.configurado():
            return self._json(503, {"erro": "acesso nao configurado: rode "
                                    "python3 workspace/hosts_cli.py acesso"})
        token, espera = hosts_acesso.login(str(corpo.get("senha") or ""))
        if espera:
            return self._json(429, {"erro": "muitas tentativas, espere %ds" % espera},
                              [("Retry-After", str(espera))])
        if not token:
            return self._json(401, {"erro": "senha invalida"})
        self._json(200, {"ok": True}, [("Set-Cookie",
                         "%s=%s; HttpOnly; SameSite=Strict; Path=/; Max-Age=%d"
                         % (COOKIE, token, hosts_acesso.SESSAO_TTL))])

    def _sair(self):
        hosts_acesso.sair(self._token_sessao())
        self._json(200, {"ok": True}, [("Set-Cookie",
                         "%s=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0" % COOKIE)])

    def do_GET(self):
        if not self._host_ok():
            return self._json(403, {"erro": "host invalido"})
        caminho = self.path.split("?", 1)[0]
        if caminho == "/":
            with open(HTML, "rb") as f:
                corpo = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", CSP)
            self.send_header("Content-Length", str(len(corpo)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(corpo)
        elif caminho == "/api/sessao":
            self._json(200, {"logado": self._autorizado(),
                             "configurado": hosts_acesso.configurado()})
        elif caminho == "/api/estado":
            if not self._autorizado():
                return self._json(403, {"erro": "faca login"})
            self._json(200, estado())
        else:
            self._json(404, {"erro": "nao encontrado"})

    def do_POST(self):
        if not self._host_ok() or not self._origem_ok():
            return self._json(403, {"erro": "origem invalida"})
        publica = self.path in ("/api/login", "/api/logout")
        if not publica and not self._autorizado():
            return self._json(403, {"erro": "faca login"})
        fn = ROTAS.get(self.path)
        if not fn and not publica:
            return self._json(404, {"erro": "nao encontrado"})
        try:
            if "application/json" not in (self.headers.get("Content-Type") or ""):
                raise Erro("Content-Type deve ser application/json", 415)
            n = int(self.headers.get("Content-Length") or 0)
            if n > 65536:
                raise Erro("corpo grande demais", 413)
            corpo = json.loads(self.rfile.read(n) or b"{}")
            if not isinstance(corpo, dict):
                raise Erro("corpo invalido")
            if self.path == "/api/login":
                return self._login(corpo)
            if self.path == "/api/logout":
                return self._sair()
            self._json(200, fn(corpo))
        except Erro as exc:
            self._json(exc.codigo, {"erro": str(exc)})
        except ValueError:
            self._json(400, {"erro": "json invalido"})
        except Exception:                     # noqa: BLE001
            traceback.print_exc(file=sys.stderr)   # detalhe fica no terminal, nao na resposta
            self._json(500, {"erro": "erro interno"})


# ------------------------------------------------- ciclo de vida (processo proprio)
# O atalho da Area de Trabalho nao pode depender da janela do console: fechada a
# janela, o servidor morria e a aba ja aberta passava a responder "Failed to
# fetch" em tudo. Agora ele e um processo proprio, achado por um arquivo de
# endpoint (pid, porta, criado_em) ao lado do hosts.json — a mesma ideia do
# canvas (`workspace/canvas/daemon.py`): abrir de novo REATA no que ja esta de pe.

def caminho_endpoint():
    return os.path.join(ssh_hosts.config_dir(), "hosts_web.json")


def caminho_log():
    return os.path.join(ssh_hosts.config_dir(), "hosts_web.log")


def hora_criacao(pid):
    """`starttime` de /proc/<pid>/stat: assinatura contra pid reaproveitado.
    Zumbi conta como morto; None quando nao existe."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return None
    if pid <= 0:
        return None
    try:
        with open("/proc/%d/stat" % pid, "rb") as f:
            dados = f.read().decode("utf-8", "replace")
    except OSError:
        return None
    campos = dados[dados.rindex(")") + 2:].split()
    if campos[0] in ("Z", "X"):
        return None
    return int(campos[19])


def _assinatura_codigo():
    """mtime deste arquivo: servidor de pe com codigo velho e trocado por um novo."""
    try:
        return int(os.path.getmtime(os.path.abspath(__file__)))
    except OSError:
        return 0


def _saude(porta, timeout=1.0):
    """True so quando quem atende nessa porta e o NOSSO servidor (nao outro qualquer)."""
    try:
        with urllib.request.urlopen("http://127.0.0.1:%d/api/sessao" % int(porta),
                                    timeout=timeout) as r:
            d = json.loads(r.read().decode("utf-8", "replace"))
            return (r.headers.get("Server", "").startswith("hosts-web")
                    and isinstance(d, dict) and "logado" in d)
    except Exception:                                   # noqa: BLE001
        return False


def ler_endpoint():
    try:
        with open(caminho_endpoint(), encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return None
    if not all(k in d for k in ("pid", "porta", "criado_em")):
        return None
    return d


def gravar_endpoint(d):
    os.makedirs(os.path.dirname(caminho_endpoint()), exist_ok=True)
    tmp = caminho_endpoint() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f)
    os.chmod(tmp, 0o600)
    os.replace(tmp, caminho_endpoint())


def apagar_endpoint(so_se_pid=None):
    """Apaga o hosts_web.json — com `so_se_pid`, so se ainda aponta para esse pid
    (um servidor que morre nao pode apagar o arquivo do que ja o substituiu)."""
    if so_se_pid is not None:
        ep = ler_endpoint()
        if ep and ep.get("pid") != so_se_pid:
            return False
    try:
        os.remove(caminho_endpoint())
        return True
    except OSError:
        return False


def descobrir():
    """O servidor vivo, ou None. As duas travas do canvas: pid vivo com a hora de
    criacao batendo E ele respondendo nesta porta."""
    ep = ler_endpoint()
    if not ep:
        return None
    if hora_criacao(ep.get("pid")) != ep.get("criado_em"):
        return None
    if not _saude(ep.get("porta")):
        return None
    return ep


def no_ar():
    """Porta do servidor que ja esta de pe, ou None."""
    ep = descobrir()
    return int(ep["porta"]) if ep else None


def _log_para_arquivo():
    os.makedirs(os.path.dirname(caminho_log()), exist_ok=True)
    fd = os.open(caminho_log(), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    f = os.fdopen(fd, "a", encoding="utf-8", buffering=1)
    sys.stdout = sys.stderr = f
    print("\n=== %s  pid %d  hosts_web (fundo)"
          % (time.strftime("%d-%m-%Y %H:%M:%S"), os.getpid()))


def garantir(espera=20):
    """(porta, novo). Reaproveita o servidor de pe; sobe um DESGRUDADO (sem
    console, sem sessao) quando nao ha nenhum."""
    ep = descobrir()
    if ep and ep.get("codigo") != _assinatura_codigo():
        parar(ep)                          # codigo novo em disco: troca em silencio
        ep = None
    if ep:
        return int(ep["porta"]), False
    p = subprocess.Popen([sys.executable, os.path.abspath(__file__),
                          "--sem-navegador", "--fundo"],
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True,
                         close_fds=True)
    limite = time.time() + espera
    while time.time() < limite:
        ep = descobrir()
        if ep and ep.get("pid") == p.pid:
            return int(ep["porta"]), True
        if p.poll() is not None:
            raise RuntimeError("a tela de servidores nao subiu (saiu com %s) — ver %s"
                               % (p.returncode, caminho_log()))
        time.sleep(0.15)
    raise RuntimeError("a tela de servidores nao respondeu em %ds — ver %s"
                       % (espera, caminho_log()))


def parar(ep=None, espera=8):
    """Derruba o servidor de fundo: pede com SIGTERM, espera, mata se nao morrer."""
    ep = ep or descobrir()
    if not ep:
        return False
    pid, criado = ep.get("pid"), ep.get("criado_em")
    try:
        os.kill(int(pid), signal.SIGTERM)
    except (OSError, ValueError):
        pass
    limite = time.time() + espera
    while time.time() < limite and hora_criacao(pid) == criado:
        time.sleep(0.1)
    if hora_criacao(pid) == criado:
        try:
            os.kill(int(pid), signal.SIGKILL)
        except (OSError, ValueError):
            pass
        time.sleep(0.3)
    apagar_endpoint(so_se_pid=pid)
    return hora_criacao(pid) != criado


def _abrir(url):
    for exe in ("wslview", "xdg-open"):
        if shutil.which(exe):
            subprocess.Popen([exe, url], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
            return
    if shutil.which("explorer.exe"):          # WSL sem wslview
        subprocess.Popen(["explorer.exe", url], stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)
        return
    webbrowser.open(url)


def servir(abrir=True, fundo=False):
    porta = no_ar()                           # ja tem um de pe? nao subir um segundo
    if porta:
        url = "http://127.0.0.1:%d/" % porta
        print("Servidores SSH: %s\n(ja estava de pe; para derrubar: servidores parar)" % url,
              flush=True)
        if abrir:
            _abrir(url)
        return
    if fundo:
        _log_para_arquivo()
    try:
        porta = int(os.environ.get("HOSTS_WEB_PORTA") or PORTA)
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", porta), Handler)
    except OSError:                           # ocupada: usa uma livre
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    porta = srv.server_address[1]
    gravar_endpoint({"pid": os.getpid(), "porta": porta,
                     "criado_em": hora_criacao(os.getpid()),
                     "codigo": _assinatura_codigo()})
    if fundo:
        # No log NAO vai o token: quem ler o arquivo nao ganha a API. O login (senha/PIN) basta.
        print("Servidores SSH: http://127.0.0.1:%d/ (fundo, pid %d)"
              % (porta, os.getpid()), flush=True)
    else:
        print("Servidores SSH: http://127.0.0.1:%d/#%s\n"
              "(Ctrl+C encerra; pelo atalho, 'servidores parar')" % (porta, TOKEN), flush=True)
    try:
        if abrir:
            _abrir("http://127.0.0.1:%d/" % porta)   # sem o token: o login basta
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
        apagar_endpoint(so_se_pid=os.getpid())


if __name__ == "__main__":
    servir(abrir="--sem-navegador" not in sys.argv, fundo="--fundo" in sys.argv)
