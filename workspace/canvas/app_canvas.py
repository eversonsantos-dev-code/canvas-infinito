"""
app_canvas.py — abre o Claude Workspace (canvas) no navegador.

    python app_canvas.py              # garante o daemon e abre a URL no navegador
    python app_canvas.py --servidor   # garante o daemon e so imprime a URL
    python app_canvas.py --parar      # para o daemon: mata TODOS os terminais

O servidor nao roda aqui: este comando CONECTA ao daemon (`daemon.py`), um processo proprio que
sobrevive a ele. Fechar a aba deixa todo terminal vivo; abrir de novo reata cada um onde estava.
So `--parar` (ou o botao "Encerrar tudo" da barra) derruba os processos.
"""

import argparse
import os
import shutil
import subprocess
import sys
import time
import webbrowser

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import core                                                 # noqa: E402
import daemon                                               # noqa: E402

LOG = os.path.join(os.path.dirname(core.ESTADO_PATH), "canvas.log")


def abrir_navegador(url):
    """Abre a URL no navegador do usuario: `xdg-open`/`wslview`, ou o do Windows se for WSL."""
    for exe in ("wslview", "xdg-open"):
        if shutil.which(exe):
            subprocess.Popen([exe, url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return True
    return webbrowser.open(url)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--servidor", action="store_true",
                    help="garante o daemon e imprime a URL (sem abrir o navegador)")
    ap.add_argument("--parar", action="store_true",
                    help="para o daemon (mata todos os terminais)")
    ap.add_argument("--apos", type=int, help=argparse.SUPPRESS)   # pid do daemon que esta saindo (atualizacao)
    args = ap.parse_args()

    if args.apos:
        limite = time.time() + 30
        while time.time() < limite and daemon.pid_vivo(args.apos):
            time.sleep(0.3)

    if args.parar:
        ep = daemon.descobrir()
        if not ep:
            print("nenhum daemon vivo")
            return 0
        ok = daemon.parar(ep)
        print("daemon pid %d %s" % (ep["pid"], "parado" if ok else "NAO morreu"))
        return 0 if ok else 1

    try:
        ep, novo = daemon.garantir()
    except RuntimeError as exc:
        print("daemon: %s" % exc, file=sys.stderr)
        return 1
    print("daemon pid %d porta %d (%s)" % (ep["pid"], ep["porta"], "novo" if novo else "reatado"))
    url = daemon.url_janela(ep)
    print(url, flush=True)
    if args.servidor:
        return 0

    inf = daemon.info(ep) or {}
    if inf.get("desatualizado"):
        print("aviso: o codigo em disco mudou e ha %s terminal(is) vivo(s) — o daemon "
              "antigo continua; 'Encerrar tudo' na barra troca" % inf.get("sessoes_vivas"))
    abrir_navegador(url)
    return 0


if __name__ == "__main__":
    try:
        codigo = main()
    except Exception:                                       # noqa: BLE001
        import traceback
        traceback.print_exc()
        codigo = 1
    raise SystemExit(codigo)
