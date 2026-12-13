"""agente_windows.py — o lado Windows do canvas: abre e controla as JANELAS NATIVAS.

Roda no Windows (Python padrao, sem dependencia nenhuma: `ctypes` + `subprocess`) e e
chamado pelo daemon do canvas (que vive no WSL) como um COMANDO, uma vez por acao:

    python agente_windows.py perfis                       # os perfis do Windows Terminal
    python agente_windows.py abrir --perfil "Ubuntu-24.04" --janela cw-t-1a2b3c --dir /home/everson/projetos/ROKU --cli opencode
    python agente_windows.py estado --hwnd 1234 [--hwnd 5678]
    python agente_windows.py focar --hwnd 1234
    python agente_windows.py fechar --hwnd 1234
    python agente_windows.py posicionar --hwnd 1234 --x 300 --y 200 --w 900 --h 520
    python agente_windows.py ping

Por que um comando e nao um servico: comando nao escuta porta nenhuma. A decisao do canvas
e que nada no Windows fica ouvindo (`server.py` so escuta em 127.0.0.1 no WSL) — assim nao ha
superficie nova para atacar, token novo para guardar nem processo para morrer sozinho.

O que ele aceita e DELIBERADAMENTE estreito: nome de um perfil que EXISTE no Windows Terminal
dele, um token de CLI (letra/numero/.-_, nunca uma linha de comando) e um diretorio. Nao existe
"rode este comando": o comando de dentro da janela e montado AQUI, a partir do tipo do perfil
(pwsh, powershell, cmd, distro do WSL). Ver docs/SEGURANCA.md.

Falha sempre como JSON em stdout e codigo de saida 1 — o daemon mostra o erro no card.
"""

import argparse
import ctypes
import ctypes.wintypes as w
import glob
import json
import os
import re
import subprocess
import sys
import time

user32 = ctypes.windll.user32

# Classe das janelas do Windows Terminal (todas as janelas dele, de todos os perfis).
CLASSE_WT = "CASCADIA_HOSTING_WINDOW_CLASS"

# Nome da janela (`wt -w <nome>`) e token de CLI: so isto entra na linha de comando.
RE_NOME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,40}$")
RE_CLI = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,40}$")

PERFIS_PADRAO_WT = [                      # WT sem settings.json (ou sem WT): o minimo que existe
    {"nome": "PowerShell", "tipo": "pwsh"},
    {"nome": "Windows PowerShell", "tipo": "powershell"},
    {"nome": "Prompt de comando", "tipo": "cmd"},
]


def saida(dados, codigo=0):
    sys.stdout.write(json.dumps(dados, ensure_ascii=True))
    sys.stdout.write("\n")
    sys.stdout.flush()
    raise SystemExit(codigo)


def erro(mensagem):
    saida({"ok": False, "erro": mensagem}, 1)


# ------------------------------------------------------------- janelas (Win32)

def titulo_de(hwnd):
    n = user32.GetWindowTextLengthW(hwnd)
    buf = ctypes.create_unicode_buffer(n + 1)
    user32.GetWindowTextW(hwnd, buf, n + 1)
    return buf.value


def classe_de(hwnd):
    buf = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(hwnd, buf, 256)
    return buf.value


def pid_de(hwnd):
    pid = w.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return int(pid.value)


def janelas_visiveis():
    """[(hwnd, titulo, classe, pid)] de todas as janelas visiveis."""
    achadas = []

    def cb(hwnd, _):
        if user32.IsWindowVisible(hwnd):
            achadas.append((int(hwnd), titulo_de(hwnd), classe_de(hwnd), pid_de(hwnd)))
        return True

    user32.EnumWindows(ctypes.WINFUNCTYPE(ctypes.c_bool, w.HWND, w.LPARAM)(cb), 0)
    return achadas


def janelas_wt():
    return [j for j in janelas_visiveis() if j[2] == CLASSE_WT]


def vivo(hwnd):
    try:
        return bool(user32.IsWindow(int(hwnd)))
    except (TypeError, ValueError):
        return False


# ------------------------------------------------------------------- perfis

def _settings_do_wt():
    """O settings.json do Windows Terminal que estiver instalado (Store, Preview ou portatil)."""
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~/AppData/Local")
    candidatos = [
        os.path.join(base, "Packages", "Microsoft.WindowsTerminal_8wekyb3d8bbwe", "LocalState", "settings.json"),
        os.path.join(base, "Packages", "Microsoft.WindowsTerminalPreview_8wekyb3d8bbwe", "LocalState", "settings.json"),
        os.path.join(base, "Microsoft", "Windows Terminal", "settings.json"),
    ]
    for c in candidatos:
        if os.path.isfile(c):
            return c
    return None


def _distros_wsl():
    """Nomes das distros instaladas (`wsl -l -q`); [] se o WSL nao responder."""
    try:
        r = subprocess.run(["wsl.exe", "-l", "-q"], capture_output=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        return []
    # A saida do wsl.exe vem em UTF-16LE (console do Windows), com \r e linhas vazias.
    texto = (r.stdout or b"").decode("utf-16-le", "replace") if b"\x00" in (r.stdout or b"") \
        else (r.stdout or b"").decode("utf-8", "replace")
    return [l.strip().strip("\x00") for l in texto.splitlines() if l.strip().strip("\x00")]


def _tipo_do_perfil(p):
    """Que terminal este perfil e — e daí sai como a CLI entra dentro dele."""
    fonte = (p.get("source") or "")
    cmd = (p.get("commandline") or "").lower()
    if fonte in ("Microsoft.WSL", "Windows.Terminal.Wsl") or fonte.lower().startswith("canonical"):
        return "wsl"
    if fonte == "Windows.Terminal.PowershellCore":
        return "pwsh"
    if "cmd.exe" in cmd:
        return "cmd"
    if "powershell.exe" in cmd:
        return "powershell"
    if fonte == "Windows.Terminal.VisualStudio":
        return "vs"
    if fonte == "Git":
        return "git"
    if fonte == "Windows.Terminal.Azure":
        return "azure"
    return "outro"


def perfis():
    """Os perfis do Windows Terminal dele — a MESMA lista do menu do "nova aba"."""
    caminho = _settings_do_wt()
    distros = _distros_wsl()
    lista, padrao, bruto = [], None, {}
    if caminho:
        try:
            with open(caminho, encoding="utf-8-sig") as f:
                bruto = json.load(f)
        except (OSError, ValueError):
            bruto = {}
    perfis_brutos = ((bruto.get("profiles") or {}).get("list") or []) if isinstance(bruto, dict) else []
    padrao = (bruto.get("defaultProfile") if isinstance(bruto, dict) else None)
    for p in perfis_brutos:
        if not isinstance(p, dict) or p.get("hidden"):
            continue
        nome = (p.get("name") or "").strip()
        if not nome:
            continue
        tipo = _tipo_do_perfil(p)
        distro = None
        if tipo == "wsl":
            distro = next((d for d in distros if d.lower() == nome.lower()), nome)
        lista.append({
            "nome": nome, "tipo": tipo, "distro": distro,
            "fonte": p.get("source") or None, "guid": str(p.get("guid") or "") or None,
            "padrao": bool(padrao and str(p.get("guid")) == str(padrao)),
            "aceita_cli": tipo in ("wsl", "pwsh", "powershell", "cmd"),
        })
    if not lista:
        for p in PERFIS_PADRAO_WT:
            lista.append({"nome": p["nome"], "tipo": p["tipo"], "distro": None, "fonte": None,
                          "guid": None, "padrao": False, "aceita_cli": True})
    return {
        "ok": True, "terminal": _versao_wt(), "settings": caminho, "distros": distros,
        "perfis": lista, "padrao_wt": padrao,
    }


def _versao_wt():
    try:
        for pacote in glob.glob(os.path.join(os.environ.get("PROGRAMFILES", r"C:\Program Files"),
                                             "WindowsApps", "Microsoft.WindowsTerminal_*")):
            return os.path.basename(pacote).replace("Microsoft.WindowsTerminal_", "").split("_")[0]
    except OSError:
        pass
    return None


# -------------------------------------------------------------------- abrir

def _wt_exe():
    from shutil import which
    return which("wt.exe") or which("wt")


def _argv_do_perfil(perfil, dir_alvo, cli):
    """A linha do `wt`. A CLI entra como argumento do shell DO PERFIL, nunca como shell."""
    argv = [_wt_exe(), "-w", perfil["janela"], "-p", perfil["nome"]]
    tipo = perfil["tipo"]
    if tipo == "wsl":
        dentro = ["wsl.exe", "-d", perfil["distro"] or perfil["nome"]]
        if dir_alvo:
            dentro += ["--cd", dir_alvo]
        if cli:
            # `-lic`: o shell DELE, com o rc dele — e o que faz a janela ser nativa de verdade.
            dentro += ["-e", "bash", "-lic", "exec %s" % cli]
        return argv + ["--"] + dentro
    if tipo in ("pwsh", "powershell"):
        shell = "pwsh.exe" if tipo == "pwsh" else "powershell.exe"
        if dir_alvo and os.path.isdir(dir_alvo):
            argv += ["-d", dir_alvo]
        argv += ["--", shell, "-NoLogo"]
        if cli:
            argv += ["-NoExit", "-Command", cli]
        return argv
    if tipo == "cmd":
        if dir_alvo and os.path.isdir(dir_alvo):
            argv += ["-d", dir_alvo]
        argv += ["--", "cmd.exe"]
        if cli:
            argv += ["/k", cli]
        return argv
    # Perfis de terceiros (VS, Git Bash, Azure): abre o perfil como ele e, sem CLI.
    if dir_alvo and os.path.isdir(dir_alvo):
        argv += ["-d", dir_alvo]
    return argv


def abrir(args):
    dados_perfis = perfis()
    perfil = next((p for p in dados_perfis["perfis"] if p["nome"].lower() == args.perfil.lower()), None)
    if not perfil:
        erro("perfil desconhecido no Windows Terminal: %r" % args.perfil)
    if not RE_NOME.match(args.janela or ""):
        erro("nome de janela invalido: %r" % args.janela)
    if args.cli and not RE_CLI.match(args.cli):
        erro("CLI invalida: %r (so letra, numero, ponto, hifen e _)" % args.cli)
    if args.cli and not perfil["aceita_cli"]:
        erro("o perfil %s nao aceita rodar uma CLI por dentro (so abrir a janela)" % perfil["nome"])
    if not _wt_exe():
        erro("nao achei o wt.exe (Windows Terminal) nesta maquina")

    perfil = dict(perfil, janela=args.janela)
    argv = _argv_do_perfil(perfil, args.dir, args.cli)
    antes = {h for h, _, _, _ in janelas_wt()}
    try:
        proc = subprocess.Popen(argv, close_fds=True,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError as exc:
        erro("nao consegui abrir a janela: %s" % exc)

    # A janela nova e a que NAO existia antes (todas as janelas do WT vivem no MESMO
    # processo: pid nao identifica uma janela). Espera ela aparecer.
    hwnd, limite = None, time.time() + 12
    while time.time() < limite:
        for h, tit, cls, pid in janelas_wt():
            if h not in antes:
                hwnd = h
                break
        if hwnd:
            break
        time.sleep(0.25)
    if hwnd and args.titulo:
        # Titulo de aba: ajuda o usuario a achar a janela antes de a CLI tomar o titulo.
        try:
            user32.SetWindowTextW(w.HWND(hwnd), args.titulo)
        except (OSError, ValueError):
            pass
    tema = {}
    for h, tit, cls, pid in janelas_wt():
        if h == hwnd:
            tema = {"titulo": tit, "classe": cls, "pid": pid}
    saida({"ok": True, "hwnd": hwnd, "pid": proc.pid, "perfil": perfil["nome"],
           "tipo": perfil["tipo"], "janela": args.janela, "viva": bool(hwnd), **tema})


# ---------------------------------------------------------------- controle

def _trazer_para_frente(hwnd):
    """Foco de janela: o Windows nega `SetForegroundWindow` para quem nao e o processo da
    frente, entao o truque classico e se ligar (AttachThreadInput) a thread da janela que
    esta na frente por um instante."""
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, 9)                     # SW_RESTORE
    frente = user32.GetForegroundWindow()
    tid_frente = user32.GetWindowThreadProcessId(frente, None) if frente else 0
    tid_eu = ctypes.windll.kernel32.GetCurrentThreadId()
    ligado = bool(tid_frente and tid_frente != tid_eu
                  and user32.AttachThreadInput(tid_frente, tid_eu, True))
    try:
        user32.BringWindowToTop(hwnd)
        return bool(user32.SetForegroundWindow(hwnd))
    finally:
        if ligado:
            user32.AttachThreadInput(tid_frente, tid_eu, False)


def focar(args):
    for hwnd in args.hwnd:
        if not vivo(hwnd):
            saida({"ok": False, "erro": "a janela %s nao existe mais" % hwnd, "hwnd": hwnd, "viva": False}, 1)
    hwnd = args.hwnd[0]
    saida({"ok": _trazer_para_frente(hwnd), "hwnd": hwnd, "viva": True, "titulo": titulo_de(hwnd)})


def fechar(args):
    WM_CLOSE = 0x0010
    resultado = {}
    for hwnd in args.hwnd:
        if not vivo(hwnd):
            resultado[str(hwnd)] = {"viva": False, "fechada": True}
            continue
        user32.PostMessageW(hwnd, WM_CLOSE, 0, 0)
        limite = time.time() + 6
        while time.time() < limite and vivo(hwnd):
            time.sleep(0.2)
        resultado[str(hwnd)] = {"viva": vivo(hwnd), "fechada": not vivo(hwnd)}
    saida({"ok": True, "janelas": resultado})


def posicionar(args):
    SWP_NOZORDER, SWP_NOACTIVATE = 0x0004, 0x0010
    if not vivo(args.hwnd):
        erro("a janela %s nao existe mais" % args.hwnd)
    ok = user32.SetWindowPos(w.HWND(args.hwnd), None, int(args.x), int(args.y),
                             int(args.w), int(args.h), SWP_NOZORDER | SWP_NOACTIVATE)
    rect = w.RECT()
    user32.GetWindowRect(w.HWND(args.hwnd), ctypes.byref(rect))
    saida({"ok": bool(ok), "hwnd": args.hwnd,
           "rect": {"x": rect.left, "y": rect.top, "w": rect.right - rect.left, "h": rect.bottom - rect.top}})


def estado(args):
    janelas = {}
    for hwnd in args.hwnd:
        v = vivo(hwnd)
        janelas[str(hwnd)] = {"viva": v, "titulo": titulo_de(hwnd) if v else None,
                              "classe": classe_de(hwnd) if v else None,
                              "pid": pid_de(hwnd) if v else None}
    saida({"ok": True, "janelas": janelas})


def ping(_args):
    saida({"ok": True, "versao": 1, "python": sys.version.split()[0],
           "wt": bool(_wt_exe()), "terminal": _versao_wt(), "distros": _distros_wsl()})


# --------------------------------------------------------------------- cli

def main(argv=None):
    ap = argparse.ArgumentParser(description="agente nativo do canvas (lado Windows)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("perfis")
    sub.add_parser("ping")

    p = sub.add_parser("abrir")
    p.add_argument("--perfil", required=True)
    p.add_argument("--janela", required=True)
    p.add_argument("--titulo", default="")
    p.add_argument("--dir", default="")
    p.add_argument("--cli", default="")
    p.set_defaults(fn=abrir)

    p = sub.add_parser("estado")
    p.add_argument("--hwnd", type=int, action="append", required=True)
    p.set_defaults(fn=estado)

    p = sub.add_parser("focar")
    p.add_argument("--hwnd", type=int, action="append", required=True)
    p.set_defaults(fn=focar)

    p = sub.add_parser("fechar")
    p.add_argument("--hwnd", type=int, action="append", required=True)
    p.set_defaults(fn=fechar)

    p = sub.add_parser("posicionar")
    p.add_argument("--hwnd", type=int, required=True)
    p.add_argument("--x", type=int, required=True)
    p.add_argument("--y", type=int, required=True)
    p.add_argument("--w", type=int, required=True)
    p.add_argument("--h", type=int, required=True)
    p.set_defaults(fn=posicionar)

    args = ap.parse_args(argv)
    if args.cmd == "perfis":
        saida(perfis())
    if args.cmd == "ping":
        ping(args)
    args.fn(args)


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    try:
        main()
    except SystemExit:
        raise
    except Exception as exc:                                # noqa: BLE001
        erro("%s: %s" % (type(exc).__name__, exc))