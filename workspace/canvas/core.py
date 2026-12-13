"""
core.py — ponte entre o canvas e o que o app ja sabe.

Nao redescobre projeto nem host: le o mesmo `config.json` e `hosts.json` que a
GUI Tkinter usa hoje, pelas funcoes que ja estao testadas em
`base.py` e `ssh_hosts.py`. Somente LEITURA — o canvas nunca
escreve no config do app.

O layout do canvas (posicao, tamanho, terminais) vai para um arquivo PROPRIO,
`canvas.json`, na mesma pasta. Mesma decisao que separou `hosts.json` do
`config.json` em 29-08: o config esta validado em uso e nao se mistura com
schema novo.
"""

import json
import os
import re
import sys
import tempfile

_AQUI = os.path.dirname(os.path.abspath(__file__))
_PAI = os.path.dirname(_AQUI)                    # .../workspace
if _PAI not in sys.path:
    sys.path.insert(0, _PAI)

import base as cw                                 # noqa: E402
import ssh_hosts                                 # noqa: E402


def pasta_estado():
    """Onde vivem canvas.json, notas/, sessoes/, rascunhos/ e daemon.json.

    `CW_PASTA_ESTADO` no ambiente troca a pasta inteira. E o que deixa um teste
    subir o DAEMON (processo separado, que nao enxerga o `core.ESTADO_PATH`
    remendado em memoria) numa pasta isolada — sem isso o daemon de teste
    gravaria por cima do canvas.json real e roubaria o daemon.json dele."""
    return os.environ.get("CW_PASTA_ESTADO") or cw.config_dir()


ESTADO_PATH = os.path.join(pasta_estado(), "canvas.json")

ESTADO_VAZIO = {
    "versao": 1,
    "vista": {"x": 0, "y": 0, "zoom": 1.0},
    "paineis": [],
    # Tamanho (e fonte) que os PROXIMOS paineis herdam — o ultimo que o usuario
    # ajustou. E o que faz "trabalhar sempre em tamanhos bons" nao depender de
    # redimensionar cada painel novo na mao.
    "padrao": {},
    # Projetos/servidores abertos por ultimo, mais recente primeiro (max 30).
    "recentes": [],
}


# ------------------------------------------------------------------ leitura

def config():
    """O config.json do app. `CW_CONFIG_JSON` no ambiente sobrepoe chaves (os
    testes usam para acrescentar perfis de CLI sem tocar no config real dele)."""
    cfg = cw.load_config()
    extra = os.environ.get("CW_CONFIG_JSON")
    if extra:
        try:
            with open(extra, encoding="utf-8") as f:
                cfg = {**cfg, **json.load(f)}
        except (OSError, ValueError):
            pass
    return cfg


# Pastas que o scan do app antigo devolve como "projeto" mas que ninguem abre
# como projeto: lixo de ferramenta, cache, saida do graphify, e as pastas de
# idioma (de/es/fr/zh-CN...) que o LibreHardwareMonitor espalha. E uma lista do
# CANVAS — o `ignore` do config dele nao foi mexido (pendencia nao confirmada).
OCULTAR_NOMES = {"_onedrive_removal_backup", "graphify-out", "raw", "cache",
                 "__pycache__", "node_modules", ".git", "dist", "build", "tmp", "temp"}
_LOCALE = re.compile(r"^[a-z]{2}(-[A-Za-z]{2,5})?$")


def eh_lixo(caminho):
    nome = os.path.basename(caminho.rstrip("\\/"))
    return (nome in OCULTAR_NOMES or nome.startswith((".", "_"))
            or bool(_LOCALE.match(nome)))


def projetos(cfg=None):
    """Projetos locais, sem o lixo, cada um com a CLI que o app antigo abriria
    para ele (`cli_for_path`: excecao salva em `project_cli`, senao a ativa)."""
    cfg = cfg or config()
    out = []
    for caminho in cw.scan_projects(cfg):
        if eh_lixo(caminho):
            continue
        out.append({
            "id": "p:" + caminho,
            "tipo": "local",
            "nome": cw.slugificar(os.path.basename(caminho.rstrip("\\/")), "")
                    or os.path.basename(caminho.rstrip("\\/")),
            "rotulo": os.path.basename(caminho.rstrip("\\/")),
            "caminho": caminho,
            "cli_id": (cw.cli_for_path(cfg, caminho) or {}).get("id"),
        })
    return out


def _lista_hosts(cfg):
    """`load_hosts_list` devolve a TUPLA (dados, hosts) — iterar o retorno cru
    entrega a tupla, nao os servidores."""
    _dados, hs = cw.load_hosts_list(cfg)
    return hs


def hosts(cfg=None):
    """Servidores da central HOSTS/VPS — entram no canvas como painel de SSH."""
    cfg = cfg or config()
    out = []
    for h in _lista_hosts(cfg):
        out.append({
            "id": "h:" + str(h.get("id") or h.get("label")),
            "tipo": "servidor",
            "nome": h.get("label", "servidor"),
            "rotulo": h.get("label", "servidor"),
            "alvo": ssh_hosts.ssh_target(h),
            "caminho": h.get("remote_path") or "~",
        })
        # Projetos mapeados do servidor (mapa_servidores.py): um item por pasta, em tmux.
        hid = str(h.get("id") or h.get("label"))
        for p in _projetos_mapeados(hid):
            out.append({
                "id": "h:%s|%s" % (hid, p["caminho"]), "tipo": "servidor",
                "nome": p["nome"], "rotulo": "%s › %s" % (h.get("label", "servidor"), p["nome"]),
                "alvo": ssh_hosts.ssh_target(h), "caminho": "~",
                "host_id": "h:" + hid, "remoto": p["caminho"], "tmux": p.get("sessao") or "",
            })
    return out


def _projetos_mapeados(host_id):
    try:
        import mapa_servidores
        return mapa_servidores.projetos_de(host_id)
    except Exception:                                       # noqa: BLE001  mapa e enfeite: nunca derruba o menu
        return []


def clis(cfg=None):
    """Perfis de CLI (claude, opencode, terminal puro...) como a GUI define,
    marcando qual e a ATIVA (`active_cli` do config)."""
    cfg = cfg or config()
    ativa = (cw.active_cli(cfg) or {}).get("id")
    out = []
    for c in cfg.get("clis", []):
        out.append({
            "id": c.get("id"),
            "rotulo": c.get("label") or c.get("id"),
            "comando": c.get("command", ""),
            "shell": c.get("shell") or cfg.get("shell") or "bash",
            "ativa": c.get("id") == ativa,
        })
    return out


def comando_ssh(host_id, cfg=None):
    """Linha de comando de SSH de um host, reaproveitando o quoting ja testado
    da GUI (`host_command`) — o quoting de SSH no PowerShell ja custou uma
    sessao inteira, nao se reescreve aqui."""
    cfg = cfg or config()
    for h in _lista_hosts(cfg):
        if "h:" + str(h.get("id") or h.get("label")) == host_id:
            return cw.host_command(h, cw.host_action(cfg, h), cfg)
    return None


# ------------------------------------------------------------------ estado

def _ler_json(caminho):
    with open(caminho, encoding="utf-8") as f:
        return json.load(f)


def ler_estado(arquivo=None):
    """Le o layout; se o arquivo principal estiver corrompido (queda de energia
    no meio de uma gravacao, disco cheio), cai para o `.bak` — a gravacao
    anterior integra — em vez de abrir o app vazio. `arquivo`: o canvas.json de
    outra AREA de trabalho (areas.py); sem ele, o principal."""
    arquivo = arquivo or ESTADO_PATH
    d = None
    for caminho in (arquivo, arquivo + ".bak"):
        try:
            d = _ler_json(caminho)
            break
        except (OSError, ValueError):
            continue
    if d is None:
        return json.loads(json.dumps(ESTADO_VAZIO))
    base = json.loads(json.dumps(ESTADO_VAZIO))
    base.update({k: v for k, v in d.items() if k in base})
    return base


def gravar_estado(d, arquivo=None):
    """Grava por arquivo temporario + replace.

    Escrever por cima do arquivo bom deixa layout corrompido se o processo cair
    no meio — e ai o usuario abre o app e perde a organizacao inteira, que e
    justamente o que a Fase 2 promete guardar. `arquivo`: o canvas.json de outra
    AREA (areas.py); sem ele, o principal.
    """
    arquivo = arquivo or ESTADO_PATH
    os.makedirs(os.path.dirname(arquivo), exist_ok=True)
    limpo = json.loads(json.dumps(ESTADO_VAZIO))
    for k in limpo:
        if k in d:
            limpo[k] = d[k]
    # O arquivo atual, se for JSON valido, vira o .bak ANTES de ser substituido:
    # e ele que salva o layout se a energia cair no meio desta gravacao.
    try:
        _ler_json(arquivo)
        import shutil
        shutil.copyfile(arquivo, arquivo + ".bak")
    except (OSError, ValueError):
        pass
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(arquivo), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(limpo, f, ensure_ascii=False, indent=1)
        os.replace(tmp, arquivo)
    except Exception:                                       # noqa: BLE001
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return limpo
