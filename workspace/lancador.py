"""
lancador.py
Launcher dos projetos no Linux/WSL: voce escolhe quais abrir e cada um vira um
painel do tmux, em grade, rodando o Claude Code (ou outra CLI). Substitui o
Claude Workspace Manager de Tkinter/Windows Terminal. So stdlib.

    lancador                  menu no terminal
    lancador lista            projetos achados
    lancador abrir <pasta>... abre esses projetos (nome da pasta) e entra no tmux
    lancador servidores       abre a tela de Servidores SSH no navegador
    lancador fechar           encerra a sessao do tmux

Rodar de novo com a sessao aberta ACRESCENTA paineis, sem fechar os que ja existem.
Config em <config>/launcher.json (criado na primeira execucao): "roots" (pasta e
profundidade), "extra_projects", "hidden", "ignore", "cli" (comando de cada painel)
e "sessao". O "cli" vem do seu arquivo: nao e entrada de terceiros.
Variavel LANCADOR_TMUX_SOCKET usa outro servidor tmux (testes).
"""

import argparse
import json
import os
import subprocess
import sys

import ssh_hosts

AQUI = os.path.dirname(os.path.abspath(__file__))
JANELA = "projetos"
MAX_PAINEIS = 12
FORTES = (".git", ".claude", "CLAUDE.md")        # marcador forte: o que faz uma pasta ser projeto

PADRAO = {
    "roots": [{"path": "~/projetos", "depth": 2}],
    "extra_projects": [],
    "hidden": [],
    "ignore": ["node_modules", ".venv", "venv", "__pycache__", "dist", "build", "vendor",
               "backup", "backups", "tmp", "temp", "logs", "coverage"],
    "cli": "claude",
    "sessao": "cw",
}


class Erro(Exception):
    pass


# ------------------------------------------------------------------ config

def caminho_config():
    return os.path.join(ssh_hosts.config_dir(), "launcher.json")


def carregar_config():
    cfg = json.loads(json.dumps(PADRAO))
    try:
        with open(caminho_config(), "r", encoding="utf-8") as f:
            cfg.update(json.load(f))
    except FileNotFoundError:
        with open(caminho_config(), "w", encoding="utf-8") as f:
            json.dump(PADRAO, f, indent=2, ensure_ascii=False)
    except (OSError, ValueError) as exc:
        raise Erro("launcher.json invalido (%s): %s" % (caminho_config(), exc))
    return cfg


# ------------------------------------------------------------------ projetos

def descobrir(cfg):
    """Pastas com .git, .claude ou CLAUDE.md sob as raizes, ate a profundidade."""
    ignorar = {i.lower() for i in cfg.get("ignore", [])}
    achados, vistos = [], set()

    def anda(base, nivel, limite):
        try:
            itens = sorted(os.scandir(base), key=lambda e: e.name.lower())
        except OSError:
            return
        for e in itens:
            try:
                if not e.is_dir(follow_symlinks=False):
                    continue
            except OSError:
                continue
            if e.name.startswith(".") or e.name.lower() in ignorar:
                continue
            p = os.path.normpath(e.path)
            if any(os.path.exists(os.path.join(p, m)) for m in FORTES) and p not in vistos:
                vistos.add(p)
                achados.append(p)
            if nivel < limite:
                anda(p, nivel + 1, limite)

    for raiz in cfg.get("roots", []):
        base = os.path.expanduser(raiz.get("path", ""))
        if os.path.isdir(base):
            anda(base, 1, int(raiz.get("depth", 2)))
    for extra in cfg.get("extra_projects", []):
        p = os.path.normpath(os.path.expanduser(extra))
        if os.path.isdir(p) and p not in vistos:
            vistos.add(p)
            achados.append(p)
    ocultos = {os.path.normpath(os.path.expanduser(h)) for h in cfg.get("hidden", [])}
    achados = [p for p in achados if p not in ocultos]
    return sorted(achados, key=lambda p: (os.path.dirname(p).lower(), os.path.basename(p).lower()))


def por_nome(projetos, nomes):
    """Resolve nomes de pasta (sem diferenciar maiusculas) para caminhos."""
    saida = []
    for nome in nomes:
        certos = [p for p in projetos if os.path.basename(p).lower() == nome.lower()]
        if not certos:
            raise Erro("projeto nao encontrado: %s" % nome)
        if len(certos) > 1:
            raise Erro("nome ambiguo (%s): %s" % (nome, ", ".join(certos)))
        saida.append(certos[0])
    return saida


def parse_selecao(texto, n):
    """'1 3 5-7', '1,3' ou 'todos' -> indices (0-based) sem repetir, na ordem."""
    texto = (texto or "").strip().lower()
    if texto in ("a", "todos", "tudo"):
        return list(range(n))
    indices = []
    for parte in texto.replace(",", " ").split():
        try:
            a, _, b = parte.partition("-")
            faixa = range(int(a), int(b or a) + 1)
        except ValueError:
            raise Erro("selecao invalida: %r" % parte)
        for i in faixa:
            if not 1 <= i <= n:
                raise Erro("numero fora da lista: %d" % i)
            if i - 1 not in indices:
                indices.append(i - 1)
    return indices


# ------------------------------------------------------------------ tmux

def _tmux_base():
    sock = os.environ.get("LANCADOR_TMUX_SOCKET")
    return ["tmux"] + (["-L", sock] if sock else [])


def _tmux(*args, check=True):
    r = subprocess.run(_tmux_base() + list(args), capture_output=True, text=True)
    if check and r.returncode != 0:
        raise Erro("tmux %s: %s" % (args[0], (r.stderr or r.stdout).strip() or "falhou"))
    return r


def _comando_painel(cli):
    return "%s; exec \"${SHELL:-bash}\"" % cli      # CLI sai e o painel vira shell, nao some


def montar(projetos, sessao, cli, sessao_existe, janela_existe):
    """Lista de argumentos do tmux (sem o 'tmux'). Pura: o teste confere sem executar."""
    alvo = "%s:%s" % (sessao, JANELA)
    cmd = _comando_painel(cli)
    comandos, primeiro = [], True
    for p in projetos:
        if primeiro and not sessao_existe:
            comandos.append(["new-session", "-d", "-s", sessao, "-n", JANELA, "-c", p, cmd])
        elif primeiro and not janela_existe:
            comandos.append(["new-window", "-t", sessao + ":", "-n", JANELA, "-c", p, cmd])
        else:
            comandos.append(["split-window", "-t", alvo, "-c", p, cmd])
        comandos.append(["select-layout", "-t", alvo, "tiled"])
        primeiro = False
    comandos += [
        ["set-option", "-w", "-t", alvo, "pane-border-status", "top"],
        ["set-option", "-w", "-t", alvo, "pane-border-format", " #{b:pane_current_path} "],
        ["set-option", "-t", sessao, "mouse", "on"],
    ]
    return comandos


def _sessao_existe(sessao):
    return _tmux("has-session", "-t", sessao, check=False).returncode == 0


def _janela_existe(sessao):
    r = _tmux("list-windows", "-t", sessao, "-F", "#W", check=False)
    return JANELA in r.stdout.split()


def abrir(projetos, cfg, entrar=True):
    if not projetos:
        raise Erro("nenhum projeto escolhido")
    if len(projetos) > MAX_PAINEIS:
        raise Erro("no maximo %d paineis por vez" % MAX_PAINEIS)
    if not any(os.access(os.path.join(d, "tmux"), os.X_OK) for d in os.environ.get("PATH", "").split(":")):
        raise Erro("tmux nao instalado: sudo apt install tmux")
    sessao = cfg["sessao"]
    existe = _sessao_existe(sessao)
    for args in montar(projetos, sessao, cfg["cli"], existe, existe and _janela_existe(sessao)):
        _tmux(*args)
    if not entrar:
        return
    if os.environ.get("TMUX"):
        _tmux("switch-client", "-t", sessao)
    else:
        base = _tmux_base()
        os.execvp(base[0], base + ["attach", "-t", sessao])


def fechar(cfg):
    if not _sessao_existe(cfg["sessao"]):
        print("sessao %s nao esta aberta" % cfg["sessao"])
        return
    _tmux("kill-session", "-t", cfg["sessao"])
    print("sessao %s encerrada" % cfg["sessao"])


# ------------------------------------------------------------------ servidores SSH

def servidores():
    """Abre a tela de Servidores SSH. O servidor da tela e um processo proprio
    (hosts_web.garantir): reata no que ja esta de pe e sobe desgrudado se nao houver
    nenhum, entao fechar este menu nao derruba a tela aberta no navegador."""
    import hosts_web
    try:
        porta, novo = hosts_web.garantir()
    except RuntimeError as exc:
        raise Erro(str(exc))
    url = "http://127.0.0.1:%d/" % porta
    hosts_web._abrir(url)
    print("Servidores SSH: %s (%s; PIN no login)" % (url, "novo" if novo else "ja estava de pe"))


# ------------------------------------------------------------------ menu

def _listar(projetos):
    for i, p in enumerate(projetos, 1):
        print(" %2d) %-32s %s" % (i, os.path.basename(p), os.path.dirname(p).replace(os.path.expanduser("~"), "~")))


def menu(cfg):
    projetos = descobrir(cfg)
    while True:
        print("\n== Claude Workspace ==")
        _listar(projetos) if projetos else print(" (nenhum projeto achado; edite %s)" % caminho_config())
        print("\nnumeros (ex.: 1 3 5-7) | a = todos | s = servidores SSH | f = fechar sessao | q = sair")
        try:
            op = input("> ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        try:
            if op in ("", "q"):
                return
            if op == "s":
                servidores()
            elif op == "f":
                fechar(cfg)
            else:
                abrir([projetos[i] for i in parse_selecao(op, len(projetos))], cfg)
                return
        except Erro as exc:
            print("erro: %s" % exc)


def main(argv=None):
    p = argparse.ArgumentParser(description="Launcher dos projetos (tmux)")
    sub = p.add_subparsers(dest="cmd")
    sub.add_parser("lista")
    sub.add_parser("servidores")
    sub.add_parser("fechar")
    a = sub.add_parser("abrir")
    a.add_argument("pastas", nargs="+")
    a.add_argument("--sem-entrar", action="store_true", help="cria os paineis e nao anexa ao tmux")
    args = p.parse_args(argv)
    try:
        cfg = carregar_config()
        if args.cmd is None:
            return menu(cfg)
        if args.cmd == "lista":
            return _listar(descobrir(cfg))
        if args.cmd == "servidores":
            return servidores()
        if args.cmd == "fechar":
            return fechar(cfg)
        abrir(por_nome(descobrir(cfg), args.pastas), cfg, entrar=not args.sem_entrar)
    except Erro as exc:
        sys.exit("erro: %s" % exc)


if __name__ == "__main__":
    main()
