"""
hosts_cli.py
Gestao dos servidores SSH pela linha de comando (Linux). Substitui a janela
HOSTS/VPS do Tkinter, que saiu com o Manager antigo. Usa so o ssh_hosts.py.

    python3 workspace/hosts_cli.py lista
    python3 workspace/hosts_cli.py novo <apelido> <hostname> [--user root] [--porta 22]
                                        [--chave ~/.ssh/id_ed25519] [--pasta /srv/app]
    python3 workspace/hosts_cli.py chave [--chave ~/.ssh/id_ed25519]
    python3 workspace/hosts_cli.py instalar <apelido>     pede a senha UMA vez (getpass)
    python3 workspace/hosts_cli.py testar [<apelido>]
    python3 workspace/hosts_cli.py sincronizar            reescreve so o bloco do ~/.ssh/config
    python3 workspace/hosts_cli.py windows                espelha config e chaves no Windows (quando no WSL)
    python3 workspace/hosts_cli.py importar [arquivo]     ~/.ssh/config ou export do Termius
    python3 workspace/hosts_cli.py remover <apelido>
    python3 workspace/hosts_cli.py acesso                   cria ou troca a senha ou PIN da tela web (getpass)
    python3 workspace/hosts_cli.py abrir                    garante o servidor de fundo e abre a tela no navegador
    python3 workspace/hosts_cli.py parar                     derruba o servidor de fundo (o do atalho)
    python3 workspace/hosts_cli.py web                    tela no navegador (aqui, no console: Ctrl+C encerra)
    python3 workspace/hosts_cli.py menu                   menu no terminal

A senha nunca vai por argumento nem e gravada. A chave privada nunca e lida
nem impressa; so a publica vai para o servidor.
"""

import argparse
import getpass
import os
import sys

import ssh_hosts


def _achar(data, nome):
    for h in data["hosts"]:
        if nome in (h["id"], h["alias"], h["label"]):
            return h
    sys.exit("servidor nao encontrado: %s" % nome)


def cmd_lista(args, data):
    if not data["hosts"]:
        print("nenhum servidor cadastrado")
    for h in data["hosts"]:
        print("%-20s %-28s porta %-5d chave %-3s %s" % (
            h["alias"], ssh_hosts.ssh_target(h), h["port"],
            "ok" if h["key_installed"] else "nao", h["remote_path"]))


def cmd_novo(args, data):
    if any(h["alias"] == ssh_hosts.slug(args.apelido) for h in data["hosts"]):
        sys.exit("ja existe um servidor com o apelido %s" % args.apelido)
    h = ssh_hosts.upsert(data, {
        "id": ssh_hosts.new_id(data, args.apelido), "label": args.apelido,
        "alias": ssh_hosts.slug(args.apelido), "hostname": args.hostname,
        "user": args.user, "port": args.porta, "key": args.chave or "",
        "remote_path": args.pasta or ""})
    ssh_hosts.save_hosts(data)
    print("cadastrado: %s (%s)" % (h["alias"], ssh_hosts.ssh_target(h)))


def cmd_chave(args, data):
    caminho, criada = ssh_hosts.ensure_key(args.chave or data["default_key"])
    print("chave %s: %s" % ("criada" if criada else "ja existia", caminho))
    print(ssh_hosts.read_pub(caminho))


def cmd_instalar(args, data):
    h = _achar(data, args.apelido)
    senha = getpass.getpass("senha de %s: " % ssh_hosts.ssh_target(h))
    caminho, criada = ssh_hosts.install_key(h, senha, ssh_hosts.key_for(data, h))
    h["key_installed"] = True
    ssh_hosts.save_hosts(data)
    ssh_hosts.sync_ssh_config(data)
    print("chave %s instalada (%s); ~/.ssh/config atualizado"
          % ("nova" if criada else "existente", caminho))


def cmd_testar(args, data):
    alvos = [_achar(data, args.apelido)] if args.apelido else data["hosts"]
    falhou = False
    for h in alvos:
        ok, msg = ssh_hosts.test_connection(h, ssh_hosts.key_for(data, h))
        falhou |= not ok
        print("%s %s: %s" % ("ok  " if ok else "FALHA", h["alias"],
                             msg.replace("\n", " | ")))
    sys.exit(1 if falhou else 0)


def cmd_sincronizar(args, data):
    print("atualizado:", ssh_hosts.sync_ssh_config(data))


def cmd_importar(args, data):
    novos = (ssh_hosts.import_file(data, os.path.expanduser(args.arquivo))
             if args.arquivo else ssh_hosts.import_ssh_config(data))
    for h in novos:
        ssh_hosts.upsert(data, h)
    ssh_hosts.save_hosts(data)
    print("%d servidor(es) importado(s)" % len(novos))


def cmd_acesso(args, data):
    import hosts_acesso
    senha = getpass.getpass("senha (%d caracteres) ou PIN (%d+ digitos): " % (hosts_acesso.SENHA_MIN, hosts_acesso.PIN_MIN))
    if senha != getpass.getpass("repita a senha: "):
        sys.exit("as senhas nao conferem")
    try:
        hosts_acesso.criar(senha)
    except ValueError as exc:
        sys.exit(str(exc))
    print("acesso gravado em %s (so o hash da senha)" % hosts_acesso.caminho())


def cmd_web(args, data):
    import hosts_web
    hosts_web.servir(abrir=not getattr(args, "sem_navegador", False))


def cmd_abrir(args, data):
    """O que o atalho da Area de Trabalho chama: servidor de fundo (reusa o que
    ja esta de pe) e a tela aberta no navegador. Nao precisa de console aberto."""
    import hosts_web
    porta, novo = hosts_web.garantir()
    url = "http://127.0.0.1:%d/" % porta
    if not getattr(args, "sem_navegador", False):
        hosts_web._abrir(url)
    print("Servidores SSH: %s\n(%s; login com a senha ou PIN)" % (url, "novo" if novo else "ja estava de pe"))


def cmd_parar(args, data):
    import hosts_web
    ep = hosts_web.descobrir()
    if not ep:
        print("nenhum servidor de fundo vivo")
        return
    ok = hosts_web.parar(ep)
    print("servidor pid %d %s" % (ep["pid"], "parado" if ok else "NAO morreu"))


def cmd_windows(args, data):
    r = ssh_hosts.sincronizar_windows(data)
    if not r:
        print("Windows nao encontrado (sem /mnt/c/Users/*/.ssh)")
        return
    print("config do Windows atualizado: %s" % r["config"])
    if r["chaves_copiadas"]:
        print("chaves copiadas/atualizadas: %s" % ", ".join(r["chaves_copiadas"]))
    else:
        print("chaves: nada a copiar (ja iguais)")


def cmd_remover(args, data):
    h = _achar(data, args.apelido)
    ssh_hosts.remove(data, h["id"])
    ssh_hosts.save_hosts(data)
    ssh_hosts.sync_ssh_config(data)
    print("removido: %s (a chave no servidor nao foi tocada)" % h["alias"])


def menu():
    """Sem argumentos: menu de numeros, para uso diario no terminal."""
    acoes = [("Listar", ["lista"]), ("Cadastrar", None), ("Gerar chave", ["chave"]),
             ("Instalar chave", "h"), ("Testar conexao", "t"),
             ("Sincronizar o config do ssh", ["sincronizar"]),
             ("Sincronizar com o Windows", ["windows"]),
             ("Importar", ["importar"]), ("Remover", "h"), ("Conectar (ssh)", "ssh"),
             ("Abrir no navegador", ["abrir"]),
             ("Parar o servidor do navegador", ["parar"])]
    while True:
        print("\n== Servidores SSH ==")
        for i, (nome, _) in enumerate(acoes, 1):
            print(" %d) %s" % (i, nome))
        op = input("opcao (enter sai): ").strip()
        if not op:
            return
        if not op.isdigit() or not 1 <= int(op) <= len(acoes):
            print("opcao invalida")
            continue
        nome, acao = acoes[int(op) - 1]
        try:
            if nome == "Cadastrar":
                a = input("apelido: ").strip()
                h = input("hostname/ip: ").strip()
                u = input("usuario [root]: ").strip() or "root"
                po = input("porta [22]: ").strip() or "22"
                main(["novo", a, h, "--user", u, "--porta", po])
                continue
            if isinstance(acao, list):
                main(acao)
                continue
            data = ssh_hosts.load_hosts()
            for i, h in enumerate(data["hosts"], 1):
                print(" %d) %s  %s" % (i, h["alias"], ssh_hosts.ssh_target(h)))
            esc = input("numero (enter volta): ").strip()
            if not esc.isdigit() or not 1 <= int(esc) <= len(data["hosts"]):
                continue
            ap = data["hosts"][int(esc) - 1]["alias"]
            if acao == "ssh":
                os.system("ssh " + ap)
            elif acao == "t":
                main(["testar", ap])
            else:
                main(["instalar" if nome == "Instalar chave" else "remover", ap])
        except SystemExit as exc:
            if exc.code not in (0, None):
                print(exc.code if isinstance(exc.code, str) else "falhou")


def main(argv=None):
    if argv is None and len(sys.argv) == 1:
        return menu()
    p = argparse.ArgumentParser(description="Servidores SSH do Claude Workspace")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("lista")
    n = sub.add_parser("novo")
    n.add_argument("apelido")
    n.add_argument("hostname")
    n.add_argument("--user", default="root")
    n.add_argument("--porta", type=int, default=22)
    n.add_argument("--chave")
    n.add_argument("--pasta")
    c = sub.add_parser("chave")
    c.add_argument("--chave")
    sub.add_parser("instalar").add_argument("apelido")
    sub.add_parser("testar").add_argument("apelido", nargs="?")
    sub.add_parser("sincronizar")
    sub.add_parser("windows")
    sub.add_parser("importar").add_argument("arquivo", nargs="?")
    sub.add_parser("remover").add_argument("apelido")
    sub.add_parser("acesso")
    wsub = sub.add_parser("web")
    wsub.add_argument("--sem-navegador", action="store_true")
    asub = sub.add_parser("abrir")
    asub.add_argument("--sem-navegador", action="store_true")
    sub.add_parser("parar")
    sub.add_parser("menu")
    args = p.parse_args(argv)
    if args.cmd == "menu":
        return menu()
    try:
        globals()["cmd_" + args.cmd](args, ssh_hosts.load_hosts())
    except RuntimeError as exc:           # paramiko ausente, servidor recusou
        sys.exit(str(exc))


if __name__ == "__main__":
    main()
