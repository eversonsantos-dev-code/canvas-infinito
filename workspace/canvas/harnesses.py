"""
harnesses.py — o registro de HARNESSES: em que CLI um agente roda, e como.

Harness e modelo sao escolhas separadas por agente (plano do Orquestrador,
decisao 1). Cada harness declara como lancar com um modelo, como retomar uma
sessao, como se descobre o status, os TIERS (pesado/medio/leve -> modelos
daquele harness) e como recebe instrucoes.

Tres camadas, da mais forte para a mais fraca:
  1. `harnesses.json` na pasta de estado (%APPDATA%\\ClaudeWorkspace) — o que
     ELE editar la sobrepoe tudo; e gerado com os padroes na primeira vez;
  2. PADRAO abaixo — claude (Claude Code: so modelos Claude, pela assinatura)
     e opencode (OpenCode: os outros LLMs, via OpenRouter e cia.);
  3. AUTO-DESCOBERTA — todo perfil de CLI do app (config.json, aba de CLIs) que
     nao tem entrada propria vira um harness GENERICO na hora: lanca pelo
     comando do perfil, status heuristico, sem retomada, instrucao por
     briefing. Um CLI novo (o futuro Soberis Code) aparece no `cw novo` sem
     mexer em codigo; refinar tiers/status e opcional, no harnesses.json.

Regra dele: na CLI do Claude so modelos Claude; noutros harnesses, os outros.
Chaves de provedor vivem na configuracao do proprio harness — nunca aqui.
"""

import json
import os
import subprocess

import core

PADRAO = {
    "claude": {
        "rotulo": "Claude Code",
        "comando": "claude",
        "arg_modelo": "--model {modelo}",
        "arg_retomar": "--resume {id}",
        "arg_continuar": "--continue",
        "status": "hook",
        "so_modelos": "claude",
        "modelos": ["fable", "opus", "sonnet", "haiku"],
        # `fable` e alias oficial do --model (medido em 02-09-2026 na CLI dele).
        "tiers": {"pesado": "fable", "medio": "sonnet", "leve": "haiku"},
        "instrucoes": "skill",
    },
    "opencode": {
        "rotulo": "OpenCode",
        "comando": "opencode",
        "arg_modelo": "--model {modelo}",
        "arg_retomar": "--session {id}",
        "arg_continuar": "--continue",
        "arg_agente": "--agent {agente}",       # aceito no registro; nada o usa desde 20-10-2026
        "status": "plugin",
        "modelos": [],
        "lista_modelos": "opencode models",
        # Sugestao inicial (pergunta 5 do plano): ele ajusta no harnesses.json.
        "tiers": {"pesado": "openrouter/openai/gpt-5", "medio": "openrouter/google/gemini-2.5-pro",
                  "leve": "openrouter/deepseek/deepseek-v3"},
        "instrucoes": "agente",
    },
}


def caminho():
    return os.path.join(os.path.dirname(core.ESTADO_PATH), "harnesses.json")


def _gravar_padrao():
    try:
        os.makedirs(os.path.dirname(caminho()), exist_ok=True)
        tmp = caminho() + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"_ajuda": "Sobrepoe o padrao do canvas. Chave = id do harness (o mesmo id do perfil de CLI do app). "
                                 "Campos: rotulo, comando, arg_modelo ('--model {modelo}'), arg_retomar ('--resume {id}'), "
                                 "arg_continuar, status (hook|plugin|titulo|heuristica), tiers {pesado,medio,leve}, "
                                 "modelos [aliases aceitos], so_modelos ('claude' = recusa outros), instrucoes (skill|agente|briefing), arg_agente ('--agent {agente}'), shell.",
                       "harnesses": PADRAO}, f, ensure_ascii=False, indent=2)
        os.replace(tmp, caminho())
    except OSError:
        pass


def carregar(cfg=None):
    """Registro completo: padrao <- harnesses.json <- auto-descoberta dos perfis de CLI."""
    cfg = cfg or core.config()
    reg = json.loads(json.dumps(PADRAO))
    # Camada 3 primeiro (perfis de CLI do app -> genericos), para que a camada 1
    # (harnesses.json) possa REFINAR um generico sem apagar o comando do perfil.
    for c in cfg.get("clis", []) or []:
        cid = (c.get("id") or "").strip().lower()
        cmd = (c.get("command") or "").strip()
        if not cid or cid in reg or not cmd:
            continue                               # "shell" (comando vazio) nao e harness
        reg[cid] = {"rotulo": c.get("label") or cid, "comando": cmd, "arg_modelo": "", "arg_retomar": "",
                    "arg_continuar": "", "status": "heuristica", "tiers": {}, "modelos": [],
                    "instrucoes": "briefing", "generico": True, "shell": c.get("shell")}
    try:
        with open(caminho(), encoding="utf-8") as f:
            dados = json.load(f)
        for k, v in (dados.get("harnesses") or {}).items():
            if isinstance(v, dict):
                reg[k.lower()] = {**reg.get(k.lower(), {}), **v}
    except (OSError, ValueError):
        _gravar_padrao()
    for k, h in reg.items():
        h.setdefault("id", k)
        h.setdefault("tiers", {})
        h.setdefault("modelos", [])
        h.setdefault("status", "heuristica")
        h.setdefault("instrucoes", "briefing")
    return reg


def obter(nome, cfg=None, exigir_ativo=False):
    """`exigir_ativo` so onde se ABRE agente novo: um harness desligado no gerenciador nao pode
    receber agente, mas painel que JA existe continua sendo lido normalmente (retomada, leitura
    de config) — desligar nao pode quebrar o que esta rodando."""
    reg = carregar(cfg)
    h = reg.get((nome or "").strip().lower())
    if not h:
        raise ValueError("harness desconhecido: %r (tem: %s)" % (nome, ", ".join(sorted(reg))))
    if not h.get("comando"):
        raise ValueError("harness %s sem `comando` (defina em harnesses.json ou crie o perfil de CLI no app)" % nome)
    if exigir_ativo and not ativo(h):
        raise ValueError("a CLI %s esta DESLIGADA no gerenciador de CLIs; ligue antes de abrir agente nela"
                         % (h.get("rotulo") or nome))
    return h


def resolver_modelo(h, pedido):
    """Tier (pesado/medio/leve) vira o modelo do harness; alias/nome passa como
    esta. Harness com `so_modelos: claude` recusa o que nao e Claude."""
    p = (pedido or "").strip()
    if not p:
        return None
    if p.lower() in (h.get("tiers") or {}):
        return h["tiers"][p.lower()]
    if h.get("so_modelos") == "claude":
        aceitos = [m.lower() for m in h.get("modelos", [])]
        if p.lower() in aceitos or p.lower().startswith("claude"):
            return p
        raise ValueError("na CLI do Claude so modelos Claude (%s); para outros LLMs use --harness opencode"
                         % ", ".join(h.get("modelos", [])))
    if not h.get("arg_modelo"):
        raise ValueError("o harness %s nao aceita escolher modelo (defina arg_modelo em harnesses.json)" % h.get("rotulo", h.get("id")))
    return p


def tier_de(h, modelo):
    if not modelo:
        return None
    for tier, m in (h.get("tiers") or {}).items():
        if m == modelo:
            return tier
    return None


def comando_lancamento(h, modelo):
    """Comando do harness com o modelo (`arg_modelo`)."""
    cmd = h.get("comando") or ""
    if modelo and h.get("arg_modelo"):
        cmd = "%s %s" % (cmd, h["arg_modelo"].format(modelo=modelo))
    return cmd


def comando_retomada(h, comando_atual, session_id):
    """`comando_atual` (com flags extras, ex.: --model x) + a flag de retomada do
    harness. Sem flag de retomada -> None (painel novo + briefing)."""
    base = (comando_atual or h.get("comando") or "").strip()
    if session_id and h.get("arg_retomar"):
        return "%s %s" % (base, h["arg_retomar"].format(id=session_id))
    if h.get("arg_continuar"):
        return "%s %s" % (base, h["arg_continuar"])
    return None


# ----------------------------------------------- gerenciar CLIs (Demanda 4, fatia 4)
# Ate aqui o registro era so LEITURA: para cadastrar ou refinar um harness era preciso editar
# `harnesses.json` na mao — e foi por isso que Gemini e Grok ficaram genericos (sem tiers, sem
# flag de modelo, status estimado) e "nao funcionaram". Daqui para baixo da para gerenciar:
# verificar se a CLI existe de verdade, cadastrar, editar, desligar sem apagar, e remover.

CAMPOS_EDITAVEIS = ("rotulo", "comando", "arg_modelo", "arg_retomar", "arg_continuar", "arg_agente",
                    "status", "modelos", "tiers", "so_modelos", "instrucoes", "lista_modelos", "shell", "ativo")
STATUS_VALIDOS = ("hook", "plugin", "titulo", "heuristica")
INSTRUCOES_VALIDAS = ("skill", "agente", "briefing")


def _ler_arquivo():
    try:
        with open(caminho(), encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict):
            d.setdefault("harnesses", {})
            return d
    except (OSError, ValueError):
        pass
    return {"harnesses": {}}


def _gravar_arquivo(d):
    os.makedirs(os.path.dirname(caminho()), exist_ok=True)
    tmp = caminho() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=2)
    os.replace(tmp, caminho())


def verificar(h, timeout=20):
    """A CLI existe MESMO nesta maquina? Devolve {executavel, caminho, versao, erro}.
    E a diferenca entre 'esta registrado' e 'da para usar' — Gemini e Grok estavam registrados."""
    import shutil
    import shlex
    cmd = (h.get("comando") or "").strip()
    # PowerShell invoca caminhos entre aspas com &: ele nao e o executavel.
    # posix=False preserva as barras dos caminhos Windows.
    invocacao = cmd[1:].lstrip() if cmd.startswith("&") else cmd
    try:
        partes = shlex.split(invocacao, posix=False)
    except ValueError:
        return {"id": h.get("id"), "comando": cmd, "executavel": False,
                "caminho": None, "versao": None, "erro": "comando com aspas nao fechadas"}
    exe = partes[0].strip('\"\'') if partes else ""
    achado = shutil.which(exe) if exe else None
    out = {"id": h.get("id"), "comando": cmd, "executavel": bool(achado), "caminho": achado,
           "versao": None, "erro": None}
    if not exe:
        out["erro"] = "sem comando definido"
        return out
    if not achado:
        out["erro"] = "%s nao esta no PATH desta maquina" % exe
        return out
    try:
        r = subprocess.run([achado, "--version"], capture_output=True, text=True, timeout=timeout,
                           encoding="utf-8", errors="replace")
        linha = ((r.stdout or "") + (r.stderr or "")).strip().splitlines()
        out["versao"] = linha[0][:80] if linha else None
    except (OSError, subprocess.SubprocessError) as exc:
        out["erro"] = "nao respondeu a --version: %s" % type(exc).__name__
    return out


def salvar(nome, dados, cfg=None):
    """Cadastra ou edita um harness em `harnesses.json` (a camada que sobrepoe tudo).
    Valida o essencial e devolve a entrada como ela fica DEPOIS de fundir as camadas."""
    nid = (nome or "").strip().lower()
    if not nid or not nid.replace("-", "").replace("_", "").isalnum():
        raise ValueError("id invalido: %r (use letras, numeros, - e _)" % nome)
    d = dict(dados or {})
    limpo = {k: v for k, v in d.items() if k in CAMPOS_EDITAVEIS}
    if "status" in limpo and limpo["status"] not in STATUS_VALIDOS:
        raise ValueError("status invalido: %r (tem: %s)" % (limpo["status"], ", ".join(STATUS_VALIDOS)))
    if "instrucoes" in limpo and limpo["instrucoes"] not in INSTRUCOES_VALIDAS:
        raise ValueError("instrucoes invalido: %r (tem: %s)" % (limpo["instrucoes"], ", ".join(INSTRUCOES_VALIDAS)))
    if "tiers" in limpo and not isinstance(limpo["tiers"], dict):
        raise ValueError("tiers tem de ser um objeto {pesado, medio, leve}")
    if "modelos" in limpo and not isinstance(limpo["modelos"], list):
        raise ValueError("modelos tem de ser uma lista")
    reg = carregar(cfg)
    novo = nid not in reg
    if novo and not (limpo.get("comando") or "").strip():
        raise ValueError("uma CLI nova precisa do `comando` (o executavel que sobe o agente)")
    arq = _ler_arquivo()
    atual = dict(arq["harnesses"].get(nid) or {})
    atual.update(limpo)
    arq["harnesses"][nid] = atual
    _gravar_arquivo(arq)
    reg = carregar(cfg)
    return {"id": nid, "novo": novo, "harness": reg.get(nid)}




def remover(nome, cfg=None):
    """Tira a entrada do `harnesses.json`. O que veio do PADRAO ou de um perfil de CLI do app
    VOLTA ao original em vez de sumir — e o unico jeito honesto de dizer isso e dizendo."""
    nid = (nome or "").strip().lower()
    arq = _ler_arquivo()
    tinha = nid in arq["harnesses"]
    arq["harnesses"].pop(nid, None)
    _gravar_arquivo(arq)
    reg = carregar(cfg)
    return {"id": nid, "removido_do_arquivo": tinha, "ainda_existe": nid in reg,
            "harness": reg.get(nid),
            "motivo": ("volta ao padrao do canvas ou ao perfil de CLI do app" if nid in reg else None)}


def ativo(h):
    return h.get("ativo", True) is not False


