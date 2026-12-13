"""
hooks.py — instala (e mantem) o hook de status do canvas no settings.json do Claude Code.

    python hooks.py --status       # o que esta instalado, evento a evento
    python hooks.py --instalar     # instala/atualiza (backup antes; idempotente)
    python hooks.py --remover      # tira SO o nosso hook; o resto fica intacto

O daemon chama `instalar()` ao subir, entao o hook sempre aponta para o caminho
atual de `hook_status.py` — se a pasta do projeto mudar, o proximo daemon
conserta. Reconcilia: os hooks que ja existem (memoria, claude-mem, o que for)
nao sao tocados; o nosso e identificado pelo nome do script no comando e e
sempre UM por evento.

Caminho do settings: `~/.claude/settings.json`, ou `CW_SETTINGS` no ambiente
(os testes apontam para um arquivo isolado — o daemon de teste NAO pode mexer
no settings real).

Caminhos no `command` vao com BARRA NORMAL: o Claude Code roda hooks num shell
POSIX (Git Bash) mesmo no Windows, e barra invertida some la (licao L013).
"""

import json
import os
import shutil
import sys
import tempfile
import time

_AQUI = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(_AQUI, "hook_status.py")          # a FONTE, versionada com o projeto
MARCA = "hook_status.py"

# 06-09-2026, duas vezes: a pasta do projeto sumiu e o `settings.json` GLOBAL continuou
# apontando para dentro dela. Hook de PreToolUse que nao roda barra Bash, Read, Glob e Write
# em TODOS os 54 projetos — o Claude Code morre inteiro por causa de um arquivo de um projeto.
# Por isso o settings aponta para uma COPIA fora do repo: apagar o projeto passa a ser um
# problema do projeto. A copia se refaz a cada `instalar()` (o daemon chama ao subir), entao
# ela nunca fica velha. `CW_HOOK_DIR` isola isso nos testes.
def pasta_instalada():
    return os.environ.get("CW_HOOK_DIR") or os.path.join(os.path.expanduser("~"), ".claude", "canvas")


def script_instalado():
    return os.path.join(pasta_instalada(), "hook_status.py")


def publicar():
    """Copia `hook_status.py` para o caminho estavel. Devolve o caminho publicado (ou a
    fonte, se a copia falhar — melhor um hook apontando para o repo do que nenhum)."""
    destino = script_instalado()
    try:
        os.makedirs(os.path.dirname(destino), exist_ok=True)
        shutil.copyfile(SCRIPT, destino)
        return destino
    except OSError:
        return SCRIPT

# Evento -> matcher. None = evento sem matcher; "*" = toda ferramenta.
EVENTOS = {
    "SessionStart": None,
    "UserPromptSubmit": None,
    "PreToolUse": "*",
    "PostToolUse": "*",
    "PostToolUseFailure": "*",
    "PermissionRequest": "*",
    "Notification": None,
    "PreCompact": None,
    "Stop": None,
    "StopFailure": None,
    "SessionEnd": None,
}
TIMEOUT = 5


def caminho_settings():
    return os.environ.get("CW_SETTINGS") or os.path.join(os.path.expanduser("~"), ".claude", "settings.json")


def _barra_normal(p):
    return p.replace("\\", "/")


def comando():
    """`python -I -S hook_status.py`: interprete por caminho explicito (o `python`
    do PATH pode nao ser o do venv), isolado e sem site — sobe em ~30ms."""
    exe = sys.executable
    # O caminho e o da COPIA fora do repo (ver `publicar`), nunca o do arquivo no projeto.
    return '"%s" -I -S "%s"' % (_barra_normal(exe), _barra_normal(script_instalado()))


def _nosso(h):
    return isinstance(h, dict) and MARCA in str(h.get("command") or "")


def ler(caminho=None):
    caminho = caminho or caminho_settings()
    try:
        with open(caminho, encoding="utf-8") as f:
            texto = f.read()
    except OSError:
        return {}, None
    return (json.loads(texto) if texto.strip() else {}), texto


def _gravar(caminho, dados, texto_antigo, backup):
    os.makedirs(os.path.dirname(caminho), exist_ok=True)
    bkp = None
    if backup and texto_antigo is not None:
        bkp = "%s.bkp-canvas-%s" % (caminho, time.strftime("%Y%m%d-%H%M%S"))
        shutil.copyfile(caminho, bkp)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(caminho), suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(dados, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, caminho)
    return bkp


def _tirar_nosso(hooks):
    """Remove o nosso hook de todos os grupos de todos os eventos; devolve quantos saiu."""
    tirados = 0
    for ev in list(hooks.keys()):
        grupos = hooks.get(ev)
        if not isinstance(grupos, list):
            continue
        for g in grupos:
            if not isinstance(g, dict):
                continue
            antes = len(g.get("hooks") or [])
            g["hooks"] = [h for h in (g.get("hooks") or []) if not _nosso(h)]
            tirados += antes - len(g["hooks"])
        hooks[ev] = [g for g in grupos if not isinstance(g, dict) or g.get("hooks")]
        if not hooks[ev]:
            del hooks[ev]
    return tirados


# SINCRONO de proposito. Medido em 02-09-2026 com `claude -p`: com `"async": true`
# o Claude Code adia os hooks e MATA o de SessionEnd ao sair (o canvas ficava
# achando que o claude ainda estava la); sincrono, os quatro eventos chegam na
# ordem. O hook custa ~60ms (python -I -S + um POST local) — o que o claude espera.
ASYNC = False


def instalar(caminho=None, backup=True, async_=None):
    caminho = caminho or caminho_settings()
    async_ = ASYNC if async_ is None else async_
    dados, texto = ler(caminho)
    if not isinstance(dados, dict):
        raise ValueError("settings.json nao e um objeto JSON")
    antes = json.dumps(dados, sort_keys=True)
    hooks = dados.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise ValueError("'hooks' no settings.json nao e um objeto")
    _tirar_nosso(hooks)
    publicado = publicar()                      # a copia estavel ANTES de o settings apontar para ela
    cmd = comando()
    for ev, matcher in EVENTOS.items():
        # timeout e o teto: se o daemon nao responder, o hook ja desiste em 1,5s
        # por conta propria (hook_status.py) e sai 0 — nunca trava o claude.
        h = {"type": "command", "command": cmd, "timeout": TIMEOUT}
        if async_:
            h["async"] = True
        grupo = {"hooks": [h]}
        if matcher is not None:
            grupo = {"matcher": matcher, **grupo}
        hooks.setdefault(ev, []).append(grupo)
    alterado = json.dumps(dados, sort_keys=True) != antes
    bkp = _gravar(caminho, dados, texto, backup) if alterado else None
    return {"alterado": alterado, "caminho": caminho, "backup": bkp, "comando": cmd,
            "script": publicado, "eventos": list(EVENTOS.keys())}


def remover(caminho=None, backup=True):
    caminho = caminho or caminho_settings()
    dados, texto = ler(caminho)
    if not isinstance(dados, dict) or not isinstance(dados.get("hooks"), dict):
        return {"alterado": False, "caminho": caminho, "tirados": 0}
    tirados = _tirar_nosso(dados["hooks"])
    if not dados["hooks"]:
        del dados["hooks"]
    bkp = _gravar(caminho, dados, texto, backup) if tirados else None
    return {"alterado": bool(tirados), "caminho": caminho, "tirados": tirados, "backup": bkp}


def status(caminho=None):
    """{evento: comando instalado ou None} para os eventos que nos interessam,
    e `outros`: eventos alheios em que o nosso hook aparece (nao deveria)."""
    caminho = caminho or caminho_settings()
    dados, _ = ler(caminho)
    hooks = dados.get("hooks", {}) if isinstance(dados, dict) else {}
    out = {"caminho": caminho, "eventos": {}, "outros": []}
    for ev, grupos in (hooks.items() if isinstance(hooks, dict) else []):
        for g in grupos or []:
            for h in (g.get("hooks") or []) if isinstance(g, dict) else []:
                if _nosso(h):
                    if ev in EVENTOS:
                        out["eventos"][ev] = h.get("command")
                    else:
                        out["outros"].append(ev)
    for ev in EVENTOS:
        out["eventos"].setdefault(ev, None)
    out["completo"] = all(out["eventos"].values()) and all(
        c == comando() for c in out["eventos"].values())
    return out


# ------------------------------------------------- plugin do OpenCode

# O equivalente do hook para o OpenCode: `plugins/cw-status.js` copiado para
# ~/.config/opencode/plugins/ (auto-carregado pelo OpenCode). So se o OpenCode
# esta configurado na maquina; em teste, `CW_OPENCODE_CONFIG` aponta a pasta.
PLUGIN_OPENCODE = os.path.join(_AQUI, "plugins", "cw-status.js")


def pasta_opencode():
    return os.environ.get("CW_OPENCODE_CONFIG") or os.path.join(os.path.expanduser("~"), ".config", "opencode")


def instalar_plugin_opencode():
    base = pasta_opencode()
    if not os.path.isdir(base):
        return {"instalado": False, "motivo": "OpenCode nao configurado (%s nao existe)" % base}
    with open(PLUGIN_OPENCODE, encoding="utf-8") as f:
        conteudo = f.read()
    destino_dir = os.path.join(base, "plugins")
    os.makedirs(destino_dir, exist_ok=True)
    destino = os.path.join(destino_dir, "cw-status.js")
    bkp = None
    try:
        with open(destino, encoding="utf-8") as f:
            if f.read() == conteudo:
                return {"instalado": True, "alterado": False, "caminho": destino}
        bkp = "%s.bkp-%s" % (destino, time.strftime("%Y%m%d-%H%M%S"))
        shutil.copyfile(destino, bkp)
    except OSError:
        pass
    tmp = destino + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(conteudo)
    os.replace(tmp, destino)
    return {"instalado": True, "alterado": True, "caminho": destino, "backup": bkp}




def main(argv):
    import argparse
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--status", action="store_true")
    g.add_argument("--instalar", action="store_true")
    g.add_argument("--remover", action="store_true")
    a = ap.parse_args(argv)
    if a.status:
        s = status()
        print("settings:", s["caminho"])
        for ev, c in s["eventos"].items():
            print("  %-20s %s" % (ev, "OK" if c else "--"))
        print("completo:", s["completo"], "| em eventos alheios:", s["outros"] or "nenhum")
        return 0
    r = instalar() if a.instalar else remover()
    print(json.dumps(r, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
