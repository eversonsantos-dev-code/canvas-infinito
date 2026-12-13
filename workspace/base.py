"""base.py — configuracao, CLIs, hosts e varredura de projetos do Claude Workspace.

Parte sem interface do antigo `claude_workspace.py` (Tkinter): so Python da biblioteca padrao.
O `core.py` do canvas le tudo por aqui.
"""

import json
import os
import re
import shutil
import unicodedata

try:
    import ssh_hosts
except ImportError:      # sem a camada de hosts o canvas continua listando so projetos
    ssh_hosts = None

SHELL_PADRAO = "bash"
SHELLS = ("bash",)

# ------------------------------------------------------------------ config

DEFAULT_CONFIG = {
    "roots": [
        {"path": "~/Desktop/PROJETOS" if os.name == "nt" else "~/projetos", "depth": 3},
    ],
    "extra_projects": [],
    "hidden": [],
    "ignore": [
        "node_modules", ".git", ".venv", "venv", "env", "__pycache__",
        "dist", "build", ".next", ".nuxt", "target", "vendor", "bin", "obj",
        ".idea", ".vscode", "coverage",
    ],
    "markers": [
        ".claude", "CLAUDE.md", ".git", "package.json", "pyproject.toml",
        "requirements.txt", "go.mod", "Cargo.toml", ".env",
    ],
    "stop_at_marker": True,
    "only_with_marker": False,
    # CLIs disponiveis. `command` vazio abre so o terminal na pasta.
    "clis": [
        {"id": "claude", "label": "Claude Code", "command": "claude",
         "shell": SHELL_PADRAO},
        {"id": "opencode", "label": "OpenCode", "command": "opencode",
         "shell": SHELL_PADRAO},
        {"id": "grok", "label": "Grok", "command": "grok", "shell": SHELL_PADRAO},
        {"id": "gemini", "label": "Gemini", "command": "gemini",
         "shell": SHELL_PADRAO},
        {"id": "codex", "label": "Codex", "command": "codex", "shell": SHELL_PADRAO},
        {"id": "shell", "label": "Terminal", "command": "", "shell": SHELL_PADRAO},
    ],
    "active_cli": "claude",      # CLI padrao dos paineis
    "project_cli": {},           # {caminho: id da CLI} — excecao por projeto
    "host_action": {},           # {id do host: acao} — ssh, sftp ou cli:<id>
    "start_command": "claude",   # legado: fallback quando nao ha perfil
    "shell": SHELL_PADRAO,
    "workspaces": {},
}


def config_dir():
    d = os.path.join(os.path.expanduser("~"), "ClaudeWorkspace")
    os.makedirs(d, exist_ok=True)
    return d


CONFIG_PATH = os.path.join(config_dir(), "config.json")


def _merge(default, loaded):
    out = dict(default)
    for k, v in (loaded or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out



def load_config():
    data = {}
    if os.path.exists(CONFIG_PATH):
        try:
            with open(CONFIG_PATH, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            data = {}
    cfg = _merge(DEFAULT_CONFIG, data)
    # config.json antigo (do app do Windows) aponta `roots` para `%USERPROFILE%\\Desktop`: no Linux essa pasta
    # nao existe e a paleta ficava sem nenhum projeto local. So valem as raizes que existem; se nenhuma existe,
    # volta ao padrao (~/projetos).
    existentes = [r for r in cfg.get("roots", []) if os.path.isdir(expand(r.get("path", "")))]
    cfg["roots"] = existentes or [dict(r) for r in DEFAULT_CONFIG["roots"]]
    raiz = os.environ.get("CW_RAIZ_PROJETOS")       # onde ficam os projetos (os gates apontam para uma fixture)
    if raiz:
        cfg["roots"] = [{"path": raiz, "depth": 2}]
    _migrate_clis(cfg)
    _normalizar_shells(cfg)
    return cfg


def _normalizar_shells(cfg):
    """O unico shell e o bash; qualquer valor antigo (powershell, cmd...) cai nele."""
    cfg["shell"] = SHELL_PADRAO
    for c in cfg.get("clis", []):
        c["shell"] = SHELL_PADRAO


def _migrate_clis(cfg):
    """Config antiga so tinha `start_command`. Se ele nao corresponde a nenhum
    perfil conhecido, vira um perfil 'Personalizado' e assume o padrao."""
    clis = cfg.get("clis") or []
    if not clis:
        clis = list(DEFAULT_CONFIG["clis"])
        cfg["clis"] = clis
    legado = (cfg.get("start_command") or "").strip()
    if legado and not any((c.get("command") or "").strip() == legado for c in clis):
        clis.append({"id": "custom", "label": "Personalizado",
                     "command": legado, "shell": cfg.get("shell", SHELL_PADRAO)})
        cfg["active_cli"] = "custom"
    if not any(c.get("id") == cfg.get("active_cli") for c in clis):
        cfg["active_cli"] = clis[0]["id"]


def save_config(cfg):
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(cfg, fh, indent=2, ensure_ascii=False)
    os.replace(tmp, CONFIG_PATH)


# ------------------------------------------------------------------ clis

def cli_by_id(cfg, cli_id):
    for c in cfg.get("clis", []):
        if c.get("id") == cli_id:
            return c
    return None


def active_cli(cfg):
    return (cli_by_id(cfg, cfg.get("active_cli"))
            or (cfg.get("clis") or [{"id": "claude", "label": "Claude Code",
                                     "command": cfg.get("start_command", "claude"),
                                     "shell": cfg.get("shell", SHELL_PADRAO)}])[0])


def cli_for_path(cfg, path):
    """CLI daquele projeto: excecao salva, senao a CLI padrao."""
    override = (cfg.get("project_cli") or {}).get(path)
    return cli_by_id(cfg, override) or active_cli(cfg)


def cli_available(cli):
    """A CLI existe no PATH? Comando vazio (so terminal) sempre existe."""
    cmd = (cli.get("command") or "").strip()
    if not cmd:
        return True
    exe = cmd.split()[0].strip('"')
    return shutil.which(exe) is not None


def cli_display(cli):
    return cli.get("label") or cli.get("id") or "?"


def new_cli_id(cfg, label):
    base = re.sub(r"[^a-z0-9]+", "-", (label or "cli").lower()).strip("-") or "cli"
    existentes = {c.get("id") for c in cfg.get("clis", [])}
    if base not in existentes:
        return base
    i = 2
    while "%s-%d" % (base, i) in existentes:
        i += 1
    return "%s-%d" % (base, i)


# ------------------------------------------------------------------ nomes

def slugificar(texto, prefixo="ws"):
    base = unicodedata.normalize("NFKD", str(texto or ""))
    base = base.encode("ascii", "ignore").decode("ascii").lower()
    base = re.sub(r"[^a-z0-9]+", "-", base).strip("-")
    return "%s-%s" % (prefixo, base or "sem-nome")


# ------------------------------------------------------------------ hosts

HOST_PREFIX = "ssh://"


def is_host(item):
    """Item da lista: host (ssh://id) ou caminho de projeto."""
    return str(item).startswith(HOST_PREFIX)


def host_id_of(item):
    return str(item)[len(HOST_PREFIX):]


def host_key(h):
    """Chave do host na selecao — mesmo papel que o caminho tem no projeto."""
    return HOST_PREFIX + h["id"]


def load_hosts_list(cfg):
    """(dados, hosts ordenados). Lista vazia se a camada de hosts nao existir."""
    if ssh_hosts is None:
        return {"hosts": []}, []
    try:
        data = ssh_hosts.load_hosts()
    except (OSError, ValueError):
        return {"hosts": []}, []
    hosts = sorted(data.get("hosts", []),
                   key=lambda h: (h.get("label") or "").lower())
    return data, hosts


def host_action(cfg, h):
    """Acao daquele host: ssh, sftp ou cli:<id>. Padrao = ssh."""
    acao = (cfg.get("host_action") or {}).get(h.get("id")) or "ssh"
    if acao.startswith("cli:") and not cli_by_id(cfg, acao[4:]):
        return "ssh"
    return acao


def action_display(cfg, acao):
    if acao == "sftp":
        return "SFTP"
    if acao.startswith("cli:"):
        c = cli_by_id(cfg, acao[4:])
        return cli_display(c) if c else "SSH"
    return "SSH"


def _arg_remoto(dentro):
    """Empacota o comando que roda NO SERVIDOR entre aspas simples: com aspas
    duplas o bash local expandiria `$SHELL` aqui e o servidor receberia `exec  -l`."""
    return "'%s'" % dentro.replace("'", "'\\''")


def host_command(host, acao, cfg):
    """Linha de comando do painel daquele host."""
    base = ssh_hosts.ssh_cli(host)
    remoto = (host.get("remote_path") or "").strip()
    prefixo = "cd '%s' && " % remoto if remoto else ""
    if acao.startswith("cli:"):
        c = cli_by_id(cfg, acao[4:])
        cmd = (c.get("command") or "").strip() if c else ""
        if cmd:
            return "%s -t %s" % (base, _arg_remoto(prefixo + cmd))
    if remoto:
        return "%s -t %s" % (base,
                             _arg_remoto(prefixo + "exec $SHELL -l"))
    return base


def host_status(h):
    if h.get("external"):
        return "ssh/config"
    return "chave ok" if h.get("key_installed") else "chave pendente"


# ------------------------------------------------------------------ scan


def expand(path):
    return os.path.expandvars(os.path.expanduser(str(path)))


def scan_projects(cfg):
    ignore = {i.lower() for i in cfg.get("ignore", [])}
    markers = cfg.get("markers", [])
    stop_at_marker = cfg.get("stop_at_marker", True)
    only_with_marker = cfg.get("only_with_marker", False)
    found = []
    seen = set()

    def has_marker(path):
        for m in markers:
            if os.path.exists(os.path.join(path, m)):
                return True
        return False

    # `dentro_de_projeto`: a pasta-pai ja e projeto. Parar ali escondia os projetos
    # aninhados (APLICATIVOS-FZPLAYER tem .git e dentro FZ-PLAYER-ANDROID, -IOS, ROKU...,
    # cada um com o seu). Entao descemos mesmo assim, mas so listamos (e so seguimos
    # descendo por) subpastas com marcador FORTE (.git/.claude/CLAUDE.md). So `package.json`
    # nao basta: todo `backend/`/`frontend/` de monorepo viraria "projeto" (22-09-2026).
    fortes = (".git", ".claude", "CLAUDE.md")

    def has_strong_marker(path):
        return any(os.path.exists(os.path.join(path, m)) for m in fortes)

    def walk(base, depth, level, dentro_de_projeto=False):
        try:
            entries = sorted(os.scandir(base), key=lambda e: e.name.lower())
        except (OSError, PermissionError):
            return
        for entry in entries:
            try:
                if not entry.is_dir(follow_symlinks=False):
                    continue
            except OSError:
                continue
            name = entry.name
            if name.startswith(".") or name.lower() in ignore:
                continue
            path = os.path.normpath(entry.path)
            marker = has_marker(path)
            if dentro_de_projeto and not has_strong_marker(path):
                continue
            if (marker or not only_with_marker) and path.lower() not in seen:
                seen.add(path.lower())
                found.append(path)
            if level < depth:
                walk(path, depth, level + 1,
                     dentro_de_projeto or (marker and stop_at_marker))

    for root in cfg.get("roots", []):
        base = expand(root.get("path", ""))
        if os.path.isdir(base):
            walk(base, int(root.get("depth", 2)), 1)

    for extra in cfg.get("extra_projects", []):
        p = os.path.normpath(expand(extra))
        if os.path.isdir(p) and p.lower() not in seen:
            seen.add(p.lower())
            found.append(p)

    hidden = {expand(h).lower().rstrip("\\/") for h in cfg.get("hidden", [])}
    found = [p for p in found if p.lower().rstrip("\\/") not in hidden]
    found.sort(key=lambda p: (os.path.dirname(p).lower(), os.path.basename(p).lower()))
    return found
