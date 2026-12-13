"""
sync.py — leva os workspaces (abas e cards do canvas) de um PC para outro pelo GitHub.

    python sync.py ligar        # cria (se preciso) o repo PRIVADO <voce>/canvas-sync e liga este PC nele
    python sync.py status
    python sync.py enviar       # so quando o Everson pede (botao ⇅ sync da barra)
    python sync.py receber      # traz as abas do outro PC (clona projeto que falta)

O que vai: areas.json e o canvas.json de cada area (sem a vista/zoom, que e da tela de cada PC).
Caminho dentro de um repo git com origin vira "@repo[<url>]/resto"; no outro PC volta como a pasta
local desse repo (achada nas raizes de projetos do config, ou clonada). Pasta sem git vai como esta.
Nao vai: daemon.json (token), servidores SSH, logs, sessoes, conversas das CLIs.

Contra sobrescrever: so envia se o remoto nao tem nada novo de outro PC. Se tem, o status diz
'pendente' e a barra do canvas pede para receber antes. Receber troca as abas deste PC pelas de la,
mas card com terminal VIVO aqui fica.
"""

import json
import os
import platform
import re
import shutil
import subprocess
import sys

ARQ = "workspaces.json"
RAMO = "main"
REPO_PADRAO = "canvas-sync"
_DRIVE_P = re.compile(r"^p:(?=[A-Za-z]:[\\/])")          # project_id = "p:" + caminho
_ABS = re.compile(r"^(?:[A-Za-z]:[\\/]|/)")
_REPO = re.compile(r"^@repo\[([^\]]+)\]")
_ID_AREA = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,80}$")
_PULAR = {"node_modules", "__pycache__", "venv", ".venv", "dist", "build"}


class Pendente(RuntimeError):
    """O remoto tem workspaces de outro PC que este ainda nao recebeu."""


def _git(args, cwd, timeout=120, check=True):
    p = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", timeout=timeout)
    if check and p.returncode:
        raise RuntimeError("git %s: %s" % (args[0], (p.stderr or p.stdout).strip()[:300]))
    return p.stdout.strip() if p.returncode == 0 else ""


def url_normal(u):
    """Mesma URL para https, ssh e com/sem .git; usuario/token embutido na URL nunca passa."""
    u = (u or "").strip().replace("\\", "/")
    m = re.match(r"^[\w.-]+@([^:/]+):(.+)$", u)
    if m:
        u = "https://%s/%s" % m.groups()
    u = re.sub(r"^(https?://)[^@/]+@", r"\1", u)
    return re.sub(r"(\.git)?/*$", "", u).lower()


def _ler(p, padrao):
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return padrao


def _gravar(p, d):
    os.makedirs(os.path.dirname(p), exist_ok=True)
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)


def pasta_sync(estado):
    return os.path.join(estado, "sync")


def _marca(estado):
    return os.path.join(estado, "sync-estado.json")


def ligado(estado):
    return os.path.isdir(os.path.join(pasta_sync(estado), ".git"))


# ------------------------------------------------------------ estado local

def _arq_area(estado, area):
    return os.path.join(estado, "canvas.json") if area == "principal" else os.path.join(estado, "areas", area, "canvas.json")


def ler_local(estado):
    indice = _ler(os.path.join(estado, "areas.json"), {"areas": [], "ativa": "principal"})
    ids = ["principal"] + [a["id"] for a in indice.get("areas", []) if isinstance(a, dict) and a.get("id") not in (None, "principal")]
    return {"indice": indice, "estados": {a: _ler(_arq_area(estado, a), {}) for a in ids}}


def _mapear(o, f):
    """Aplica f em toda string, inclusive chaves de dicionario (cliPorProjeto e chaveado por projeto)."""
    if isinstance(o, dict):
        return {(f(k) if isinstance(k, str) else k): _mapear(v, f) for k, v in o.items()}
    if isinstance(o, list):
        return [_mapear(v, f) for v in o]
    return f(o) if isinstance(o, str) else o


def _strings(o, acc):
    _mapear(o, lambda s: acc.append(s) or s)
    return acc


def _repo_de(pasta):
    """(topo, url) do repo git com origin que contem a pasta, ou None."""
    d = pasta if os.path.isdir(pasta) else os.path.dirname(pasta)
    if not os.path.isdir(d):
        return None
    topo = _git(["rev-parse", "--show-toplevel"], d, timeout=15, check=False)
    url = _git(["remote", "get-url", "origin"], topo, timeout=15, check=False) if topo else ""
    return (os.path.normpath(topo), url_normal(url)) if url else None


def _sob(p, topo):
    """p esta dentro de topo? (sem mudar maiusculas do resto, que viram id de projeto)"""
    n = len(topo)
    return (len(p) >= n and os.path.normcase(os.path.normpath(p[:n])) == os.path.normcase(topo)
            and (len(p) == n or p[n] in "\\/"))


def portavel(local, dicas=None):
    """O estado local com caminhos de repo trocados por @repo[url]. 'dicas' (url -> pasta) mantem as
    de quem enviou primeiro: trocar a dica a cada PC faria um envio infinito de ida e volta."""
    repos, vistos = {}, set()
    for s in _strings(local, []):
        p = _DRIVE_P.sub("", s)
        if not _ABS.match(p):
            continue
        chave = os.path.normcase(os.path.normpath(p))
        if chave in vistos or any(_sob(p, t) for t in repos):
            continue
        vistos.add(chave)
        r = _repo_de(p)
        if r:
            repos[r[0]] = r[1]
    topos = sorted(repos, key=len, reverse=True)

    def troca(s):
        pre = "p:" if _DRIVE_P.match(s) else ""
        p = s[len(pre):]
        for t in topos:
            if _sob(p, t):
                return "%s@repo[%s]%s" % (pre, repos[t], p[len(t):].replace("\\", "/"))
        return s

    estados = {}
    for area, est in local["estados"].items():
        est = {k: v for k, v in est.items() if k not in ("vista", "vivos", "area")}
        for p in est.get("paineis") or []:
            if isinstance(p, dict) and p.get("worktree"):     # worktree e pasta deste PC: no outro abre no repo
                p.update(cwd="", worktree="", worktree_branch="")
        estados[area] = _mapear(est, troca)
    dicas = dict(dicas or {})
    for t, u in repos.items():
        dicas.setdefault(u, t)
    return {"versao": 1, "indice": _mapear(local["indice"], troca), "estados": estados,
            "repos": {u: dicas[u] for u in sorted(set(repos.values()))}}


# ----------------------------------------------------------- achar/clonar

def _url_em(pasta):
    if not os.path.isdir(pasta):
        return None
    u = _git(["remote", "get-url", "origin"], pasta, timeout=15, check=False)
    return url_normal(u) if u else None


def _varrer(raiz, prof):
    pilha = [(raiz, 0)]
    while pilha:
        d, n = pilha.pop()
        if os.path.exists(os.path.join(d, ".git")):
            yield d
            continue
        if n >= prof:
            continue
        try:
            subs = [e.path for e in os.scandir(d) if e.is_dir() and not e.name.startswith(".") and e.name not in _PULAR]
        except OSError:
            continue
        pilha.extend((s, n + 1) for s in subs)


def achar_ou_clonar(url, dica, raizes, mapa):
    """(pasta local do repo, clonou?). Ordem: o que ja foi achado antes, a mesma pasta do outro PC,
    as raizes de projetos; nao achou: clona na pasta da dica (se a mae existe) ou na 1a raiz."""
    for c in (mapa.get(url), dica):
        if c and _url_em(c) == url:
            return c, False
    for raiz, prof in raizes:
        for d in _varrer(raiz, prof):
            if _url_em(d) == url:
                return os.path.normpath(d), False
    if dica and os.path.isdir(os.path.dirname(dica)) and not os.path.exists(dica):
        destino = dica
    elif raizes:
        nome = url.rstrip("/").rsplit("/", 1)[-1] or "projeto"
        destino, n = os.path.join(raizes[0][0], nome), 2
        while os.path.exists(destino):
            destino, n = os.path.join(raizes[0][0], "%s-%d" % (nome, n)), n + 1
    else:
        return None, False
    _git(["clone", "-q", url, destino], os.path.dirname(destino), timeout=1800)
    return os.path.normpath(destino), True


# ---------------------------------------------------------------- comandos

def ligar(estado, url=None):
    """Liga este PC no repo de sync. Sem url: <login do gh>/canvas-sync, criado PRIVADO se nao existe."""
    if ligado(estado):
        return {"ligado": True, "ja_estava": True}
    if not url:
        gh = shutil.which("gh")
        if not gh:
            raise RuntimeError("gh nao encontrado: instale o GitHub CLI ou passe a URL do repo")
        login = subprocess.run([gh, "api", "user", "-q", ".login"], capture_output=True, text=True).stdout.strip()
        if not login:
            raise RuntimeError("gh sem login: rode 'gh auth login'")
        nome = "%s/%s" % (login, REPO_PADRAO)
        if subprocess.run([gh, "repo", "view", nome], capture_output=True).returncode:
            subprocess.run([gh, "repo", "create", nome, "--private",
                            "--description", "Workspaces do Canvas Infinito (so layout, sem segredos)"],
                           capture_output=True, check=True)
        url = "https://github.com/%s.git" % nome
    os.makedirs(estado, exist_ok=True)
    _git(["clone", "-q", url, pasta_sync(estado)], estado, timeout=300)
    return {"ligado": True, "url": url_normal(url)}


def _remoto(estado):
    s = pasta_sync(estado)
    _git(["fetch", "-q", "origin"], s, timeout=60)
    return _git(["rev-parse", "--verify", "-q", "refs/remotes/origin/" + RAMO], s, check=False) or None


def status(estado, rede=True):
    """rede=False: so diz se esta ligado, sem git (a barra ao abrir; a rede so no clique)."""
    if not ligado(estado):
        return {"ligado": False}
    if not rede:
        return {"ligado": True, "pendente": False, "erro": None}
    try:
        head = _remoto(estado)
    except Exception as exc:                                  # noqa: BLE001 (sem rede: nao derruba nada)
        return {"ligado": True, "pendente": False, "erro": str(exc)[:200]}
    base = _ler(_marca(estado), {}).get("base")
    out = {"ligado": True, "pendente": bool(head and head != base), "erro": None}
    if out["pendente"]:
        quem = _git(["log", "-1", "--format=%s|%cr", head], pasta_sync(estado), check=False).split("|")
        out.update(de=quem[0].replace("workspaces: ", ""), quando=quem[-1])
    return out


def enviar(estado):
    if not ligado(estado):
        return {"enviado": False, "motivo": "sync desligado"}
    s = pasta_sync(estado)
    head = _remoto(estado)
    if head and head != _ler(_marca(estado), {}).get("base"):
        raise Pendente("ha workspaces novos de outro PC: receba antes de enviar")
    arq = os.path.join(s, ARQ)
    dados = portavel(ler_local(estado), _ler(arq, {}).get("repos"))
    texto = json.dumps(dados, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
    try:
        with open(arq, encoding="utf-8") as f:
            if f.read() == texto:
                return {"enviado": False, "motivo": "nada mudou"}
    except OSError:
        pass
    with open(arq, "w", encoding="utf-8") as f:
        f.write(texto)
    _git(["add", ARQ], s)
    _git(["commit", "-qm", "workspaces: " + platform.node()], s)
    _git(["push", "-q", "origin", "HEAD:" + RAMO], s, timeout=120)
    _gravar(_marca(estado), {"base": _git(["rev-parse", "HEAD"], s)})
    return {"enviado": True}


def receber(estado, raizes, vivos=None):
    """Troca as abas deste PC pelas do remoto. 'vivos' = {area: {terminal_id}} com processo vivo aqui:
    esses cards ficam (sumir com o card deixaria o processo rodando sem tela)."""
    if not ligado(estado):
        raise RuntimeError("sync desligado: rode 'python sync.py ligar'")
    s = pasta_sync(estado)
    head = _remoto(estado)
    if not head:
        return {"recebido": False, "motivo": "o repo de sync ainda esta vazio"}
    _git(["checkout", "-q", "-B", RAMO, "origin/" + RAMO], s)
    _git(["reset", "-q", "--hard", "origin/" + RAMO], s)
    dados = _ler(os.path.join(s, ARQ), None)
    if not isinstance(dados, dict) or not isinstance(dados.get("estados"), dict):
        raise RuntimeError("workspaces.json invalido no repo de sync")
    ruins = [a for a in dados["estados"] if not _ID_AREA.match(a)]
    if ruins:
        raise RuntimeError("id de area invalido no sync: %s" % ruins[0][:40])

    mapa_arq = os.path.join(estado, "sync-local.json")
    mapa = _ler(mapa_arq, {})
    raizes = [(os.path.expandvars(os.path.expanduser(r)), int(p)) for r, p in raizes]
    locais, clonados, erros = {}, [], []
    for url, dica in (dados.get("repos") or {}).items():
        try:
            pasta, clonou = achar_ou_clonar(url, dica, raizes, mapa)
        except Exception as exc:                              # noqa: BLE001
            pasta, clonou = None, False
            erros.append("%s: %s" % (url, str(exc)[:120]))
        if pasta:
            locais[url] = mapa[url] = pasta
            if clonou:
                clonados.append(pasta)
    _gravar(mapa_arq, mapa)

    def volta(s_):
        pre = "p:" if s_.startswith("p:@repo[") else ""
        m = _REPO.match(s_[len(pre):])
        if not m:
            return s_
        url, resto = m.group(1), s_[len(pre) + m.end():]
        base = locais.get(url) or (dados.get("repos") or {}).get(url) or s_
        return pre + base + resto.replace("/", os.sep)

    atual = ler_local(estado)
    indice = _mapear(dados.get("indice") or {"areas": []}, volta)
    ids_novos = {a.get("id") for a in indice.get("areas", []) if isinstance(a, dict)}
    vivos = vivos or {}
    faltando = set()
    for area, est in dados["estados"].items():
        est = _mapear(est, volta)
        local = atual["estados"].get(area) or {}
        if local.get("vista"):
            est["vista"] = local["vista"]
        ids = {p.get("terminal_id") for p in est.get("paineis") or []}
        est.setdefault("paineis", []).extend(p for p in local.get("paineis") or []
                                             if p.get("terminal_id") in vivos.get(area, ()) and p.get("terminal_id") not in ids)
        for p in est["paineis"]:
            pp = p.get("project_path")
            if pp and not p.get("server_id") and not os.path.isdir(pp):
                faltando.add(pp)
        _gravar(_arq_area(estado, area), est)
    for a in atual["indice"].get("areas", []):              # area so deste PC com terminal vivo fica
        if isinstance(a, dict) and a.get("id") not in ids_novos and vivos.get(a.get("id")):
            indice.setdefault("areas", []).append(a)
    _gravar(os.path.join(estado, "areas.json"), indice)
    _gravar(_marca(estado), {"base": head})
    return {"recebido": True, "clonados": clonados, "faltando": sorted(faltando), "erros": erros}


def raizes_do_config(cfg):
    return [(x.get("path"), x.get("depth", 3)) for x in cfg.get("roots", []) if x.get("path")]


def main(argv):
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import core
    estado = core.pasta_estado()
    cmd = argv[0] if argv else "status"
    if cmd == "ligar":
        r = ligar(estado, argv[1] if len(argv) > 1 else None)
    elif cmd == "status":
        r = status(estado)
    elif cmd == "enviar":
        r = enviar(estado)
    elif cmd == "receber":
        r = receber(estado, raizes_do_config(core.config()))
    else:
        print(__doc__)
        return 2
    print(json.dumps(r, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
