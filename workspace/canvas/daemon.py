"""
daemon.py — o servidor do canvas como processo PROPRIO, separado da janela.

    python daemon.py        # sobe o servidor e fica vivo ate ser parado

E a ideia nº 1 trazida do Orca (`workspace/IDEIAS-ORCA.md`): o PTY vive num
processo que a janela NAO controla. Fechar e reabrir a janela reconecta ao
mesmo daemon e reata os terminais vivos — o `claude` que estava no meio de uma
tarefa continua exatamente onde estava. So morre de proposito
(`/api/daemon/parar`) ou quando o Windows desliga.

Como a janela acha o daemon: um arquivo `daemon.json` ao lado do `canvas.json`
com `{pid, porta, token, criado_em}`. Antes de confiar nele, o launcher
confere TRES coisas, porque cada uma sozinha mente:
  1. o pid esta vivo E a hora de criacao do processo bate com a gravada
     (pid e reaproveitado pelo Windows; a hora de criacao nao se repete);
  2. `/saude` responde com o token gravado (e o NOSSO servidor, nesta porta);
  3. se o codigo em disco mudou desde que o daemon subiu e nao ha terminal
     vivo, o daemon velho e trocado por um novo em silencio. Com terminal vivo
     fica o velho, e a barra avisa — matar sessao para atualizar e decisao dele.

Um so daemon por pasta de estado: `daemon.lock` fica travado (flock) enquanto
o processo vive; o segundo que tentar subir sai na hora. O lock some sozinho
quando o processo morre, mesmo por queda.

O arquivo daemon.json contem o token — NUNCA imprimir o conteudo dele, nem no
log, nem em teste. So pid e porta.
"""

import json
import os
import signal
import subprocess
import sys
import threading
import time
import urllib.request

if os.name == "nt":
    import ctypes
    import msvcrt
    from ctypes import wintypes
else:
    import fcntl

_AQUI = os.path.dirname(os.path.abspath(__file__))
if _AQUI not in sys.path:
    sys.path.insert(0, _AQUI)

import core                                                 # noqa: E402


# ---------------------------------------------------------------- caminhos

def pasta():
    # Segue `core.ESTADO_PATH` em tempo de chamada (testes remendam em memoria;
    # o daemon de teste herda a pasta por CW_PASTA_ESTADO — ver core.pasta_estado).
    return os.path.dirname(core.ESTADO_PATH)


def caminho_endpoint():
    return os.path.join(pasta(), "daemon.json")


def caminho_lock():
    return os.path.join(pasta(), "daemon.lock")


def caminho_log():
    return os.path.join(pasta(), "daemon.log")


# ------------------------------------------------------------ processo

# Hora de criacao e a assinatura contra pid reusado: o `starttime` de /proc/<pid>/stat
# (em tiques desde o boot). Zumbi conta como morto.

def _hora_criacao_unix(pid):
    """Inteiro de criacao do processo (starttime), ou None se nao existe/ja saiu."""
    try:
        with open("/proc/%d/stat" % pid, "rb") as f:
            dados = f.read().decode("utf-8", "replace")
    except OSError:
        if os.path.isdir("/proc"):
            return None
        # macOS nao tem /proc: a hora de inicio dada pelo ps faz o mesmo papel
        r = subprocess.run(["ps", "-o", "lstart=", "-p", str(int(pid))], capture_output=True, text=True)
        return r.stdout.strip() or None
    # O nome do processo (campo 2) vem entre parenteses e pode ter espaco: corta depois do ultimo ")".
    campos = dados[dados.rindex(")") + 2:].split()
    if campos[0] in ("Z", "X"):
        return None
    return int(campos[19])


def _hora_criacao_windows(pid):
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    h = k32.OpenProcess(0x1000, False, pid)            # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return None
    try:
        codigo = wintypes.DWORD()
        if not k32.GetExitCodeProcess(wintypes.HANDLE(h), ctypes.byref(codigo)) or codigo.value != 259:
            return None                                 # 259 = STILL_ACTIVE
        t = [wintypes.FILETIME() for _ in range(4)]
        if not k32.GetProcessTimes(wintypes.HANDLE(h), *[ctypes.byref(x) for x in t]):
            return None
        return (t[0].dwHighDateTime << 32) | t[0].dwLowDateTime
    finally:
        k32.CloseHandle(wintypes.HANDLE(h))


def hora_criacao(pid):
    """Inteiro de criacao do processo (starttime / FILETIME), ou None se nao existe/ja saiu."""
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return None
    if pid <= 0:
        return None
    return _hora_criacao_windows(pid) if os.name == "nt" else _hora_criacao_unix(pid)


def pid_vivo(pid):
    return hora_criacao(pid) is not None


def matar(pid):
    try:
        os.kill(int(pid), getattr(signal, "SIGKILL", signal.SIGTERM))  # no Windows: TerminateProcess
        return True
    except (OSError, ValueError):
        return False


# ---------------------------------------------------------------- endpoint

def ler_endpoint():
    try:
        with open(caminho_endpoint(), encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return None
    if not all(k in d for k in ("pid", "porta", "token", "criado_em")):
        return None
    return d


def gravar_endpoint(d):
    os.makedirs(pasta(), exist_ok=True)
    tmp = caminho_endpoint() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f)
    os.replace(tmp, caminho_endpoint())


def apagar_endpoint(so_se_pid=None):
    """Apaga o daemon.json — se `so_se_pid` vier, so quando o arquivo ainda
    aponta para esse pid (um daemon que morre nao pode apagar o arquivo do
    daemon novo que ja o substituiu)."""
    if so_se_pid is not None:
        ep = ler_endpoint()
        if ep and ep.get("pid") != so_se_pid:
            return False
    try:
        os.remove(caminho_endpoint())
        return True
    except OSError:
        return False


def url_base(ep):
    return "http://127.0.0.1:%d" % int(ep["porta"])


def url_janela(ep):
    import urllib.parse
    return "%s/?%s" % (url_base(ep), urllib.parse.urlencode({"t": ep["token"]}))


def _get(ep, rota, timeout=1.5, metodo="GET"):
    import urllib.parse
    sep = "&" if "?" in rota else "?"
    req = urllib.request.Request("%s%s%st=%s" % (url_base(ep), rota, sep, urllib.parse.quote(ep["token"])),
                                 method=metodo)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        corpo = r.read().decode("utf-8", "replace")
        return r.status, corpo


def responde(ep, timeout=1.5):
    try:
        st, corpo = _get(ep, "/saude", timeout)
        return st == 200 and corpo.strip() == "ok"
    except Exception:                                       # noqa: BLE001
        return False


def info(ep, timeout=2.0):
    try:
        st, corpo = _get(ep, "/api/daemon/info", timeout)
        return json.loads(corpo) if st == 200 else None
    except Exception:                                       # noqa: BLE001
        return None


def descobrir():
    """O daemon vivo desta pasta, ou None. As tres verificacoes do cabecalho."""
    ep = ler_endpoint()
    if not ep:
        return None
    if hora_criacao(ep["pid"]) != ep["criado_em"]:
        return None                       # morreu, ou o pid e de outro processo
    if not responde(ep):
        return None                       # vivo mas nao e (mais) o nosso servidor
    return ep


# ------------------------------------------------------------- lancamento

# No Windows `start_new_session` nao vale: sem console e fora do grupo de quem chamou.
_DESGRUDADO = (subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
               | subprocess.CREATE_BREAKAWAY_FROM_JOB) if os.name == "nt" else 0


def iniciar(espera=25):
    """Sobe um daemon novo, DESGRUDADO deste processo (sem console, sem job),
    e espera ele responder. Devolve (endpoint, novo): `novo` e False quando o
    que respondeu foi um daemon que JA existia (o nosso saiu pelo lock)."""
    exe = sys.executable
    ultimo_erro = None
    for tentativa in range(4):
        # daemon.json apontando para pid MORTO (o daemon anterior saiu na marra,
        # sem o finally): nao engana mais ninguem, e nao pode mascarar o novo.
        velho = ler_endpoint()
        if velho and hora_criacao(velho.get("pid")) != velho.get("criado_em"):
            apagar_endpoint()
        p = subprocess.Popen([exe, os.path.join(_AQUI, "daemon.py")], cwd=_AQUI,
                             start_new_session=True, close_fds=True, creationflags=_DESGRUDADO,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
        limite = time.time() + espera
        while time.time() < limite:
            ep = ler_endpoint()
            if ep and p.pid in (ep.get("pid"), ep.get("pai")) and responde(ep):
                return ep, True
            if p.poll() is not None:
                break
            time.sleep(0.15)
        else:
            raise RuntimeError("daemon nao respondeu em %ds — ver %s" % (espera, caminho_log()))
        # Saiu antes de responder. Codigo 3 = o lock estava ocupado. Ou ha um
        # daemon vivo que e o bom (cujo daemon.json pode ter sido apagado — ele
        # regrava em ate 2s), ou um daemon em AGONIA ainda segura o lock (acabou
        # de receber /api/daemon/parar e leva ate 4s para morrer): nesse caso,
        # espera e tenta de novo. Outro codigo = quebrou (daemon.log).
        if p.returncode != 3:
            raise RuntimeError("daemon saiu com codigo %s — ver %s" % (p.returncode, caminho_log()))
        prazo = time.time() + 10
        while time.time() < prazo:
            ep = descobrir()
            if ep:
                return ep, False
            dono = ler_endpoint()
            if not dono or hora_criacao(dono.get("pid")) != dono.get("criado_em"):
                break                 # o dono do lock morreu (ou sumiu): tenta subir de novo
            time.sleep(0.2)           # dono vivo mas "parando": espera ele morrer
        ultimo_erro = "lock ocupado por um daemon que nao responde (tentativa %d)" % (tentativa + 1)
        time.sleep(0.5)
    raise RuntimeError("%s — ver %s" % (ultimo_erro, caminho_log()))


def precisa_trocar(inf):
    """Codigo novo em disco E nenhum terminal vivo: trocar nao custa nada."""
    return bool(inf and inf.get("desatualizado") and not inf.get("sessoes_vivas"))


def garantir(atualizar=True):
    """(endpoint, novo). Reaproveita o daemon vivo; sobe um se nao ha."""
    ep = descobrir()
    if ep and atualizar and precisa_trocar(info(ep)):
        parar(ep)
        ep = None
    if ep:
        return ep, False
    return iniciar()


def parar(ep, espera=8):
    """Parar de proposito: pede pela API, espera morrer, mata se nao morrer."""
    pid, criado = ep.get("pid"), ep.get("criado_em")
    try:
        _get(ep, "/api/daemon/parar", timeout=6, metodo="POST")
    except Exception:                                       # noqa: BLE001
        pass
    limite = time.time() + espera
    while time.time() < limite and hora_criacao(pid) == criado:
        time.sleep(0.1)
    if hora_criacao(pid) == criado:
        matar(pid)
        time.sleep(0.3)
    apagar_endpoint(so_se_pid=pid)
    return hora_criacao(pid) != criado


def avisar_fechou(ep):
    """A janela fechou: manda gravar as telas agora. Best effort."""
    try:
        _get(ep, "/api/daemon/flush", timeout=3, metodo="POST")
        return True
    except Exception:                                       # noqa: BLE001
        return False


# --------------------------------------------------------- o proprio daemon

def _log_para_arquivo():
    """O daemon nasce com stdout no DEVNULL. Tudo vai para daemon.log, ao lado do canvas.json."""
    os.makedirs(pasta(), exist_ok=True)
    f = open(caminho_log(), "a", encoding="utf-8", buffering=1)
    sys.stdout = sys.stderr = f
    print("\n=== %s  pid %d  daemon" % (time.strftime("%d-%m-%Y %H:%M:%S"), os.getpid()))


def _travar():
    """Um daemon por pasta. O lock e do PROCESSO: cai junto com ele."""
    os.makedirs(pasta(), exist_ok=True)
    fd = os.open(caminho_lock(), os.O_CREAT | os.O_RDWR, 0o600)
    try:
        if os.name == "nt":
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return None
    return fd


def esconder_consoles():
    """O daemon roda sem console (pythonw): no Windows, cada git/gh/wsl/cmd que ele chama abria uma
    janela preta que piscava a cada chamada. Toda chamada sem flags proprias passa a
    sair com CREATE_NO_WINDOW; quem ja pede flags (ex.: _DESGRUDADO) fica como esta."""
    if os.name != "nt" or getattr(subprocess.Popen, "_sem_janela", False):
        return
    original = subprocess.Popen.__init__

    def __init__(self, *a, **k):
        if not k.get("creationflags"):
            k["creationflags"] = subprocess.CREATE_NO_WINDOW
        original(self, *a, **k)

    subprocess.Popen.__init__ = __init__
    subprocess.Popen._sem_janela = True


def main():
    esconder_consoles()
    _log_para_arquivo()
    fd = _travar()
    if fd is None:
        print("ja existe um daemon vivo nesta pasta — saindo")
        return 3

    import uvicorn
    import server

    porta = server.porta_livre()
    # timeout_graceful_shutdown: com a janela aberta ha WebSockets vivos, e sem
    # teto o uvicorn esperava por eles para sempre — o daemon so morria pelo
    # os._exit de 4s, sem passar pelo finally (daemon.json ficava para tras).
    cfg = uvicorn.Config(server.app, host="127.0.0.1", port=porta,
                         log_level="warning", ws_ping_interval=None,
                         timeout_graceful_shutdown=2)
    srv = uvicorn.Server(cfg)
    meu_pid = os.getpid()

    def sair_na_marra():
        # Ultimo recurso: limpa o que o finally limparia e sai.
        apagar_endpoint(so_se_pid=meu_pid)
        os._exit(0)

    def pedir_parada():
        srv.should_exit = True
        threading.Timer(4.0, sair_na_marra).start()

    server.PEDIR_PARADA = pedir_parada

    # Hook de status do Claude Code (ideia 2 do Orca): garante que o
    # settings.json aponta para o hook_status.py desta pasta. Idempotente;
    # em teste vai para o settings isolado (CW_SETTINGS). Falhar aqui nao
    # derruba o daemon — so perde o status por hook.
    try:
        import hooks
        r = hooks.instalar()
        print("hook de status: %s em %s" % ("instalado/atualizado" if r["alterado"] else "ja em dia", r["caminho"]))
        rp = hooks.instalar_plugin_opencode()
        print("plugin do OpenCode: %s" % ("instalado/atualizado em %s" % rp["caminho"] if rp.get("alterado")
                                          else ("ja em dia" if rp.get("instalado") else rp.get("motivo"))))
    except Exception as exc:                                # noqa: BLE001
        print("hook de status NAO instalado: %s: %s" % (type(exc).__name__, exc))

    endpoint = {"pid": meu_pid, "porta": porta, "token": server.TOKEN,
                "criado_em": hora_criacao(meu_pid),
                "pai": os.getppid(),   # no Windows o python do .venv e um redirecionador: o Popen ve o pid dele
                "iniciado_em": server.INICIADO_EM, "codigo": server.CODIGO_RODANDO}
    gravar_endpoint(endpoint)

    def manter_endpoint():
        # Se alguem apagar (ou trocar) o daemon.json com este daemon vivo, o
        # launcher nao acharia o servidor e um clone sairia pelo lock: o app
        # ficaria sem servidor ate este processo morrer. Regrava a cada 2s.
        while not srv.should_exit:
            time.sleep(2)
            ep = ler_endpoint()
            if not ep or ep.get("pid") != meu_pid:
                try:
                    gravar_endpoint(endpoint)
                except OSError:
                    pass

    threading.Thread(target=manter_endpoint, daemon=True).start()

    print("porta %d  codigo %s  ctrl_c %s" % (porta, server.CODIGO_RODANDO, server.CTRL_C_OK))
    try:
        srv.run()
    finally:
        server.encerrar_tudo()
        apagar_endpoint(so_se_pid=meu_pid)
        try:
            os.close(fd)
        except OSError:
            pass
        print("%s  daemon encerrado" % time.strftime("%d-%m-%Y %H:%M:%S"))
    return 0


if __name__ == "__main__":
    try:
        codigo = main()
    except Exception:                                       # noqa: BLE001
        import traceback
        traceback.print_exc()
        codigo = 1
    raise SystemExit(codigo)
