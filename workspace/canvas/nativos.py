"""nativos.py — o lado WSL da conversa com as janelas NATIVAS do Windows.

O que o canvas chama de "terminal nativo" e uma janela de verdade do Windows Terminal
(`wt.exe`), aberta no perfil que o Everson ja tem la (PowerShell, Prompt de comando,
Ubuntu-24.04, kali-linux...). Nada e renderizado na pagina: quem desenha o terminal e o
proprio Windows Terminal.

Este modulo e a ponte: chama `agente_windows.py` (que roda no Windows, no Python dele) como
um COMANDO por acao — sem servico, sem porta escutando, sem token novo (ver a decisao no
cabecalho do agente). O que sai daqui e SEMPRE parametro validado: nome de um perfil que
existe, um token de CLI e um diretorio. Linha de comando livre nunca atravessa.

`CW_AGENTE` no ambiente troca o comando chamado (os gates apontam para um agente FALSO em
Python, e assim o ciclo inteiro roda no WSL sem depender de janela nenhuma).
"""

import glob
import json
import os
import shlex
import shutil
import subprocess

AQUI = os.path.dirname(os.path.abspath(__file__))
AGENTE = os.path.join(AQUI, "agente_windows.py")

TIMEOUT = 25            # acao de controle (estado, focar, fechar, posicionar)
TIMEOUT_ABRIR = 45      # abrir espera a janela nascer (o agente espera ate 12s)

_CACHE_PERFIS = {"quando": 0.0, "dados": None}


# ------------------------------------------------------------- onde esta o agente

def em_wsl():
    try:
        with open("/proc/version", encoding="utf-8", errors="replace") as f:
            texto = f.read().lower()
        return "microsoft" in texto or "wsl" in texto
    except OSError:
        return False


def _caminho_unc(caminho):
    """`/home/everson/x` -> `\\\\wsl.localhost\\Ubuntu-24.04\\home\\everson\\x` (Python do
    Windows nao sabe ler caminho do Linux; o script mora DENTRO do repo, no WSL)."""
    distro = os.environ.get("WSL_DISTRO_NAME") or "Ubuntu-24.04"
    return "\\\\wsl.localhost\\%s%s" % (distro, caminho.replace("/", "\\"))


def _python_do_windows():
    """O python.exe que roda no Windows: PATH do interop, o launcher `py`, ou os
    caminhos onde ele costuma estar instalado (varridos via /mnt/c)."""
    for exe in ("python.exe", "python3.exe"):
        achado = shutil.which(exe)
        if achado:
            return [achado]
    if shutil.which("py.exe"):
        return ["py.exe", "-3"]
    padroes = [
        "/mnt/c/Users/*/AppData/Local/Python/bin/python.exe",
        "/mnt/c/Users/*/AppData/Local/Python/pythoncore-*/python.exe",
        "/mnt/c/Users/*/AppData/Local/Programs/Python/Python3*/python.exe",
    ]
    for padrao in padroes:
        for achado in sorted(glob.glob(padrao), reverse=True):
            return [achado]
    return None


def comando(extra=None):
    """O comando do agente, como LISTA. `extra`: os argumentos da acao."""
    fixo = os.environ.get("CW_AGENTE")
    if fixo:
        base = shlex.split(fixo)
    else:
        python = _python_do_windows()
        if not python:
            return None
        base = python + [_caminho_unc(AGENTE)]
    return base + list(extra or [])


def _ambiente():
    """Interop disponivel para o processo filho. Um daemon que nasceu de uma sessao
    normal ja tem `WSL_INTEROP`; um daemon de systemd/cron nao tem — e sem ele o
    `python.exe` nao roda. O socket do interop tem um por sessao, em /run/WSL."""
    env = dict(os.environ)
    if env.get("WSL_INTEROP"):
        return env
    try:
        for nome in sorted(os.listdir("/run/WSL")):
            if nome.endswith("_interop"):
                env["WSL_INTEROP"] = os.path.join("/run/WSL", nome)
                break
    except OSError:
        pass
    return env


def disponivel():
    """(ok, motivo). Motivo em portugues: vai direto para o card/paleta."""
    if os.environ.get("CW_AGENTE"):
        return True, None
    if not em_wsl():
        return False, "os terminais nativos precisam do canvas rodando no WSL"
    if not _python_do_windows():
        return False, "nao achei um Python instalado no Windows (o agente nativo roda nele)"
    return True, None


# ------------------------------------------------------------------- chamada

def _chamar(extra, timeout=TIMEOUT):
    """Uma acao do agente -> dict. Nunca levanta: devolve {ok: false, erro}."""
    if os.environ.get("CW_AGENTE"):
        ok, motivo = True, None
    else:
        ok, motivo = disponivel()
    if not ok:
        return {"ok": False, "erro": motivo}
    argv = comando(extra)
    if not argv:
        return {"ok": False, "erro": "nao consegui montar o comando do agente nativo"}
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout,
                           encoding="utf-8", errors="replace", env=_ambiente())
    except subprocess.TimeoutExpired:
        return {"ok": False, "erro": "o agente nativo nao respondeu em %ss" % timeout}
    except OSError as exc:
        return {"ok": False, "erro": "nao consegui chamar o agente nativo: %s" % exc}
    linha = ""
    for l in (r.stdout or "").splitlines():
        if l.strip().startswith("{"):
            linha = l.strip()
    if not linha:
        detalhe = ((r.stderr or "") + (r.stdout or "")).strip().splitlines()
        return {"ok": False, "erro": "o agente nativo nao devolveu nada%s" %
                (": " + detalhe[-1][:200] if detalhe else "")}
    try:
        d = json.loads(linha)
    except ValueError:
        return {"ok": False, "erro": "resposta ilegivel do agente nativo"}
    return d if isinstance(d, dict) else {"ok": False, "erro": "resposta inesperada do agente nativo"}


# -------------------------------------------------------------------- acoes

def perfis(forcar=False):
    """Os perfis do Windows Terminal dele. Cache curto: a paleta abre varias vezes."""
    import time
    if not forcar and _CACHE_PERFIS["dados"] and time.time() - _CACHE_PERFIS["quando"] < 60:
        return _CACHE_PERFIS["dados"]
    d = _chamar(["perfis"], timeout=30)
    if d.get("ok"):
        _CACHE_PERFIS.update(quando=time.time(), dados=d)
    return d


def perfil_por_nome(nome, forcar=False):
    d = perfis(forcar=forcar)
    if not d.get("ok"):
        return None
    alvo = (nome or "").strip().lower()
    for p in d.get("perfis", []):
        if (p.get("nome") or "").lower() == alvo:
            return p
    return None


def abrir(janela, perfil, dir_alvo="", cli="", titulo=""):
    """Abre a janela no perfil. `janela`: o nome (`wt -w <nome>`) — e a identidade do card."""
    p = perfil_por_nome(perfil)
    if not p:
        d = perfis()
        if not d.get("ok"):
            return {"ok": False, "erro": d.get("erro") or "agente nativo indisponivel"}
        return {"ok": False, "erro": "o Windows Terminal nao tem o perfil %r" % perfil}
    if cli and not p.get("aceita_cli"):
        return {"ok": False, "erro": "o perfil %s so abre a janela (nao roda CLI por dentro)" % perfil}
    extra = ["abrir", "--perfil", p["nome"], "--janela", janela]
    if titulo:
        extra += ["--titulo", titulo]
    if dir_alvo:
        extra += ["--dir", dir_alvo]
    if cli:
        extra += ["--cli", cli]
    return _chamar(extra, timeout=TIMEOUT_ABRIR)


def estado(hwnds):
    """{hwnd(str): {viva, titulo}} de varias janelas numa chamada so."""
    validos = [str(int(h)) for h in hwnds if h]
    if not validos:
        return {"ok": True, "janelas": {}}
    extra = ["estado"]
    for h in validos:
        extra += ["--hwnd", h]
    return _chamar(extra)


def focar(hwnd):
    return _chamar(["focar", "--hwnd", str(int(hwnd))])


def fechar(hwnds):
    validos = [str(int(h)) for h in hwnds if h]
    if not validos:
        return {"ok": True, "janelas": {}}
    extra = ["fechar"]
    for h in validos:
        extra += ["--hwnd", h]
    return _chamar(extra, timeout=TIMEOUT * 2)


def posicionar(hwnd, x, y, w, h):
    return _chamar(["posicionar", "--hwnd", str(int(hwnd)), "--x", str(int(x)), "--y", str(int(y)),
                    "--w", str(int(w)), "--h", str(int(h))])


# ------------------------------------------------------------------- caminhos

_CASA = {}


def casa_do_windows():
    """A pasta do usuario no Windows (`%USERPROFILE%`) como caminho do WSL: `/mnt/c/Users/Everson`.
    None fora do WSL ou se o interop nao responder. Uma chamada so por processo."""
    if "v" not in _CASA:
        _CASA["v"] = None
        if em_wsl():
            try:
                r = subprocess.run(["cmd.exe", "/c", "echo %USERPROFILE%"], capture_output=True, text=True,
                                   timeout=10, env=_ambiente(), cwd="/mnt/c")
                c = _caminho_do_linux(r.stdout.strip())
                _CASA["v"] = c if c and os.path.isdir(c) else None
            except (OSError, subprocess.SubprocessError):
                pass
    return _CASA["v"]


def _caminho_do_linux(caminho):
    """C:\\Users\\x -> /mnt/c/Users/x (o inverso de caminho_do_windows)."""
    if len(caminho) < 3 or caminho[1:3] != ":\\" or not caminho[0].isalpha():
        return ""
    return "/mnt/%s/%s" % (caminho[0].lower(), caminho[3:].replace("\\", "/"))


def dir_para(perfil, caminho):
    """O diretorio que vai para a janela, no idioma do perfil:
    perfil do Windows pede caminho do Windows (`C:\\...`); perfil do WSL pede caminho do Linux."""
    caminho = (caminho or "").strip()
    if not caminho:
        return ""
    if (perfil or {}).get("tipo") == "wsl":
        return caminho if caminho.startswith("/") else ""
    return caminho_do_windows(caminho)


def caminho_do_windows(caminho):
    """/mnt/c/Users/x -> C:\\Users\\x. O que nao for do Windows (ou nao existir) volta ""."""
    if not caminho.startswith("/mnt/") or len(caminho) < 7:
        return ""
    letra, resto = caminho[5], caminho[6:]
    if not resto.startswith("/") or not letra.isalpha():
        return ""
    return "%s:%s" % (letra.upper(), resto.replace("/", "\\"))