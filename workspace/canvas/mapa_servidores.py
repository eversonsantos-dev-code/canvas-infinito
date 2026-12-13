"""mapa_servidores.py — as pastas de projeto de cada servidor (VPS), para o canvas abrir um terminal por projeto.

Em cada VPS os projetos ficam em pastas (por padrao `~/projetos/<projeto>`). O mapeamento le essa pasta por
SSH (so leitura: `ls`) e grava o resultado em `servidores.json`, na pasta de estado. A paleta mostra cada
projeto como um item "servidor › projeto"; abrir um deles faz `cd <pasta>` e entra na sessao tmux com o nome
da pasta (`tmux new -A -s <projeto>`: reata se ja existir, cria se nao). Servidor sem tmux cai no shell.

    python mapa_servidores.py                 mapeia os servidores configurados em servidores.json
    python mapa_servidores.py everson-dev     mapeia so esse (id do host, sem o "h:")

`servidores.json`: {"hosts": {"<id do host>": {"bases": ["~/projetos"], "projetos": [...], "mapeado_em": ts}}}.
`ignorar` (opcional) e a lista de nomes de pasta que nao viram projeto naquele servidor. `bases` e a lista de pastas onde ficam os projetos do servidor (cada subpasta vira um projeto); aceita tambem
`base` (uma so). Nomes de lixo (backups, containerd, snap, go...) ficam de fora.
Sem o arquivo, so `everson-dev` esta configurado. Para mapear outra VPS, acrescente o id dela em "hosts".
"""

import json
import os
import re
import shlex
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor

_AQUI = os.path.dirname(os.path.abspath(__file__))
if _AQUI not in sys.path:
    sys.path.insert(0, _AQUI)

import core                                                 # noqa: E402
import ssh_hosts                                            # noqa: E402

BASE_PADRAO = "~/projetos"
_TRAVA = threading.Lock()
PADRAO = {"hosts": {"everson-dev": {"bases": [BASE_PADRAO]}}}

# Caminho que vai para dentro de aspas duplas no servidor: sem aspas, cifrao, crase, barra invertida,
# ponto e virgula, &, | nem quebra de linha. O til so vale no inicio (expande no shell remoto).
_CAMINHO_SEGURO = re.compile(r"^(~|/)[\w./ +@%,=-]*$")
_SESSAO_INVALIDA = re.compile(r"[^A-Za-z0-9_-]+")
# Pastas que existem nas VPS mas nao sao projeto de ninguem.
_RUIDO = re.compile(r"^(backups?([-_.].*)?|.*[-_.]bak([-_.].*)?|containerd|google|snap|go|megaraid|node_modules|"
                    r"lost\+found|_?arquivo|tmp|temp|cache|html)$", re.I)


def caminho_arquivo():
    return os.path.join(os.path.dirname(core.ESTADO_PATH), "servidores.json")


def carregar():
    try:
        with open(caminho_arquivo(), encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict) and isinstance(d.get("hosts"), dict):
            return d
    except (OSError, ValueError):
        pass
    return json.loads(json.dumps(PADRAO))


def gravar(d):
    caminho = caminho_arquivo()
    os.makedirs(os.path.dirname(caminho), exist_ok=True)
    tmp = caminho + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(tmp, caminho)


def caminho_seguro(caminho):
    return bool(caminho) and bool(_CAMINHO_SEGURO.match(caminho)) and ".." not in caminho.split("/")


def sessao_tmux(nome):
    """Nome de sessao do tmux a partir do nome da pasta (tmux nao aceita `.` nem `:`)."""
    return _SESSAO_INVALIDA.sub("-", (nome or "").strip()).strip("-")[:60]


# Rodape enxuto da sessao (so quando aberta pelo canvas): o nome da sessao a esquerda, nada a direita, e a lista de
# janelas so aparece quando a sessao tem mais de uma. As opcoes valem para a sessao inteira, em qualquer cliente.
_RODAPE = ('status-right ""',
           '"status-format[0]" "#[align=left bg=#89b4fa fg=#1e1e2e bold]  #S #[default]'
           '#{?#{>:#{session_windows},1}, #{W:#I:#W ,#[bg=#313244 fg=#f9e2af bold]#I:#W },}"')


def comando_projeto(ssh_base, pasta, sessao):
    """`ssh <host> -t '<remoto>'`: cd na pasta e tmux com a sessao do projeto (shell se nao houver tmux)."""
    if not caminho_seguro(pasta) or not re.match(r"^[A-Za-z0-9_-]{1,60}$", sessao or ""):
        return None
    ajustes = " ".join("\\; set-option -t %s %s" % (sessao, o) for o in _RODAPE)
    remoto = ('cd "%s" && (command -v tmux >/dev/null 2>&1 && exec tmux new-session -A -s %s %s || exec bash -l)'
              % (pasta, sessao, ajustes))
    return "%s -t %s" % (ssh_base, shlex.quote(remoto))


def comando_cd(ssh_base, pasta):
    """`ssh <host> -t '<remoto>'`: cd na pasta e shell de login (terminal aqui, sem tmux). None se a pasta for insegura."""
    if not caminho_seguro(pasta):
        return None
    return "%s -t %s" % (ssh_base, shlex.quote('cd "%s" && exec bash -l' % pasta))


def _host(host_id):
    alvo = "h:" + host_id if not host_id.startswith("h:") else host_id
    for h in core._lista_hosts(core.config()):
        if "h:" + str(h.get("id") or h.get("label")) == alvo:
            return h
    return None


def projetos_de(host_id):
    """Projetos ja mapeados do host: [{nome, caminho, sessao}]."""
    return (carregar().get("hosts", {}).get(host_id.replace("h:", "", 1)) or {}).get("projetos") or []


def _bases_de(cfg):
    bases = cfg.get("bases") or ([cfg["base"]] if cfg.get("base") else [BASE_PADRAO])
    return [b for b in bases if isinstance(b, str)]


def mapear(host_id, bases=None, timeout=20):
    """Le por SSH as subpastas de cada base no servidor e grava o mapa. Devolve {host, bases, projetos} ou {erro}."""
    host_id = host_id.replace("h:", "", 1)
    cfg_host = carregar()["hosts"].get(host_id) or {}
    ignorar = {str(n) for n in (cfg_host.get("ignorar") or [])}
    bases = bases or _bases_de(cfg_host)
    for base in bases:
        if not caminho_seguro(base):
            return {"host": host_id, "erro": "base invalida: %r" % base}
    h = _host(host_id)
    if h is None:
        return {"host": host_id, "erro": "host desconhecido"}
    partes = shlex.split(ssh_hosts.ssh_cli(h))
    cmd = partes[:1] + ["-o", "BatchMode=yes", "-o", "ConnectTimeout=8"] + partes[1:] + [
        "for b in %s; do ls -1d $b/*/ 2>/dev/null; done; true" % " ".join(bases)]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"host": host_id, "erro": "%s: %s" % (type(exc).__name__, exc)}
    if r.returncode != 0:
        return {"host": host_id, "erro": (r.stderr or "ssh falhou").strip()[:200]}
    projetos, vistos = [], set()
    for linha in r.stdout.splitlines():
        caminho = linha.strip().rstrip("/")
        nome = os.path.basename(caminho)
        if (not nome or nome.startswith((".", "_")) or core.eh_lixo(caminho) or _RUIDO.match(nome) or nome in ignorar
                or not caminho_seguro(caminho) or caminho in vistos or sessao_tmux(nome) in {p["sessao"] for p in projetos}):
            continue
        vistos.add(caminho)
        projetos.append({"nome": nome, "caminho": caminho, "sessao": sessao_tmux(nome)})
    with _TRAVA:                                   # varios hosts em paralelo: ler-alterar-gravar sem perder ninguem
        d = carregar()
        d["hosts"].setdefault(host_id, {}).update({"bases": bases, "projetos": projetos, "mapeado_em": time.time()})
        gravar(d)
    return {"host": host_id, "bases": bases, "projetos": projetos}


def mapear_todos(host_id=None):
    ids = [host_id.replace("h:", "", 1)] if host_id else list(carregar()["hosts"].keys())
    with ThreadPoolExecutor(max_workers=4) as ex:
        return list(ex.map(mapear, ids))


if __name__ == "__main__":
    for r in mapear_todos(sys.argv[1] if len(sys.argv) > 1 else None):
        if r.get("erro"):
            print("%s: FALHOU — %s" % (r["host"], r["erro"]))
        else:
            print("%s: %d projeto(s) em %s: %s" % (r["host"], len(r["projetos"]), " ".join(r["bases"]),
                                                  ", ".join(p["nome"] for p in r["projetos"])))
