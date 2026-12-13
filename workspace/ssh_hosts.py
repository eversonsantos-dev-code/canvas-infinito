"""
ssh_hosts.py
Camada de dados e operacoes SSH do AI Workspace Manager. Sem interface.

Guarda os hosts em %APPDATA%\\ClaudeWorkspace\\hosts.json (arquivo proprio,
separado do config.json — nada do que ja estava validado e tocado).

Responsabilidades:
  - CRUD dos hosts
  - importar de ~/.ssh/config, de export do Termius e dos .env dos projetos
  - manter um bloco gerenciado dentro do ~/.ssh/config (o resto e preservado)
  - espelhar o ssh/config, as chaves e o known_hosts no Windows (WSL)
  - gerar chave, instalar a chave publica no servidor, testar conexao
  - montar as linhas de comando de ssh e sftp
"""

import csv
import io
import json
import os
import re
import shutil
import subprocess

APP_DIR_NAME = "ClaudeWorkspace"
HOSTS_VERSION = 1

BEGIN = "# >>> ai-workspace: hosts gerenciados (nao editar a mao) >>>"
END = "# <<< ai-workspace <<<"

DEFAULT_HOSTS = {
    "version": HOSTS_VERSION,
    "default_key": "~/.ssh/id_ed25519",
    "hosts": [],
}

FLAGS_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


# ------------------------------------------------------------------ caminhos

def config_dir():
    base = os.environ.get("APPDATA") or os.path.expanduser("~")
    d = os.path.join(base, APP_DIR_NAME)
    os.makedirs(d, exist_ok=True)
    return d


def hosts_path():
    return os.path.join(config_dir(), "hosts.json")


def expand(path):
    if not path:
        return ""
    return os.path.expanduser(os.path.expandvars(str(path)))


def ssh_dir():
    d = os.path.join(os.path.expanduser("~"), ".ssh")
    os.makedirs(d, exist_ok=True)
    return d


def ssh_config_path():
    return os.path.join(ssh_dir(), "config")


def known_hosts_path():
    return os.path.join(ssh_dir(), "known_hosts")


def _home_real():
    try:
        import pwd
        return pwd.getpwuid(os.getuid()).pw_dir
    except (ImportError, KeyError):
        return os.path.expanduser("~")


def windows_ssh_dir():
    """Pasta .ssh do Windows quando este Linux e o WSL (/mnt/c/Users/*/.ssh).

    None em Linux puro, quando HOME foi trocado (testes) ou quando nada e
    encontrado. HOSTS_WIN_SSH sobrescreve (vazio desliga).
    """
    if "HOSTS_WIN_SSH" in os.environ:
        d = os.environ.get("HOSTS_WIN_SSH") or ""
        return d if d and os.path.isdir(d) else None
    if os.environ.get("HOME") and os.path.expanduser("~") != _home_real():
        return None                       # HOME isolado (testes): nao tocar no Windows
    base = "/mnt/c/Users"
    if not os.path.isdir(base):
        return None
    usuarios = sorted(os.listdir(base))
    eu = (os.environ.get("USER") or "").lower()
    usuarios.sort(key=lambda n: (0 if n.lower() == eu else 1, n))
    for nome in usuarios:
        d = os.path.join(base, nome, ".ssh")
        if os.path.isdir(d):
            return d
    return None


# ------------------------------------------------------------------ storage

def load_hosts():
    p = hosts_path()
    data = json.loads(json.dumps(DEFAULT_HOSTS))
    if os.path.exists(p):
        try:
            with open(p, "r", encoding="utf-8") as f:
                loaded = json.load(f) or {}
            if isinstance(loaded, dict):
                data.update({k: v for k, v in loaded.items() if v is not None})
        except (OSError, ValueError):
            pass
    data["hosts"] = [normalize(h) for h in data.get("hosts", []) if h]
    return data


def save_hosts(data):
    data["version"] = HOSTS_VERSION
    with open(hosts_path(), "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
    return hosts_path()


# ------------------------------------------------------------------ modelo

def slug(text):
    s = re.sub(r"[^a-zA-Z0-9]+", "-", str(text or "").strip().lower())
    return s.strip("-") or "host"


def normalize(h):
    h = dict(h or {})
    h.setdefault("id", slug(h.get("alias") or h.get("label") or h.get("hostname")))
    h.setdefault("label", h.get("alias") or h.get("hostname") or h["id"])
    h.setdefault("alias", slug(h.get("alias") or h["id"]))
    h.setdefault("hostname", "")
    h["port"] = int(h.get("port") or 22)
    h.setdefault("user", "root")
    h.setdefault("key", "")
    h.setdefault("remote_path", "")
    h.setdefault("project", "")
    h.setdefault("tags", [])
    h.setdefault("notes", "")
    h.setdefault("external", False)      # ja existia no ssh/config: nao reescrever
    h.setdefault("key_installed", False)
    return h


def new_id(data, base):
    existing = {h["id"] for h in data.get("hosts", [])}
    cand = slug(base)
    n = 2
    while cand in existing:
        cand = "%s-%d" % (slug(base), n)
        n += 1
    return cand


def get(data, host_id):
    for h in data.get("hosts", []):
        if h.get("id") == host_id:
            return h
    return None


def upsert(data, host):
    host = normalize(host)
    for i, h in enumerate(data.get("hosts", [])):
        if h.get("id") == host["id"]:
            data["hosts"][i] = host
            return host
    data.setdefault("hosts", []).append(host)
    return host


def remove(data, host_id):
    data["hosts"] = [h for h in data.get("hosts", []) if h.get("id") != host_id]


def key_for(data, host):
    return expand(host.get("key") or data.get("default_key") or "~/.ssh/id_ed25519")


def ssh_target(host):
    return "%s@%s" % (host.get("user") or "root", host.get("hostname") or "")


def ssh_cli(host, use_alias=True):
    """Comando que roda dentro do painel do Windows Terminal."""
    if use_alias and host.get("alias"):
        return "ssh %s" % host["alias"]
    parts = ["ssh"]
    if int(host.get("port") or 22) != 22:
        parts += ["-p", str(host["port"])]
    parts.append(ssh_target(host))
    return " ".join(parts)


def sftp_cli(host, use_alias=True):
    if use_alias and host.get("alias"):
        return "sftp %s" % host["alias"]
    parts = ["sftp"]
    if int(host.get("port") or 22) != 22:
        parts += ["-P", str(host["port"])]
    parts.append(ssh_target(host))
    return " ".join(parts)


# ------------------------------------------------------------------ ssh/config

def parse_ssh_config(text):
    """Le blocos Host do ~/.ssh/config. Ignora curingas (Host *)."""
    out, cur = [], None
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = re.match(r"(?i)^host\s+(.+)$", line)
        if m:
            names = m.group(1).split()
            name = next((n for n in names if "*" not in n and "?" not in n), None)
            cur = {"alias": name, "hostname": "", "user": "",
                   "port": 22, "key": ""} if name else None
            if cur:
                out.append(cur)
            continue
        if not cur:
            continue
        k, _, v = line.partition(" ")
        k, v = k.lower().strip(), v.strip()
        if k == "hostname":
            cur["hostname"] = v
        elif k == "user":
            cur["user"] = v
        elif k == "port":
            try:
                cur["port"] = int(v)
            except ValueError:
                pass
        elif k == "identityfile":
            cur["key"] = v.strip('"')
    return [h for h in out if h.get("hostname")]


def read_ssh_config():
    p = ssh_config_path()
    if not os.path.exists(p):
        return ""
    with open(p, "r", encoding="utf-8", errors="replace") as f:
        return f.read()


def _config_without_block(text):
    if BEGIN not in text:
        return text.rstrip() + ("\n" if text.strip() else "")
    head, _, rest = text.partition(BEGIN)
    _, _, tail = rest.partition(END)
    return (head.rstrip() + "\n" + tail.lstrip("\n")).rstrip() + "\n"


def external_aliases(text=None):
    """Aliases que ja existem no ssh/config FORA do bloco gerenciado."""
    if text is None:
        text = read_ssh_config()
    return {h["alias"] for h in parse_ssh_config(_config_without_block(text))}


def render_block(data):
    linhas = [BEGIN]
    for h in sorted(data.get("hosts", []), key=lambda x: x.get("alias", "")):
        if h.get("external") or not h.get("hostname"):
            continue
        key = (h.get("key") or data.get("default_key") or "~/.ssh/id_ed25519")
        key = str(key).replace("\\", "/")
        linhas += [
            "",
            "Host %s" % h["alias"],
            "    HostName %s" % h["hostname"],
            "    User %s" % (h.get("user") or "root"),
            "    Port %d" % int(h.get("port") or 22),
            "    IdentityFile %s" % key,
            "    IdentitiesOnly yes",
            "    ServerAliveInterval 30",
            "    ServerAliveCountMax 3",
        ]
    linhas += ["", END, ""]
    return "\n".join(linhas)


def sync_ssh_config_windows(data):
    """Mesmo bloco gerenciado no ~/.ssh/config do Windows (via WSL).
    None quando nao ha Windows montado. Backup em config.bak antes."""
    d = windows_ssh_dir()
    if not d:
        return None
    p = os.path.join(d, "config")
    atual = ""
    if os.path.exists(p):
        with open(p, "r", encoding="utf-8", errors="replace") as f:
            atual = f.read()
        shutil.copyfile(p, p + ".bak")
    novo = _config_without_block(atual)
    if novo.strip():
        novo += "\n"
    novo += render_block(data)
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write(novo)
    return p


def sync_ssh_config(data):
    """Reescreve APENAS o bloco gerenciado. Backup em config.bak antes.
    Sincroniza tambem o config do Windows quando rodando no WSL."""
    p = ssh_config_path()
    atual = read_ssh_config()
    if atual.strip():
        shutil.copyfile(p, p + ".bak")
    novo = _config_without_block(atual)
    if novo.strip():
        novo += "\n"
    novo += render_block(data)
    with open(p, "w", encoding="utf-8", newline="\n") as f:
        f.write(novo)
    sync_ssh_config_windows(data)
    return p


def copiar_chave_windows(key_path):
    """Copia privada+publica para o .ssh do Windows (via WSL), se faltar
    ou estiver diferente. Devolve True quando copiou algo."""
    d = windows_ssh_dir()
    if not d:
        return False
    key_path = expand(key_path)
    if not os.path.exists(key_path):
        return False
    mudou = False
    for origem in (key_path, key_path + ".pub"):
        if not os.path.exists(origem):
            continue
        destino = os.path.join(d, os.path.basename(origem))
        igual = False
        if os.path.exists(destino):
            try:
                with open(origem, "rb") as a, open(destino, "rb") as b:
                    igual = a.read() == b.read()
            except OSError:
                igual = False
        if not igual:
            shutil.copyfile(origem, destino)
            mudou = True
    return mudou


def sincronizar_windows(data):
    """Deixa o Windows igual ao WSL: bloco no ssh/config e chaves usadas.
    None se nao houver Windows montado (Linux puro)."""
    d = windows_ssh_dir()
    if not d:
        return None
    p = sync_ssh_config_windows(data)
    copiadas, vistos = [], set()
    caminhos = [expand(data.get("default_key") or "~/.ssh/id_ed25519")]
    caminhos += [key_for(data, h) for h in data.get("hosts", [])]
    for kp in caminhos:
        if not kp or kp in vistos:
            continue
        vistos.add(kp)
        if copiar_chave_windows(kp):
            copiadas.append(os.path.basename(kp))
    return {"config": p, "chaves_copiadas": copiadas}


# ------------------------------------------------------------------ importar

def import_ssh_config(data):
    """Traz o que ja existe no ssh/config, marcado external (nao reescreve)."""
    texto = _config_without_block(read_ssh_config())
    achados, novos = parse_ssh_config(texto), []
    conhecidos = {(h.get("hostname"), int(h.get("port") or 22))
                  for h in data.get("hosts", [])}
    aliases = {h.get("alias") for h in data.get("hosts", [])}
    for a in achados:
        if (a["hostname"], int(a.get("port") or 22)) in conhecidos or a["alias"] in aliases:
            continue
        novos.append(normalize({
            "id": new_id(data, a["alias"]),
            "label": a["alias"],
            "alias": a["alias"],
            "hostname": a["hostname"],
            "user": a.get("user") or "root",
            "port": a.get("port") or 22,
            "key": a.get("key") or "",
            "external": True,
        }))
    return novos


_ADDR_KEYS = ("address", "hostname", "host", "ip", "addr")
_USER_KEYS = ("username", "user", "login")
_NAME_KEYS = ("label", "name", "title", "alias")
_PORT_KEYS = ("port", "ssh_port")


def _pick(d, keys, default=""):
    for k in keys:
        for kk in d:
            if str(kk).lower() == k and d[kk] not in (None, ""):
                return d[kk]
    return default


def _walk_json(node, achados):
    if isinstance(node, dict):
        addr = _pick(node, _ADDR_KEYS)
        if isinstance(addr, str) and re.match(r"^[\w.-]+$", addr) and "." in addr:
            try:
                porta = int(_pick(node, _PORT_KEYS, 22) or 22)
            except (TypeError, ValueError):
                porta = 22
            achados.append({
                "label": str(_pick(node, _NAME_KEYS, addr)),
                "hostname": addr,
                "user": str(_pick(node, _USER_KEYS, "root")),
                "port": porta,
            })
        for v in node.values():
            _walk_json(v, achados)
    elif isinstance(node, list):
        for v in node:
            _walk_json(v, achados)


def import_file(data, path):
    """Aceita export do Termius (JSON ou CSV), ssh_config, ou CSV generico."""
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        raw = f.read()
    achados = []
    stripped = raw.lstrip()
    if stripped.startswith("{") or stripped.startswith("["):
        try:
            _walk_json(json.loads(raw), achados)
        except ValueError:
            pass
    if not achados and "\n" in raw and ("," in raw or ";" in raw or "\t" in raw):
        try:
            dialect = csv.Sniffer().sniff(raw[:2000], delimiters=",;\t")
        except csv.Error:
            dialect = csv.excel
        for row in csv.DictReader(io.StringIO(raw), dialect=dialect):
            limpo = {(k or "").strip(): (v or "").strip()
                     for k, v in row.items() if k}
            addr = _pick(limpo, _ADDR_KEYS)
            if not addr:
                continue
            try:
                porta = int(_pick(limpo, _PORT_KEYS, 22) or 22)
            except ValueError:
                porta = 22
            achados.append({
                "label": _pick(limpo, _NAME_KEYS, addr),
                "hostname": addr,
                "user": _pick(limpo, _USER_KEYS, "root"),
                "port": porta,
            })
    if not achados and re.search(r"(?im)^\s*host\s+\S+", raw):
        for a in parse_ssh_config(raw):
            achados.append({"label": a["alias"], "hostname": a["hostname"],
                            "user": a.get("user") or "root",
                            "port": a.get("port") or 22})

    conhecidos = {(h.get("hostname"), int(h.get("port") or 22))
                  for h in data.get("hosts", [])}
    novos, vistos = [], set()
    for a in achados:
        chave = (a["hostname"], int(a.get("port") or 22))
        if chave in conhecidos or chave in vistos:
            continue
        vistos.add(chave)
        novos.append(normalize({
            "id": new_id(data, a["label"]),
            "label": a["label"],
            "alias": slug(a["label"]),
            "hostname": a["hostname"],
            "user": a["user"],
            "port": a["port"],
        }))
    return novos


_ENV_HOST = ("VPS_HOST", "SSH_HOST", "DEPLOY_HOST", "SERVER_HOST",
             "VPS_IP", "SERVER_IP", "HOST_VPS")
_ENV_USER = ("VPS_SSH_USER", "VPS_USERNAME", "VPS_USER", "SSH_USER",
             "DEPLOY_USER", "SERVER_USER")
_ENV_PORT = ("VPS_SSH_PORT", "VPS_PORT", "SSH_PORT", "DEPLOY_PORT")
_ENV_PATH = ("VPS_PROJECT_PATH", "DEPLOY_PATH", "REMOTE_PATH", "VPS_PATH",
             "PROJECT_PATH")
_ENV_KEY = ("VPS_SSH_KEY", "SSH_KEY", "SSH_KEY_PATH", "DEPLOY_KEY")


def _read_env(path):
    out = {}
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, _, v = line.partition("=")
                v = v.strip()
                if v[:1] not in ('"', "'"):
                    # comentario no fim da linha: so conta com espaco antes do #
                    v = re.split(r"\s+#", v, maxsplit=1)[0].strip()
                out[k.strip().upper()] = v.strip('"').strip("'")
    except OSError:
        pass
    return out


def discover_from_env(data, project_paths,
                      env_names=(".env", ".env.deploy", ".env.production")):
    """Varre os .env dos projetos e propoe hosts, ja com pasta remota e projeto."""
    conhecidos = {(h.get("hostname"), int(h.get("port") or 22))
                  for h in data.get("hosts", [])}
    novos, vistos = [], set()
    for proj in project_paths or []:
        for nome in env_names:
            f = os.path.join(proj, nome)
            if not os.path.exists(f):
                continue
            env = _read_env(f)
            host = next((env[k] for k in _ENV_HOST if env.get(k)), "")
            if not host or host in ("localhost", "127.0.0.1", "0.0.0.0"):
                continue
            try:
                porta = int(next((env[k] for k in _ENV_PORT if env.get(k)), 22) or 22)
            except ValueError:
                porta = 22
            chave = (host, porta)
            if chave in conhecidos or chave in vistos:
                continue
            vistos.add(chave)
            rotulo = os.path.basename(proj.rstrip("\\/")) or host
            novos.append(normalize({
                "id": new_id(data, rotulo),
                "label": rotulo,
                "alias": slug(rotulo),
                "hostname": host,
                "user": next((env[k] for k in _ENV_USER if env.get(k)), "root"),
                "port": porta,
                "key": next((env[k] for k in _ENV_KEY if env.get(k)), ""),
                "remote_path": next((env[k] for k in _ENV_PATH if env.get(k)), ""),
                "project": proj,
                "notes": "descoberto em %s" % nome,
            }))
            break
    return novos


# ------------------------------------------------------------------ chaves

def ensure_key(key_path):
    """Gera a chave se ainda nao existir. Retorna (caminho, criada?)."""
    key_path = expand(key_path)
    if os.path.exists(key_path):
        return key_path, False
    os.makedirs(os.path.dirname(key_path) or ssh_dir(), exist_ok=True)
    exe = shutil.which("ssh-keygen") or "ssh-keygen"
    subprocess.run(
        [exe, "-t", "ed25519", "-f", key_path, "-N", "", "-C", "ai-workspace"],
        check=True, capture_output=True, creationflags=FLAGS_NO_WINDOW)
    return key_path, True


def read_pub(key_path):
    pub = expand(key_path) + ".pub"
    if not os.path.exists(pub):
        raise FileNotFoundError("Chave publica nao encontrada: %s" % pub)
    with open(pub, "r", encoding="utf-8") as f:
        return f.read().strip()


def _acrescentar_known_hosts(caminho, linha):
    atual = ""
    if os.path.exists(caminho):
        with open(caminho, "r", encoding="utf-8", errors="replace") as f:
            atual = f.read()
    if linha in atual:
        return False
    with open(caminho, "a", encoding="utf-8", newline="\n") as f:
        if atual and not atual.endswith("\n"):
            f.write("\n")
        f.write(linha + "\n")
    return True


def registrar_host_key(host, cli):
    """Anota a impressao digital do servidor usando a conexao JA aberta.

    Substitui o ssh-keyscan no caminho de instalacao. O keyscan abre uma conexao
    por tipo de chave, ao mesmo tempo; VPS com limite de taxa por IP (fail2ban,
    iptables recent/hashlimit) trata isso como ataque e para de responder por
    alguns minutos — derrubando ate o Termius. Aqui nao ha conexao extra.
    """
    try:
        chave = cli.get_transport().get_remote_server_key()
    except (AttributeError, OSError):
        return False
    porta = int(host.get("port") or 22)
    nome = host["hostname"] if porta == 22 else "[%s]:%d" % (host["hostname"], porta)
    linha = "%s %s %s" % (nome, chave.get_name(), chave.get_base64())
    _acrescentar_known_hosts(known_hosts_path(), linha)
    d = windows_ssh_dir()
    if d:
        _acrescentar_known_hosts(os.path.join(d, "known_hosts"), linha)
    return True


def keyscan(host):
    """Aceita a impressao digital via ssh-keyscan.

    CUIDADO: abre varias conexoes simultaneas. Em servidor com limite de taxa por
    IP isso derruba o nosso IP por minutos. Prefira registrar_host_key(), que usa
    a conexao ja aberta. Mantido so para quem nao tem conexao em maos.
    """
    exe = shutil.which("ssh-keyscan")
    if not exe:
        return False
    try:
        r = subprocess.run(
            [exe, "-p", str(int(host.get("port") or 22)), "-H", host["hostname"]],
            capture_output=True, text=True, timeout=15,
            creationflags=FLAGS_NO_WINDOW)
    except (OSError, subprocess.SubprocessError):
        return False
    linhas = [l for l in (r.stdout or "").splitlines()
              if l.strip() and not l.startswith("#")]
    if not linhas:
        return False
    kh = known_hosts_path()
    atual = ""
    if os.path.exists(kh):
        with open(kh, "r", encoding="utf-8", errors="replace") as f:
            atual = f.read()
    faltando = [l for l in linhas if l not in atual]
    if faltando:
        with open(kh, "a", encoding="utf-8", newline="\n") as f:
            if atual and not atual.endswith("\n"):
                f.write("\n")
            f.write("\n".join(faltando) + "\n")
    return True


def _paramiko():
    try:
        import paramiko
        return paramiko
    except ImportError as exc:
        raise RuntimeError(
            "A biblioteca paramiko nao esta instalada.\n"
            "Instale com:  python -m pip install paramiko") from exc


def connect(host, key_path=None, password=None, timeout=15):
    """Abre um SSHClient conectado. Quem chama fecha."""
    paramiko = _paramiko()
    cli = paramiko.SSHClient()
    try:
        cli.load_system_host_keys()
    except (OSError, ValueError):
        pass
    cli.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    kwargs = dict(hostname=host["hostname"], port=int(host.get("port") or 22),
                  username=host.get("user") or "root", timeout=timeout,
                  banner_timeout=timeout, auth_timeout=timeout)
    if password:
        kwargs.update(password=password, look_for_keys=False, allow_agent=False)
        try:
            cli.connect(**kwargs)
        except paramiko.BadAuthenticationType as exc:
            # Servidor endurecido: sem "password", so "keyboard-interactive" (PAM).
            if "keyboard-interactive" not in (exc.allowed_types or []):
                raise
            cli.close()
            return _connect_interativo(host, password, timeout)
        return cli
    kp = expand(key_path or "")
    if kp and os.path.exists(kp):
        kwargs.update(key_filename=kp)
    kwargs.update(look_for_keys=True, allow_agent=True)
    cli.connect(**kwargs)
    return cli


def _connect_interativo(host, password, timeout):
    """Login por keyboard-interactive respondendo a senha em todo prompt.

    O SSHClient do paramiko nao tenta esse metodo sozinho; entao autentica no
    Transport e o entrega ao SSHClient (exec_command/get_transport seguem iguais).
    """
    paramiko = _paramiko()
    t = paramiko.Transport((host["hostname"], int(host.get("port") or 22)))
    try:
        t.banner_timeout = timeout
        t.start_client(timeout=timeout)
        t.auth_interactive(host.get("user") or "root",
                           lambda _titulo, _instr, prompts: [password] * len(prompts))
    except Exception:
        t.close()
        raise
    cli = paramiko.SSHClient()
    cli._transport = t
    return cli


def explicar_erro(exc, por_senha=False):
    """Erro do paramiko/rede em portugues, com o que fazer em seguida."""
    paramiko = _paramiko()
    if isinstance(exc, paramiko.BadAuthenticationType):
        return ("O servidor nao aceita senha por SSH (aceita so: %s). Use a chave: "
                "instale o servidor com a chave publica escolhida no painel da "
                "Contabo, ou entre pelo console (VNC) e coloque a chave no "
                "authorized_keys." % ", ".join(exc.allowed_types or ["?"]))
    if isinstance(exc, paramiko.BadHostKeyException):
        return ("A impressao digital do servidor MUDOU. E esperado depois de reinstalar o "
                "servidor; se voce nao reinstalou, pode ser alguem se passando por ele: "
                "nao confie. Reinstalou mesmo? Clique em 'Confiar na nova impressao digital'.")
    if isinstance(exc, paramiko.AuthenticationException):
        return ("Senha recusada pelo servidor." if por_senha else
                "A chave deste PC nao esta autorizada no servidor. Instale o "
                "servidor com essa chave no painel da Contabo, ou use "
                "'Instalar chave' (precisa da senha e de login por senha liberado).")
    if isinstance(exc, (TimeoutError, OSError)):
        return ("Sem resposta do servidor (%s). Confira o IP, a porta e o "
                "firewall." % (exc or type(exc).__name__))
    return "%s: %s" % (type(exc).__name__, exc)


def install_key(host, password, key_path):
    """Grava a chave publica no authorized_keys. Pede a senha UMA vez."""
    key_path, criada = ensure_key(key_path)
    pub = read_pub(key_path)
    cli = connect(host, password=password)
    try:
        registrar_host_key(host, cli)
        cmd = (
            "mkdir -p ~/.ssh && chmod 700 ~/.ssh && "
            "touch ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys && "
            "(grep -qxF '%s' ~/.ssh/authorized_keys || "
            "echo '%s' >> ~/.ssh/authorized_keys)"
        ) % (pub, pub)
        _in, out, err = cli.exec_command(cmd, timeout=20)
        rc = out.channel.recv_exit_status()
        erro = (err.read().decode("utf-8", "replace") or "").strip()
    finally:
        cli.close()
    if rc != 0:
        raise RuntimeError("O servidor recusou a instalacao da chave:\n%s"
                           % (erro or "codigo %d" % rc))
    return key_path, criada


def nome_known_hosts(host):
    porta = int(host.get("port") or 22)
    return host["hostname"] if porta == 22 else "[%s]:%d" % (host["hostname"], porta)


def esquecer_host_key(host):
    """Tira o servidor do known_hosts local E do Windows (via WSL).
    ssh-keygen -R cobre entrada com hash e deixa .old de backup.
    Devolve True se havia entrada em qualquer um deles."""
    nome = nome_known_hosts(host)
    achou = False
    caminhos = [known_hosts_path()]
    d = windows_ssh_dir()
    if d:
        caminhos.append(os.path.join(d, "known_hosts"))
    for kh in caminhos:
        if not os.path.exists(kh):
            continue
        r = subprocess.run(["ssh-keygen", "-R", nome, "-f", kh],
                           capture_output=True, text=True, timeout=15)
        saida = (r.stdout + r.stderr).lower()
        achou = achou or ("found" in saida and "not found" not in saida)
    return achou


def test_connection_detalhado(host, key_path, timeout=15):
    """(ok, mensagem, codigo). codigo = "host_key_mudou" quando o servidor foi
    reinstalado (ou trocado); vazio nos demais casos."""
    try:
        cli = connect(host, key_path=key_path, timeout=timeout)
    except Exception as exc:                 # noqa: BLE001 — vira mensagem na tela
        codigo = "host_key_mudou" if isinstance(exc, _paramiko().BadHostKeyException) else ""
        return False, explicar_erro(exc), codigo
    try:
        registrar_host_key(host, cli)
        _in, out, _err = cli.exec_command(
            "hostname; uptime 2>/dev/null | head -1; whoami", timeout=timeout)
        texto = out.read().decode("utf-8", "replace").strip()
    finally:
        cli.close()
    return True, texto or "conectado", ""


def test_connection(host, key_path, timeout=15):
    """(ok, mensagem). Usa a chave — se passar aqui, o terminal tambem passa."""
    ok, msg, _codigo = test_connection_detalhado(host, key_path, timeout)
    return ok, msg
