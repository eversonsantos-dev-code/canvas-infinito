"""
autopiloto.py — roda uma lista de tarefas sem parar, em git worktree, trocando de sessao
quando o contexto enche.

    cd <projeto>
    python <canvas>/autopiloto.py TAREFAS.md                 # OpenCode (padrao)
    python <canvas>/autopiloto.py TAREFAS.md --cli claude    # Claude Code
    opcoes: --limite 0.7  --modelo a,b,c  --tier t2  --janela 262144  --nome minha-rodada

Fallback: --modelo aceita uma lista (a,b,c) e --tier tN usa a cadeia preferencial+fallback do
~/.config/opencode/llm-router.json. Se a tarefa falha num modelo (sem cota, fora do ar, sem rota),
a MESMA tarefa e repetida no proximo da lista, na mesma pasta e sessao.

TAREFAS.md: uma tarefa por linha no formato "- [ ] texto". Feita vira "- [x]", entao rodar de
novo continua de onde parou.

Como roda: cada tarefa vai para o CLI SEM interface (opencode run --auto / claude -p
--dangerously-skip-permissions), entao nada pede "continuar?". Todas as tarefas caem no MESMO
branch autopiloto/<nome>; o autopiloto commita depois de cada uma. Depois de cada tarefa ela mede o
contexto da sessao (tokens da ultima chamada ao modelo); passou de --limite da janela, a proxima
tarefa abre um worktree NOVO (mesmo branch, sessao limpa) e o cheio e removido. No fim: merge do
branch autopiloto/<nome> quando quiser (sem push).

Pasta SEM git (ex.: analise de engenharia reversa): roda no lugar, sem worktree e sem commit; ao encher o
contexto so abre sessao nova. A memoria entre sessoes e o que as tarefas gravam em arquivo.

O texto da tarefa vai pelo stdin, nunca na linha de comando: opencode/claude no Windows sao .CMD
e o cmd.exe interpretaria & | do texto.
"""

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time

TAREFA = re.compile(r"^(\s*[-*]\s+\[)( |x|X)(\]\s+)(\S.*?)\s*$")
NOME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,40}$")
JANELA_PADRAO = 128000   # sem modelo conhecido: janela pequena = troca cedo, nunca tarde


def ler_tarefas(caminho):
    """[(indice da linha, texto, feita)]"""
    with open(caminho, encoding="utf-8") as f:
        linhas = f.read().splitlines()
    out = []
    for i, l in enumerate(linhas):
        m = TAREFA.match(l)
        if m:
            out.append((i, m.group(4), m.group(2) != " "))
    return out


def marcar_feita(caminho, indice):
    with open(caminho, encoding="utf-8", newline="") as f:
        linhas = f.read().split("\n")
    linhas[indice] = TAREFA.sub(lambda m: m.group(1) + "x" + m.group(3) + m.group(4), linhas[indice].rstrip("\r")) + (
        "\r" if linhas[indice].endswith("\r") else "")
    with open(caminho, "w", encoding="utf-8", newline="") as f:
        f.write("\n".join(linhas))


def _json(linhas):
    for l in linhas:
        try:
            o = json.loads(l)
        except ValueError:
            continue
        if isinstance(o, dict):
            yield o


def contexto(cli, linhas):
    """(tokens em uso na ultima chamada, id da sessao, janela ou None) lidos da saida JSON."""
    tokens = sessao = janela = None
    for o in _json(linhas):
        if cli == "opencode":
            sessao = o.get("sessionID") or sessao
            t = (o.get("part") or {}).get("tokens") if o.get("type") == "step_finish" else None
            if t:
                c = t.get("cache") or {}
                tokens = sum(int(x or 0) for x in (t.get("input"), t.get("output"), t.get("reasoning"),
                                                     c.get("read"), c.get("write")))
        else:
            sessao = o.get("session_id") or sessao
            u = (o.get("message") or {}).get("usage") if o.get("type") == "assistant" else None
            if u:
                tokens = sum(int(u.get(k) or 0) for k in ("input_tokens", "output_tokens",
                                                            "cache_read_input_tokens", "cache_creation_input_tokens"))
            if o.get("type") == "result":
                js = [m.get("contextWindow") for m in (o.get("modelUsage") or {}).values() if isinstance(m, dict)]
                janela = max([j for j in js if j] or [0]) or None
    return tokens, sessao, janela


def janela_opencode(modelo):
    """Janela do modelo 'provedor/modelo' no cache do models.dev que o OpenCode mantem."""
    if not modelo or "/" not in modelo:
        return None
    prov, mod = modelo.split("#")[0].split("/", 1)
    try:
        with open(os.path.join(os.path.expanduser("~"), ".cache", "opencode", "models.json"), encoding="utf-8") as f:
            return int(json.load(f)[prov]["models"][mod]["limit"]["context"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def cadeia_tier(tier):
    """[preferencial, *fallback] do tier no llm-router.json do OpenCode."""
    try:
        with open(os.path.join(os.path.expanduser("~"), ".config", "opencode", "llm-router.json"), encoding="utf-8") as f:
            t = json.load(f)["tiers"][tier]
        return [t["preferencial"], *t.get("fallback", [])]
    except (OSError, ValueError, KeyError, TypeError):
        raise SystemExit("tier %s nao encontrado em ~/.config/opencode/llm-router.json" % tier)


def _mostrar(cli, o):
    if o.get("type") == "error":
        print("  ERRO: %s" % ((o.get("error") or {}).get("message") or o.get("error")), flush=True)
    elif cli == "opencode":
        p = o.get("part") or {}
        if o.get("type") == "text" and p.get("text"):
            print(p["text"], flush=True)
        elif o.get("type") == "tool_use":
            print("  [%s] %s" % (p.get("tool"), ((p.get("state") or {}).get("title") or "")[:120]), flush=True)
    elif o.get("type") == "assistant":
        for b in (o.get("message") or {}).get("content") or []:
            if b.get("type") == "text":
                print(b.get("text", ""), flush=True)
            elif b.get("type") == "tool_use":
                print("  [%s]" % b.get("name"), flush=True)


def executar_cli(cli, cwd, prompt, sessao, modelo):
    """Roda UMA tarefa. Devolve (codigo de saida, linhas de saida)."""
    exe = shutil.which(cli)
    if not exe:
        raise SystemExit("%s nao encontrado no PATH" % cli)
    if cli == "opencode":
        # --standalone: servidor proprio que morre com o run; o servico de fundo segura a pasta e o
        # worktree cheio nao saia do disco
        cmd = [exe, "run", "--standalone", "--format", "json", "--auto"] + (["--session", sessao] if sessao else []) + (
            ["-m", modelo] if modelo else [])
    else:
        cmd = [exe, "-p", "--output-format", "stream-json", "--verbose", "--dangerously-skip-permissions"] + (
            ["--resume", sessao] if sessao else []) + (["--model", modelo] if modelo else [])
    p = subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                         text=True, encoding="utf-8", errors="replace")
    p.stdin.write(prompt)
    p.stdin.close()
    linhas = []
    for l in p.stdout:
        linhas.append(l)
        o = next(_json([l]), None)
        if o is not None:
            _mostrar(cli, o)
        elif l.strip():
            print(l.rstrip(), flush=True)
    return p.wait(), linhas


def git(args, cwd, check=True):
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if check and r.returncode:
        raise RuntimeError("git %s: %s" % (" ".join(args), (r.stderr or r.stdout).strip()))
    return r.stdout.strip()


def abrir_worktree(topo, branch, nome, n):
    """Worktree novo em .worktrees/autopiloto-<nome>-<n> no branch da rodada (cria o branch da HEAD)."""
    excl = os.path.join(git(["rev-parse", "--git-common-dir"], topo), "info", "exclude")
    excl = excl if os.path.isabs(excl) else os.path.join(topo, excl)
    os.makedirs(os.path.dirname(excl), exist_ok=True)
    atual = ""
    if os.path.exists(excl):
        with open(excl, encoding="utf-8") as f:
            atual = f.read()
    if ".worktrees/" not in atual.split():
        with open(excl, "a", encoding="utf-8") as f:
            f.write("\n.worktrees/\n")
    while os.path.exists(os.path.join(topo, ".worktrees", "autopiloto-%s-%d" % (nome, n))):
        n += 1
    pasta = os.path.join(topo, ".worktrees", "autopiloto-%s-%d" % (nome, n))
    git(["worktree", "prune"], topo)
    existe = git(["rev-parse", "--verify", "--quiet", "refs/heads/" + branch], topo, check=False)
    git(["worktree", "add", "--", pasta, branch] if existe else ["worktree", "add", "-b", branch, "--", pasta, "HEAD"], topo)
    # .env e ignorado pelo git; sem ele o agente nao roda os testes do projeto
    for arq in os.listdir(topo):
        if (arq == ".env" or arq.startswith(".env.")) and arq != ".env.example" and os.path.isfile(os.path.join(topo, arq)):
            shutil.copyfile(os.path.join(topo, arq), os.path.join(pasta, arq))
    return pasta, n


def derrubar(topo, pasta):
    """Remove o worktree cheio. Tudo ja esta commitado no branch, entao falhar aqui so deixa a pasta:
    no Windows o servico do OpenCode segura a pasta por uns segundos depois do run."""
    for _ in range(5):
        git(["worktree", "remove", "--force", "--", pasta], topo, check=False)
        shutil.rmtree(pasta, ignore_errors=True)
        if not os.path.exists(pasta):
            break
        time.sleep(2)
    git(["worktree", "prune"], topo, check=False)
    if os.path.exists(pasta):
        print("AVISO: nao consegui apagar %s (em uso); o trabalho esta no branch, apague depois." % pasta)


def rodar(arquivo, cli="opencode", limite=0.7, janela=None, modelo=None, nome=None, projeto=None,
          executar=executar_cli):
    projeto = os.path.abspath(projeto or os.getcwd())
    arquivo = os.path.abspath(arquivo)
    nome = nome or time.strftime("%Y%m%d-%H%M")
    if not NOME.match(nome):
        raise SystemExit("nome invalido: use letras, numeros, . _ - (ate 41)")
    if not 0 < limite < 1:
        raise SystemExit("--limite entre 0 e 1 (ex.: 0.7)")
    try:
        topo = os.path.normpath(git(["rev-parse", "--show-toplevel"], projeto))
    except RuntimeError:
        topo = None     # sem git: roda no lugar, sem worktree nem commit
    sub = os.path.relpath(projeto, topo) if topo else "."
    branch = "autopiloto/" + nome
    modelos = [m.strip() for m in (modelo or "").split(",") if m.strip()] or [None]
    if cli == "opencode" and not janela:   # a menor janela da cadeia: troca cedo em qualquer modelo
        janela = min([j for j in map(janela_opencode, modelos) if j] or [0]) or None
    if topo and git(["status", "--porcelain"], topo):
        print("AVISO: ha mudancas nao commitadas na pasta principal; elas NAO entram no worktree.")
    pendentes = [t for t in ler_tarefas(arquivo) if not t[2]]
    total = len(ler_tarefas(arquivo))
    print("autopiloto %s: %d tarefa(s) pendente(s), cli=%s, modelos=%s, troca de sessao em %d%% da janela, branch %s"
          % (nome, len(pendentes), cli, ",".join(m or "padrao" for m in modelos), limite * 100, branch if topo else "nenhum (pasta sem git)"), flush=True)
    pasta = sessao = None
    n, usados, feitas = 0, 0, []
    for indice, texto, _ in pendentes:
        jan = janela or JANELA_PADRAO
        if pasta is None or usados >= limite * jan:
            if pasta:
                print("\n=== contexto em %d%%: sessao limpa%s ===" % (usados * 100 // jan, " em worktree novo" if topo else ""))
                if topo:
                    derrubar(topo, pasta)
            pasta, n = abrir_worktree(topo, branch, nome, n + 1) if topo else (projeto, n)
            sessao, usados = None, 0
        cwd = os.path.join(pasta, sub) if sub != "." else pasta
        num = total - len(pendentes) + len(feitas) + 1
        prompt = ("Tarefa %d de %d (lista em %s): %s\n\nTrabalhe so nesta tarefa ate terminar, sem pedir "
                  "confirmacao. Grave o resultado em arquivo antes de terminar: a proxima tarefa pode comecar numa sessao "
                  "nova, sem esta conversa.%s No fim, diga em uma linha o que fez."
                  % (num, total, os.path.basename(arquivo), texto,
                     " Nao faca commit nem push: o autopiloto commita." if topo else ""))
        if sessao is None and feitas:
            prompt += "\nSessao nova: as tarefas anteriores ja foram feitas (veja os arquivos da pasta%s)." % (" e o git log" if topo else "")
        print("\n--- [%d/%d] %s  (%s)" % (num, total, texto, cwd), flush=True)
        for k, mod in enumerate(modelos):
            if k:
                print("\n>>> FALLBACK: %s falhou; repetindo a tarefa com %s" % (modelos[k - 1], mod), flush=True)
            extra = "\nUma tentativa anterior pode ter deixado trabalho parcial: confira git status antes." if k else ""
            codigo, linhas = executar(cli, cwd, prompt + extra, sessao, mod)
            tokens, sessao_nova, jan_cli = contexto(cli, linhas)
            if codigo == 0 and tokens is not None:
                break
        if codigo != 0 or tokens is None:
            print("\nFALHOU (saida %s) na tarefa: %s\nWorktree mantido em %s; a lista nao foi marcada." % (codigo, texto, pasta))
            return 1
        sessao, usados, janela = sessao_nova, tokens, janela or jan_cli
        if topo:
            git(["add", "-A"], pasta)
            if git(["status", "--porcelain"], pasta):
                git(["commit", "-qm", "autopiloto: " + texto[:72]], pasta)
        marcar_feita(arquivo, indice)
        feitas.append(texto)
        jan = janela or JANELA_PADRAO
        print("--- feita. contexto: %d de %d tokens (%d%%)" % (usados, jan, usados * 100 // jan), flush=True)
    if pasta and topo:
        derrubar(topo, pasta)
        print("\nPronto: %d tarefa(s) no branch %s. Para trazer: git merge %s" % (len(feitas), branch, branch))
    else:
        print("\nPronto: %d tarefa(s) em %s." % (len(feitas), projeto))
    return 0


def main(argv):
    ap = argparse.ArgumentParser(description="Roda uma lista de tarefas em loop, com worktree e sessao limpa ao encher o contexto.")
    ap.add_argument("arquivo", help='lista com linhas "- [ ] tarefa"')
    ap.add_argument("--cli", choices=["opencode", "claude"], default="opencode")
    ap.add_argument("--limite", type=float, default=0.7, help="fração da janela que dispara sessao nova (0.7 = 70%%)")
    ap.add_argument("--janela", type=int, help="janela de contexto do modelo em tokens (padrao: descobre ou 128000)")
    ap.add_argument("--modelo", help="modelo ou lista de fallback a,b,c (OpenCode: provedor/modelo; Claude: opus,sonnet)")
    ap.add_argument("--tier", help="OpenCode: usa a cadeia do tier (t1..t4) do llm-router.json como --modelo")
    ap.add_argument("--nome", help="nome da rodada (branch autopiloto/<nome>)")
    a = ap.parse_args(argv)
    if a.tier:
        if a.cli != "opencode" or a.modelo:
            raise SystemExit("--tier so vale com o OpenCode e sem --modelo")
        a.modelo = ",".join(cadeia_tier(a.tier))
    return rodar(a.arquivo, a.cli, a.limite, a.janela, a.modelo, a.nome)


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
