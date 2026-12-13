"""
server.py — motor do Claude Workspace: terminais, dados e estado do canvas.

Escuta SO em 127.0.0.1, em porta efemera, e exige um token gerado na hora:
nada fica exposto na rede e nenhum outro processo adivinha a URL.

O PTY local e um PTY Unix (`pty_unix.py`, so biblioteca padrao).
O PTY remoto e um `ssh` rodando dentro de um PTY local, entao painel de projeto
e painel de servidor falam exatamente o mesmo protocolo.

SESSAO SOBREVIVE A JANELA. A sessao vive aqui, indexada pelo `terminal_id`
do painel, com um pedaco do historico guardado. Este modulo roda num DAEMON
proprio (`daemon.py`), separado da janela: fechar e reabrir a janela, ou
recarregar a pagina, reata no MESMO processo e repinta o que passou. Os
processos so morrem quando o daemon e parado de proposito (`/api/daemon/parar`,
botao "Encerrar tudo", `app_canvas.py --parar`) ou quando o Windows desliga.
Nesses casos vale a protecao contra queda: a tela gravada em disco volta como
"sessao anterior" e o `claude` retoma com `--continue`.
"""

import asyncio
import hashlib
import json
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time

from fastapi import (FastAPI, HTTPException, Query, Request, WebSocket,
                     WebSocketDisconnect)
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

if os.name == "nt":
    from pty_windows import PtyProcess
else:
    from pty_unix import PtyProcess

import core
import harnesses
import areas
import mapa_servidores
import sync
import contextvars

UI_DIR =os.path.join(os.path.dirname(os.path.abspath(__file__)), "ui")
BIN_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bin")

# Token desta execucao. Morre com o processo.
TOKEN = secrets.token_urlsafe(32)

LEITURA = 65536          # bytes por leitura do PTY
PADRAO = (30, 100)       # (linhas, colunas) ate o primeiro resize do cliente
HISTORICO = 256 * 1024   # quanto de saida guardar por sessao, para repintar


# No Linux o PTY e terminal de controle do filho: ^C vira SIGINT sem configuracao extra.
CTRL_C_OK = True


def porta_livre():
    """Porta efemera dada pelo proprio SO — nunca uma porta fixa e conhecida."""
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    porta = s.getsockname()[1]
    s.close()
    return porta


def _confere(token):
    # compare_digest: comparacao em tempo constante, nao vaza o token por timing.
    if not token or not secrets.compare_digest(token, TOKEN):
        raise HTTPException(status_code=401, detail="token invalido")


app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

# Estatico e codigo publico: sem token, de proposito. O token protege o que
# EXECUTA (o WebSocket do PTY) e o que ENTREGA DADO (as rotas /api). Uma tag
# `<script src="...">` nao tem como carregar o token junto — exigir token aqui
# devolvia 403 para o proprio script da pagina, e a janela abria em branco sem
# erro visivel. Pego pelo `t0_estaticos`.
app.mount("/vendor", StaticFiles(directory=os.path.join(UI_DIR, "vendor")),
          name="vendor")
# Design system (fontes, tokens, tema do xterm, icones): copia de docs/design-system/, publica como o vendor.
app.mount("/ds", StaticFiles(directory=os.path.join(UI_DIR, "ds")), name="ds")


@app.get("/")
def index(t: str = Query(default="")):
    _confere(t)
    return FileResponse(os.path.join(UI_DIR, "canvas.html"))


@app.get("/app.js")
def appjs():
    return FileResponse(os.path.join(UI_DIR, "app.js"), media_type="text/javascript")


@app.get("/canvas.js")
def canvasjs():
    return FileResponse(os.path.join(UI_DIR, "canvas.js"), media_type="text/javascript")


@app.get("/term.js")
def termjs():
    return FileResponse(os.path.join(UI_DIR, "term.js"), media_type="text/javascript")


# ------------------------------------------------- areas de trabalho (03-09)
# A area de cada requisicao: `?area=` (a janela sempre manda), senao a area do painel de
# ORIGEM do `cw` (`?origem=`), senao a principal. Fica num ContextVar:
# `ler_agentes()`, `arestas()` e o estado leem dali sem cada rota precisar repassar.
AREA_ATUAL = contextvars.ContextVar("cw_area", default=None)


def area_atual():
    return AREA_ATUAL.get() or areas.PRINCIPAL


def area_do_painel(terminal_id):
    s = SESSOES.get(terminal_id or "")
    if s is not None and getattr(s, "area", None):
        return s.area
    return areas.area_do_painel(terminal_id) if terminal_id else None


@app.middleware("http")
async def _area_da_requisicao(request, call_next):
    qs = request.query_params
    a = (qs.get("area") or "").strip()
    if not a:
        o = (qs.get("origem") or "").strip()
        a = (area_do_painel(o) if o else None) or areas.PRINCIPAL
    if not areas.existe(a):
        return JSONResponse({"detail": "area desconhecida: %s" % a}, status_code=404)
    AREA_ATUAL.set(a)
    return await call_next(request)


@app.middleware("http")
async def _sem_cache_na_ui(request, call_next):
    """JS e HTML nossos saem com `Cache-Control: no-cache`: o WebView2 revalida por ETag a cada
    carga em vez de reaproveitar por heuristica (03-09-2026: o daemon reiniciou com o T5, o
    HTML veio novo e o painel.js veio do cache — o botao Cenarios "nao fazia nada"). Vendor
    (xterm, monaco) continua em cache normal: nao muda."""
    resp = await call_next(request)
    caminho = request.url.path
    # `.css` entrou em 08-09-2026 junto com /ui/design.css: folha nossa cai na MESMA
    # armadilha do JS — HTML novo com CSS velho do cache e uma tela "que nao mudou".
    if not caminho.startswith("/vendor/") and (caminho.endswith(".js") or caminho.endswith(".html")
                                               or caminho.endswith(".css") or caminho == "/"):
        resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.get("/ui/{arquivo}")
def ui_estatico(arquivo: str):
    """Arquivos da pasta ui/ (js, css, html de teste). Sem token, mesma regra do
    /app.js: codigo publico. Sem `..` e sem subpasta — vendor tem rota propria."""
    if "/" in arquivo or "\\" in arquivo or arquivo.startswith("."):
        raise HTTPException(status_code=404)
    caminho = os.path.join(UI_DIR, arquivo)
    if not os.path.isfile(caminho):
        raise HTTPException(status_code=404)
    tipo = {"js": "text/javascript", "css": "text/css", "html": "text/html"}.get(
        arquivo.rsplit(".", 1)[-1], "application/octet-stream")
    return FileResponse(caminho, media_type=tipo)


@app.get("/saude")
def saude(t: str = Query(default="")):
    _confere(t)
    # "parando": ja recebeu /api/daemon/parar e esta morrendo (ate 4s). Quem
    # descobre daemon (daemon.descobrir) so aceita "ok" — senao o launcher
    # reatava num servidor em agonia em vez de subir outro.
    return PlainTextResponse("parando" if PARANDO else "ok")


# ------------------------------------------------------------------- API

@app.get("/api/dados")
def api_dados(t: str = Query(default="")):
    """Tudo que o canvas precisa para montar o menu de "adicionar painel"."""
    _confere(t)
    cfg = core.config()
    return {"projetos": core.projetos(cfg), "hosts": core.hosts(cfg), "clis": core.clis(cfg)}


@app.post("/api/servidores/mapear")
async def api_servidores_mapear(req: Request, t: str = Query(default="")):
    """Le por SSH as pastas de projeto dos servidores configurados (servidores.json). Corpo opcional: {host}."""
    _confere(t)
    try:
        c = await req.json()
    except ValueError:
        c = {}
    host = (c or {}).get("host") if isinstance(c, dict) else None
    resultado = await asyncio.get_running_loop().run_in_executor(None, mapa_servidores.mapear_todos, host)
    return {"resultado": resultado}


@app.get("/api/areas")
def api_areas(t: str = Query(default="")):
    """As areas de trabalho (id, nome, caminho) e qual esta ativa na janela."""
    _confere(t)
    out = []
    for a in areas.lista():
        est = areas.ler_estado(a["id"])
        vivos = sum(1 for tid, s in SESSOES.items() if s.vivo() and getattr(s, "area", areas.PRINCIPAL) == a["id"])
        aguardando = sum(1 for tid, s in SESSOES.items() if getattr(s, "area", areas.PRINCIPAL) == a["id"] and (s.agente or {}).get("estado") == "aguardando")
        out.append({**a, "paineis": len(est.get("paineis", [])), "vivos": vivos, "aguardando": aguardando})
    return {"areas": out, "ativa": areas.ativa()}


@app.post("/api/areas")
async def api_area_criar(req: Request, t: str = Query(default="")):
    _confere(t)
    try:
        c = await req.json()
    except ValueError:
        c = {}
    c = c if isinstance(c, dict) else {}
    try:
        a = areas.criar(c.get("nome"), c.get("caminho"))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    emitir("areas", {"acao": "criar", "area": a["id"]})
    return a


@app.post("/api/areas/ativa")
async def api_area_ativa(req: Request, t: str = Query(default="")):
    _confere(t)
    try:
        c = await req.json()
    except ValueError:
        c = {}
    return {"ativa": areas.definir_ativa((c or {}).get("area") or areas.PRINCIPAL)}


@app.post("/api/areas/ordem")
async def api_area_ordem(req: Request, t: str = Query(default="")):
    """Arrastar as abas: grava a nova ordem (lista de ids)."""
    _confere(t)
    try:
        c = await req.json()
    except ValueError:
        c = {}
    o = (c or {}).get("ordem") if isinstance(c, dict) else None
    if not isinstance(o, list):
        raise HTTPException(status_code=400, detail="ordem deve ser uma lista de ids")
    r = areas.reordenar(o)
    emitir("areas", {"acao": "ordem"})
    return {"ordem": r}


@app.patch("/api/areas/{area_id}")
async def api_area_renomear(area_id: str, req: Request, t: str = Query(default="")):
    _confere(t)
    try:
        c = await req.json()
    except ValueError:
        c = {}
    try:
        a = areas.renomear(area_id, (c or {}).get("nome") if isinstance(c, dict) else None)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    emitir("areas", {"acao": "renomear", "area": area_id})
    return a


@app.delete("/api/areas/{area_id}")
def api_area_remover(area_id: str, t: str = Query(default="")):
    _confere(t)
    try:
        areas.remover(area_id)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    emitir("areas", {"acao": "remover", "area": area_id})
    return {"ok": True}


@app.get("/api/estado")
def api_estado_ler(t: str = Query(default="")):
    _confere(t)
    est = areas.ler_estado(area_atual())
    # Diz quais paineis salvos ainda tem processo vivo aqui dentro, para o
    # cliente reatar em vez de abrir outro. So os desta area.
    est["vivos"] = [i for i, s in SESSOES.items() if s.vivo() and getattr(s, "area", areas.PRINCIPAL) == area_atual()]
    est["area"] = area_atual()
    return est


@app.put("/api/estado")
async def api_estado_gravar(req: Request, t: str = Query(default="")):
    _confere(t)
    try:
        return areas.gravar_estado(await req.json(), area_atual())
    except ValueError:
        raise HTTPException(status_code=400, detail="json invalido")


@app.post("/api/terminal/{terminal_id}/encerrar")
def api_encerrar(terminal_id: str, t: str = Query(default="")):
    """Fechar o painel mata o processo. Sair da pagina, nao."""
    _confere(t)
    s = SESSOES.pop(terminal_id, None)
    if s:
        s.encerrar()
    return JSONResponse({"encerrado": bool(s)})


@app.get("/api/terminais")
def api_terminais(t: str = Query(default="")):
    _confere(t)
    return {i: {"vivo": s.vivo(), "saida_em": s.saida_em, "saida_code": s.saida_code,
                "pid": s.pid, "agente": s.agente, "comando": getattr(s, "comando", None), "area": getattr(s, "area", areas.PRINCIPAL)}
            for i, s in SESSOES.items()}


# Estado do AGENTE por terminal, vindo dos hooks do Claude Code
# (settings.json -> hook_status.py -> POST /api/hook). Antes disso o cabecalho
# so media atividade de saida ("cuspiu texto ha 1,2s"); com hook e certeza:
# trabalhando (e em que ferramenta), aguardando VOCE (permissao ou pergunta),
# ocioso (resposta pronta, esperando prompt), encerrado (o claude saiu).
# Maquina de estados copiada do Orca (store.js, createAgentStatusTracker).

FERRAMENTAS_QUE_ESPERAM = ("AskUserQuestion", "ExitPlanMode")


def _resumo_ferramenta(nome, entrada):
    nome = nome or "?"
    if not isinstance(entrada, dict):
        return nome
    if nome in ("Bash", "PowerShell") and entrada.get("command"):
        return "%s: %s" % (nome, str(entrada["command"]).strip().splitlines()[0][:60])
    for k in ("file_path", "notebook_path", "path"):
        if entrada.get(k):
            return "%s: %s" % (nome, os.path.basename(str(entrada[k]).rstrip("/\\")))
    for k in ("pattern", "skill", "url", "description"):
        if entrada.get(k):
            return "%s: %s" % (nome, str(entrada[k])[:50])
    return nome


def aplicar_evento_agente(agente, evento, dados):
    a = dict(agente or {})
    a["evento"] = evento
    a["quando"] = time.time()
    a["fonte"] = dados.get("fonte") or "hook"    # hook (Claude Code) | plugin (OpenCode) | harness | titulo
    for k in ("session_id", "cwd", "transcript_path"):
        if dados.get(k):
            a[k] = dados[k]
    if evento == "Custo":
        try:
            a["custo_usd"] = round(float(a.get("custo_usd") or 0) + float(dados.get("custo_usd") or 0), 6)
        except (TypeError, ValueError):
            pass
        return a
    ferramenta = _resumo_ferramenta(dados.get("tool_name"), dados.get("tool_input"))
    if evento == "SessionStart":
        a.update(estado="ocioso", ferramenta=None, motivo=None, origem=dados.get("source"))
    elif evento == "UserPromptSubmit":
        a.update(estado="trabalhando", ferramenta=None, motivo=None)
    elif evento == "PreToolUse":
        if dados.get("tool_name") in FERRAMENTAS_QUE_ESPERAM:
            a.update(estado="aguardando", ferramenta=ferramenta, motivo="pergunta")
        else:
            a.update(estado="trabalhando", ferramenta=ferramenta, motivo=None)
    elif evento in ("PostToolUse", "PostToolUseFailure"):
        a.update(estado="trabalhando", ferramenta=None, motivo=None)
    elif evento == "PermissionRequest":
        a.update(estado="aguardando", ferramenta=ferramenta, motivo="permissao")
    elif evento == "Notification":
        tipo = dados.get("notification_type") or ""
        if tipo == "permission_prompt":
            a.update(estado="aguardando", motivo="permissao")
        elif tipo == "idle_prompt":
            a.update(estado="ocioso", ferramenta=None, motivo=None)
        elif "elicitation" in tipo:
            a.update(estado="aguardando", motivo="pergunta")
    elif evento == "PreCompact":
        a.update(estado="trabalhando", ferramenta="compactando o contexto", motivo=None)
    elif evento in ("Stop", "StopFailure"):
        a.update(estado="ocioso", ferramenta=None, motivo=None, terminou_em=time.time())
    elif evento == "SessionEnd":
        a.update(estado="encerrado", ferramenta=None, motivo=None, razao=dados.get("reason"))
    # SubagentStart/Stop, TeammateIdle e desconhecidos: nao mudam o estado principal.
    a.setdefault("estado", "trabalhando")
    return a


# Sem hook nem plugin, o TITULO do terminal (OSC 0/2) ainda diz muito — ideia 4
# do Orca: `✳` = ocioso, spinner braille = trabalhando, `✋`/`⚠`/`❓` = esperando
# alguem. So preenche quando nao ha hook/plugin fresco (< 30s).
_RE_BRAILLE = re.compile("[⠀-⣿]")


def estado_por_titulo(titulo):
    t = (titulo or "").strip()
    if not t:
        return None
    if any(m in t for m in ("✋", "⚠", "❓", "🖐")):
        return "aguardando"
    if _RE_BRAILLE.search(t) or "⏳" in t:
        return "trabalhando"
    if "✳" in t or "✔" in t or "✓" in t:
        return "ocioso"
    return None


def aplicar_titulo(sessao, titulo):
    est = estado_por_titulo(titulo)
    if not est:
        return False
    a = sessao.agente or {}
    if a.get("fonte") in ("hook", "plugin", "harness") and time.time() - a.get("quando", 0) < 30:
        return False
    if a.get("estado") == est and a.get("fonte") == "titulo":
        return False
    sessao.agente = {**a, "estado": est, "evento": "titulo", "fonte": "titulo", "quando": time.time(),
                     "titulo": titulo[:80], "ferramenta": None,
                     "motivo": "permissao" if est == "aguardando" else None}
    for fila in list(sessao.assinantes):
        fila.put_nowait(("agente", sessao.agente))
    return True


@app.post("/api/hook")
async def api_hook(req: Request, t: str = Query(default="")):
    _confere(t)
    try:
        d = await req.json()
    except ValueError:
        raise HTTPException(status_code=400, detail="json invalido")
    if not isinstance(d, dict):
        raise HTTPException(status_code=400, detail="corpo invalido")
    s = SESSOES.get(str(d.get("terminal_id") or ""))
    if s is None:
        return {"ok": False, "motivo": "terminal desconhecido"}
    s.agente = aplicar_evento_agente(s.agente, str(d.get("evento") or ""), d)
    # Qual conversa vive neste painel vai para o disco: e o que a restauracao
    # usa para `--resume` depois de queda/Encerrar tudo (o agente em memoria morre).
    gravar_sidecar(s.id, s.agente)
    for fila in list(s.assinantes):
        fila.put_nowait(("agente", s.agente))
    return {"ok": True, "estado": s.agente["estado"]}


# ------------------------------------------------------------------- FS


# ------------------------------------------------- protecao contra queda

# A tela de cada terminal vai para disco a cada poucos segundos. Se a energia
# cair, o painel volta mostrando o que estava na tela antes (em cinza, marcado
# como "sessao anterior") e so entao o processo novo comeca — o contexto do
# que o `claude` respondeu por ultimo nao se perde.
FLUSH_SEGUNDOS = 3
ANTERIOR_MAX = 64 * 1024


# As pastas seguem `core.ESTADO_PATH` EM TEMPO DE CHAMADA. Calculadas na
# importacao, apontavam para a pasta REAL do usuario mesmo nos testes (que
# isolam o estado DEPOIS de importar este modulo): todo terminal de teste
# gravava tela em %APPDATA%\ClaudeWorkspace\sessoes — 150+ orfas em 02-09-2026.
def dir_sessoes():
    return os.path.join(os.path.dirname(core.ESTADO_PATH), "sessoes")


def _caminho_sessao(terminal_id):
    seguro = "".join(ch for ch in terminal_id if ch.isalnum() or ch in "-_")
    return os.path.join(dir_sessoes(), seguro + ".txt")


def limpar_sessoes_orfas():
    """Apaga a tela gravada de painel que nao existe mais no canvas.json.
    Fechar o painel de proposito ja apaga; o que sobra e lixo (paineis de teste,
    ids antigos) que nunca sera lido. Roda na subida do servidor."""
    try:
        vivos = {p.get("terminal_id") for _, p in areas.todas_paineis()}
        pasta = dir_sessoes()
        removidas = 0
        for nome in os.listdir(pasta):
            base, ext = os.path.splitext(nome)
            if ext in (".txt", ".json") and base not in vivos:
                os.remove(os.path.join(pasta, nome))
                removidas += 1
        return removidas
    except OSError:
        return 0


@app.on_event("startup")
async def _limpar_orfas_na_subida():
    limpar_sessoes_orfas()


def gravar_sessoes_sujas():
    for s in list(SESSOES.values()):
        if not s.sujo:
            continue
        try:
            os.makedirs(dir_sessoes(), exist_ok=True)
            tmp = _caminho_sessao(s.id) + ".tmp"
            # newline="": a gravacao e um fluxo de terminal, e o \r\n dele tem de
            # ficar intacto. Em modo texto o Python gravava \r\r\n e lia de volta
            # como \n\n — sem o CR cada linha comecava onde a anterior acabou
            # ("escada") e sobrava uma linha em branco entre elas.
            with open(tmp, "w", encoding="utf-8", errors="replace", newline="") as f:
                # Cabecalho: quando + tamanho da grade. A gravacao e a saida BRUTA
                # do PTY (cursor, cores); para virar texto legivel ela precisa ser
                # reproduzida numa grade do MESMO tamanho (ver term.js).
                f.write("%s cols=%d rows=%d\n" % (time.strftime("%d-%m-%Y %H:%M:%S"), s.dim[1], s.dim[0]))
                f.write(s.replay()[-ANTERIOR_MAX:])
            os.replace(tmp, _caminho_sessao(s.id))
            s.sujo = False
        except OSError:
            pass


def _flush_periodico():
    while True:
        time.sleep(FLUSH_SEGUNDOS)
        gravar_sessoes_sujas()


threading.Thread(target=_flush_periodico, daemon=True).start()


# O que denuncia, na tela gravada, que o `claude` estava rodando: o banner
# ("Claude Code v2.x") ou a barra de status dele ("shift+tab to cycle"). Sem
# isso um painel de shell puro em que ele digitou `claude` voltava como shell
# vazio — a conversa "sumia" a cada reabertura.
MARCAS_CLAUDE = ("Claude Code v", "shift+tab to cycle")


def rodava_claude(texto):
    return any(m in (texto or "") for m in MARCAS_CLAUDE)


def ler_sessao_anterior(terminal_id):
    """{quando, cols, rows, texto} da ultima tela gravada, ou None.
    cols/rows vem None em gravacao antiga (sem cabecalho de tamanho)."""
    try:
        with open(_caminho_sessao(terminal_id), encoding="utf-8", errors="replace", newline="") as f:
            cab = f.readline().strip()
            m = re.match(r"^(.*?)\s+cols=(\d+)\s+rows=(\d+)$", cab)
            if m:
                return {"quando": m.group(1), "cols": int(m.group(2)), "rows": int(m.group(3)), "texto": f.read()}
            return {"quando": cab, "cols": None, "rows": None, "texto": f.read()}
    except OSError:
        return None


def apagar_sessao(terminal_id):
    for caminho in (_caminho_sessao(terminal_id), _caminho_sidecar(terminal_id)):
        try:
            os.remove(caminho)
        except OSError:
            pass


# ---------------------------------------------- qual conversa retomar

# Ao lado da tela gravada, um `<id>.json` diz QUAL conversa do claude vivia
# naquele painel: session_id e transcript_path vindos do hook SessionStart, e
# `ativo` (False depois do SessionEnd: ele saiu do claude de proposito). E o
# que permite `claude --resume <id>` na restauracao — hoje `--continue` retoma
# "a ULTIMA conversa da pasta", que com dois paineis do mesmo projeto e a do
# outro painel. (Ideia nº 3 do Orca, 02-09-2026.)

def _caminho_sidecar(terminal_id):
    seguro = "".join(ch for ch in terminal_id if ch.isalnum() or ch in "-_")
    return os.path.join(dir_sessoes(), seguro + ".json")


def gravar_sidecar(terminal_id, agente):
    if not (agente and agente.get("session_id")):
        return
    dados = {"session_id": agente.get("session_id"), "transcript_path": agente.get("transcript_path"),
             "cwd": agente.get("cwd"), "ativo": agente.get("estado") != "encerrado",
             "quando": time.strftime("%d-%m-%Y %H:%M:%S")}
    try:
        os.makedirs(dir_sessoes(), exist_ok=True)
        tmp = _caminho_sidecar(terminal_id) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(dados, f)
        os.replace(tmp, _caminho_sidecar(terminal_id))
    except OSError:
        pass


def ler_sidecar(terminal_id):
    try:
        with open(_caminho_sidecar(terminal_id), encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else None
    except (OSError, ValueError):
        return None


FLAGS_DE_RETOMADA = re.compile(r"(^|\s)(--continue|--resume|-c|-r)(\s|$)")


def _harness_do_comando(comando):
    """Painel antigo (def sem `harness`) que roda um harness conhecido: descobre
    pelo comando. É o que faz um card de OpenCode criado antes desta versão
    continuar retomando a conversa (`opencode --session <id>`) depois de um
    daemon novo, em vez de abrir uma sessão em branco."""
    limpo = (comando or "").strip()
    if not limpo:
        return None
    try:
        registro = harnesses.carregar()
    except (OSError, ValueError):
        return None
    for hid, h in registro.items():
        cmd = (h.get("comando") or "").strip()
        if hid == "claude" or not cmd or not h.get("arg_retomar"):
            continue
        if limpo == cmd or limpo.startswith(cmd + " "):
            return hid
    return None


def comando_de_retomada(sidecar):
    """`claude --resume <id>` quando o painel tinha uma conversa ATIVA e o
    transcript dela ainda existe em disco; senao `claude --continue`. Sidecar
    sem transcript_path (gravacao antiga) confia no id."""
    if sidecar and sidecar.get("ativo") and sidecar.get("session_id"):
        tp = sidecar.get("transcript_path")
        if not tp or os.path.isfile(tp):
            return "claude --resume %s" % sidecar["session_id"]
    return "claude --continue"


def comando_restaurado(cmd, host, anterior, sidecar, restaurar, harness=None):
    """(comando efetivo, retomando). Decide no SERVIDOR o que um painel
    conhecido roda ao voltar sem processo vivo:
      - painel de claude (`cmd` comeca com claude, sem flag de retomada):
        ganha `--resume <id>` ou `--continue`;
      - painel de OUTRO harness (`harness` do def): a flag de retomada daquele
        harness (`opencode --session <id>`); harness sem retomada volta como
        estava;
      - painel de shell puro cuja tela gravada mostrava o claude E cuja conversa
        nao foi encerrada de proposito: sobe direto com o claude retomando;
      - o resto volta como estava."""
    comando = cmd or ""
    if host or not (restaurar or anterior):
        return comando, ""
    limpo = comando.strip()
    if not harness and limpo:
        harness = _harness_do_comando(limpo)
    if harness and harness != "claude" and limpo:
        try:
            h = harnesses.obter(harness)
        except ValueError:
            h = None
        if h and limpo.startswith(h.get("comando") or "\x00") and not FLAGS_DE_RETOMADA.search(limpo) \
                and not (h.get("arg_retomar") and h["arg_retomar"].split()[0] in limpo):
            sid = sidecar.get("session_id") if (sidecar and sidecar.get("ativo")) else None
            ret = harnesses.comando_retomada(h, limpo, sid)
            if ret:
                return ret, ret
        return comando, ""
    if re.match(r"^claude(\s|$)", limpo) and not FLAGS_DE_RETOMADA.search(limpo):
        ret = comando_de_retomada(sidecar)
        return limpo + ret[len("claude"):], ret
    if not limpo and anterior and rodava_claude(anterior["texto"]) and (sidecar is None or sidecar.get("ativo")):
        ret = comando_de_retomada(sidecar)
        return ret, ret
    return comando, ""


# --------------------------------------------------------------- daemon

# O servidor e um processo proprio (daemon.py). Estas rotas sao o que a janela
# e o launcher precisam saber sobre ele: quem e, ha quanto tempo vive, se o
# codigo em disco ja mudou desde que subiu, e como para-lo de proposito.

INICIADO_EM = time.strftime("%d-%m-%Y %H:%M:%S")

# Arquivos cujo conteudo define "a versao do servidor que esta rodando". Se
# algum mudar em disco, o daemon vivo esta desatualizado — e como ele nao morre
# mais ao fechar a janela, ninguem perceberia (02-09-2026: server.py mudou e
# ele teve de fechar e reabrir o app para pegar; com daemon isso nao basta).
ARQUIVOS_CODIGO = ("server.py", "core.py", "daemon.py")


def hash_codigo(arquivos=ARQUIVOS_CODIGO):
    h = hashlib.sha256()
    aqui = os.path.dirname(os.path.abspath(__file__))
    for nome in arquivos:
        try:
            with open(os.path.join(aqui, nome), "rb") as f:
                h.update(nome.encode() + b"\0" + f.read() + b"\0")
        except OSError:
            h.update(nome.encode() + b"\0AUSENTE\0")
    return h.hexdigest()[:16]


CODIGO_RODANDO = hash_codigo()

# Preenchido por daemon.py com a funcao que faz o uvicorn sair. Sem daemon
# (testes com o servidor em thread) fica None e `/api/daemon/parar` so encerra
# as sessoes.
PEDIR_PARADA = None
PARANDO = False


def sessoes_vivas():
    return sum(1 for s in SESSOES.values() if s.vivo())


@app.get("/api/daemon/info")
def daemon_info(t: str = Query(default="")):
    _confere(t)
    no_disco = hash_codigo()
    return {"pid": os.getpid(), "iniciado_em": INICIADO_EM,
            "codigo_rodando": CODIGO_RODANDO, "codigo_no_disco": no_disco,
            "desatualizado": no_disco != CODIGO_RODANDO,
            "sessoes_vivas": sessoes_vivas(), "ctrl_c": CTRL_C_OK, "parando": PARANDO}


@app.post("/api/daemon/flush")
def daemon_flush(t: str = Query(default="")):
    """A janela fechou: grava a tela de todo mundo agora (nao espera os 3s) e
    segue vivo. Os processos continuam — e essa a razao do daemon existir."""
    _confere(t)
    gravar_sessoes_sujas()
    return {"ok": True, "sessoes_vivas": sessoes_vivas()}


@app.post("/api/daemon/parar")
def daemon_parar(t: str = Query(default="")):
    """Parar DE PROPOSITO: mata todos os terminais (telas gravadas ficam, para a
    proxima abertura voltar como "sessao anterior") e derruba o processo."""
    _confere(t)
    global PARANDO
    n = sessoes_vivas()
    encerrar_tudo()
    if PEDIR_PARADA:
        PARANDO = True
        threading.Timer(0.3, PEDIR_PARADA).start()
    return {"ok": True, "encerradas": n}


# -------------------------------------- sync entre PCs e atualizacao do canvas

def _vivos_por_area():
    out = {}
    for i, s in SESSOES.items():
        if s.vivo():
            out.setdefault(getattr(s, "area", areas.PRINCIPAL), set()).add(i)
    return out


@app.get("/api/sync")
def api_sync_status(t: str = Query(default=""), rede: int = Query(default=1)):
    _confere(t)
    return sync.status(core.pasta_estado(), rede=bool(rede))


@app.post("/api/sync/enviar")
def api_sync_enviar(t: str = Query(default="")):
    _confere(t)
    try:
        return sync.enviar(core.pasta_estado())
    except sync.Pendente as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except Exception as exc:                                  # noqa: BLE001
        raise HTTPException(status_code=502, detail="sync falhou: %s" % str(exc)[:200])


@app.post("/api/sync/receber")
def api_sync_receber(t: str = Query(default="")):
    _confere(t)
    try:
        return sync.receber(core.pasta_estado(), sync.raizes_do_config(core.config()), _vivos_por_area())
    except Exception as exc:                                  # noqa: BLE001
        raise HTTPException(status_code=502, detail="sync falhou: %s" % str(exc)[:200])


# O canvas se atualiza pelo proprio repo no GitHub: so avanca (pull --ff-only) e so num PC sem
# mudanca local no codigo — no PC onde se desenvolve quem manda e o git de sempre.
REPO_CANVAS = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _git_canvas(*args, timeout=30):
    p = subprocess.run(["git", "-C", REPO_CANVAS, *args], capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=timeout)
    return p.returncode, p.stdout.strip()


def estado_atualizacao():
    try:
        _git_canvas("fetch", "-q", timeout=60)
        cod, atras = _git_canvas("rev-list", "--count", "HEAD..@{u}")
        if cod:
            return {"ok": False, "motivo": "o canvas deste PC nao segue um branch do GitHub"}
        frente = _git_canvas("rev-list", "--count", "@{u}..HEAD")[1]
        sujo = _git_canvas("status", "--porcelain", "--untracked-files=no")[1]
        arqs = _git_canvas("diff", "--name-only", "HEAD...@{u}")[1]
    except (OSError, subprocess.TimeoutExpired):
        return {"ok": False, "motivo": "git indisponivel ou sem rede"}
    return {"ok": True, "atras": int(atras or 0), "frente": int(frente or 0), "sujo": bool(sujo),
            "reinicia": any(a.endswith(".py") for a in arqs.splitlines())}


UM_DIA = 24 * 3600


def atualizacao_do_dia(agora=None):
    """Procura versao nova no GitHub no maximo uma vez por dia; no resto do dia devolve a ultima resposta."""
    agora = time.time() if agora is None else agora
    arq = os.path.join(core.pasta_estado(), "atualizacao.json")
    try:
        with open(arq, encoding="utf-8") as f:
            guardado = json.load(f)
        if 0 <= agora - guardado["em"] < UM_DIA:
            return guardado["st"]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    st = estado_atualizacao()
    if st.get("ok"):                     # sem rede nao conta: tenta de novo na proxima
        try:
            with open(arq, "w", encoding="utf-8") as f:
                json.dump({"em": agora, "st": st}, f)
        except OSError:
            pass
    return st


@app.get("/api/atualizacao")
def api_atualizacao(t: str = Query(default="")):
    _confere(t)
    return atualizacao_do_dia()


@app.post("/api/atualizar")
def api_atualizar(t: str = Query(default="")):
    """Baixa a versao nova do canvas. Mudou Python: sobe um lancador que espera este daemon morrer e
    abre o canvas de novo (porta e token novos = aba nova), e para este daemon."""
    _confere(t)
    global PARANDO
    st = estado_atualizacao()
    if not st.get("ok"):
        raise HTTPException(status_code=409, detail=st.get("motivo"))
    if not st["atras"]:
        return {"ok": True, "nada": True}
    if st["sujo"] or st["frente"]:
        raise HTTPException(status_code=409, detail="este PC tem mudancas no codigo do canvas que nao estao no "
                                                    "GitHub; publique (ou descarte) antes de atualizar por aqui")
    cod, _ = _git_canvas("pull", "-q", "--ff-only", timeout=120)
    if cod:
        raise HTTPException(status_code=502, detail="git pull falhou; nada mudou")
    if st["reinicia"] and PEDIR_PARADA:
        import daemon
        aqui = os.path.dirname(os.path.abspath(__file__))
        subprocess.Popen([sys.executable, os.path.join(aqui, "app_canvas.py"), "--apos", str(os.getpid())],
                         cwd=aqui, start_new_session=True, close_fds=True, creationflags=daemon._DESGRUDADO,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        PARANDO = True
        threading.Timer(0.5, lambda: (encerrar_tudo(), PEDIR_PARADA())).start()
    return {"ok": True, "reinicia": st["reinicia"]}


# ------------------------------------------------------------------ PTY

SESSOES = {}
_RE_MODO = re.compile(r"\x1b\[\?([0-9;]+)([hl])")


class SessaoPty:
    """Um PTY + a ponte entre a leitura bloqueante e o mundo async.

    A leitura do ConPTY bloqueia, entao roda numa thread propria e entrega para
    o loop por `call_soon_threadsafe`. Sem isso, um terminal cuspindo saida
    trava a interface inteira.

    A saida vai para um historico curto E para cada assinante. Assinante e uma
    fila por WebSocket, nao uma fila da sessao: com fila unica, um painel sem
    ninguem olhando encheria memoria para sempre.
    """

    def __init__(self, terminal_id, argv, cwd, dimensoes, area=None):
        env = dict(os.environ)
        # AREA de trabalho do painel (areas.py): o `cw` de dentro herda e so enxerga ela.
        self.area = (area or areas.PRINCIPAL).strip()
        env["CW_AREA"] = self.area
        # A TUI so liga os recursos bons se o terminal se identificar.
        env["TERM"] = "xterm-256color"
        env["PS1"] = r"\u@\h:\w\$ "
        env["COLORTERM"] = "truecolor"
        # Identidade do painel para os hooks do Claude Code (hook_status.py):
        # herdada shell -> claude -> hook. A pasta vai junto porque o hook le
        # o daemon.json de la a cada disparo (porta/token podem ter mudado).
        env["CW_TERMINAL_ID"] = terminal_id
        env["CW_PASTA_ESTADO"] = os.path.dirname(core.ESTADO_PATH)
        # `cw` (a CLI que deixa um agente dirigir o canvas) disponivel em todo
        # painel: bin/ tem o `cw`.
        env["PATH"] = os.pathsep.join([BIN_DIR, os.path.dirname(sys.executable), env.get("PATH", "")])
        self.id = terminal_id
        self.agente = None           # estado do claude por hooks (ver aplicar_evento_agente)
        self.modos = {}              # modos privados DECSET/DECRST em vigor (ver _entregar)
        self._resto_modo = ""
        self.proc = PtyProcess.spawn(argv, cwd=cwd, env=env, dimensions=dimensoes)
        self.pid = getattr(self.proc, "pid", None)
        self.loop = asyncio.get_running_loop()
        self.assinantes = set()
        self.historico = []
        self.tam_historico = 0
        self.saida_em = time.time()
        self.saida_code = None
        self.encerrada = False
        self.sujo = False            # tem saida nova desde o ultimo flush em disco
        self.dim = dimensoes
        threading.Thread(target=self._ler, daemon=True).start()

    # ---------------------------------------------------------- leitura
    def _ler(self):
        while True:
            try:
                dados = self.proc.read(LEITURA)
            except Exception:                               # noqa: BLE001
                dados = ""
            if not dados:
                self.loop.call_soon_threadsafe(self._fim)
                return
            self.loop.call_soon_threadsafe(self._entregar, dados)

    def _entregar(self, dados):
        self.saida_em = time.time()
        self.sujo = True
        self.historico.append(dados)
        self.tam_historico += len(dados)
        while self.tam_historico > HISTORICO and len(self.historico) > 1:
            self.tam_historico -= len(self.historico.pop(0))
        # Modos privados (DECSET/DECRST) que o app ligou ou desligou — bracketed
        # paste (2004), cursor visivel (25), alt screen (1049), mouse (1000-1006),
        # teclas de aplicacao (1). O repaint do ConPTY ao reatar NAO os reenvia;
        # o xterm novo precisa deles para colar e usar setas direito. A cauda do
        # chunk anterior entra na varredura: a sequencia pode ter sido cortada.
        trecho = self._resto_modo + dados
        for grupo, ch in _RE_MODO.findall(trecho):
            for n in grupo.split(";"):
                if n:
                    self.modos[n] = (ch == "h")
        self._resto_modo = trecho[-24:]
        for fila in list(self.assinantes):
            fila.put_nowait(("out", dados))

    def modos_ativos(self):
        """Sequencia que recoloca o xterm nos modos em que o app deixou o terminal."""
        return "".join("\x1b[?%s%s" % (n, "h" if on else "l") for n, on in self.modos.items())

    def _fim(self):
        self.encerrada = True
        try:
            self.saida_code = self.proc.exitstatus
        except Exception:                                   # noqa: BLE001
            self.saida_code = None
        for fila in list(self.assinantes):
            fila.put_nowait(("fim", self.saida_code))

    # ---------------------------------------------------------- controle
    def vivo(self):
        if self.encerrada:
            return False
        try:
            return bool(self.proc.isalive())
        except Exception:                                   # noqa: BLE001
            return False

    def replay(self):
        return "".join(self.historico)

    def escrever(self, texto):
        try:
            self.proc.write(texto)
        except Exception:                                   # noqa: BLE001
            self.encerrada = True

    def redimensionar(self, linhas, colunas):
        self.dim = (linhas, colunas)
        try:
            self.proc.setwinsize(linhas, colunas)
        except Exception:                                   # noqa: BLE001
            pass

    def encerrar(self, apagar=True):
        """Fechar o painel de proposito: mata o processo E apaga a tela gravada
        (nao e queda, nao ha o que restaurar). Fechar o APP inteiro passa
        `apagar=False`: a tela fica para a proxima abertura."""
        self.encerrada = True
        if apagar:
            apagar_sessao(self.id)
        for fn in (self.proc.terminate, self.proc.close):
            try:
                fn()
                return
            except Exception:                               # noqa: BLE001
                continue


_BASH = [(os.environ.get("CW_BASH") or r"C:\Program Files\Git\bin\bash.exe") if os.name == "nt" else "bash",
         "--noprofile", "--norc", "-i"]


def _argv(shell, comando):
    """O unico shell e o bash: a CLI sai, o painel fica.

    Sem `-l` nem rc de proposito: o perfil do usuario reordena o PATH (poe `~/.local/bin` na frente)
    e o painel acharia outro `claude` que nao o do `<estado>/bin-agentes`."""
    comando = (comando or "").strip()
    return _BASH + (["-c", "%s; exec bash --noprofile --norc -i" % comando] if comando else [])


@app.websocket("/ws/pty")
async def ws_pty(ws: WebSocket,
                 t: str = Query(default=""),
                 id: str = Query(default=""),
                 cwd: str = Query(default=""),
                 shell: str = Query(default="bash"),
                 cmd: str = Query(default=""),
                 host: str = Query(default=""),
                 cd: str = Query(default=""),
                 tmux: str = Query(default=""),
                 cols: int = Query(default=PADRAO[1]),
                 rows: int = Query(default=PADRAO[0]),
                 restaurar: int = Query(default=0),
                 harness: str = Query(default=""),
                 area: str = Query(default="")):
    if not t or not secrets.compare_digest(t, TOKEN):
        await ws.close(code=4401)
        return
    await ws.accept()

    terminal_id = id or ("t-" + secrets.token_hex(4))
    area = (area or "").strip() or areas.area_do_painel(terminal_id) or areas.PRINCIPAL
    sessao = SESSOES.get(terminal_id)
    reatou = False

    if sessao is not None and sessao.vivo():
        reatou = True
    else:
        SESSOES.pop(terminal_id, None)
        pasta = os.path.expandvars(os.path.expanduser(cwd)) if cwd else ""
        if not os.path.isdir(pasta):
            pasta = os.path.expanduser("~")
        # Tela gravada e sidecar lidos ANTES do spawn: o processo novo sobrescreve
        # o arquivo em ate 3s. `restaurar=1` vem do cliente quando o painel saiu
        # do canvas.json sem processo vivo (queda, Encerrar tudo). A decisao de
        # com que flags o claude volta e do servidor — ver comando_restaurado.
        anterior = ler_sessao_anterior(terminal_id)
        sidecar = ler_sidecar(terminal_id)
        comando, retomando = comando_restaurado(cmd, host, anterior, sidecar, bool(restaurar), harness or None)
        if host:
            # Painel de servidor: o `ssh` roda dentro de um PTY local, entao o
            # protocolo daqui pra frente e identico ao de um painel local.
            comando = core.comando_ssh(host) or cmd
            projeto_tmux = comando and cd and tmux and mapa_servidores.comando_projeto(comando, cd, tmux)
            if projeto_tmux:
                comando = projeto_tmux
            elif cd and comando:
                # "Terminal aqui" numa pasta da VPS. Pasta com caractere fora da lista segura
                # (aspas, $, crase, ;, &, |, quebra de linha) abre o shell na home, sem cd.
                comando = mapa_servidores.comando_cd(comando, cd) or comando
        try:
            sessao = SessaoPty(terminal_id, _argv(shell, comando), pasta,
                               (max(rows, 5), max(cols, 20)), area=area)
            sessao.comando = comando
        except Exception as exc:                            # noqa: BLE001
            await ws.send_text(json.dumps({"t": "erro", "d": "%s: %s"
                                           % (type(exc).__name__, exc)}))
            await ws.close()
            return
        SESSOES[terminal_id] = sessao

    fila = asyncio.Queue()
    sessao.assinantes.add(fila)
    await ws.send_text(json.dumps({"t": "pronto", "id": terminal_id,
                                   "reatou": reatou}))
    if not reatou:
        # Processo NOVO para um painel que ja existia (queda de energia, app
        # fechado): avisa que houve uma sessao anterior, antes de qualquer
        # saida nova. A tela gravada vai junto (`d`) mas o cliente NAO a
        # despeja no terminal — ver term.js.
        if anterior and anterior["texto"].strip():
            await ws.send_text(json.dumps({"t": "anterior", "quando": anterior["quando"],
                                           "cols": anterior["cols"], "rows": anterior["rows"],
                                           "retomando": retomando, "d": anterior["texto"]}))
    if reatou:
        # Reatou num processo vivo: repinta o que passou enquanto ninguem
        # olhava, antes de qualquer coisa nova. Vai como `repintar`, nao `out`:
        # o fluxo bruto tem consultas (ESC[c, ESC[6n) que o xterm RESPONDE via
        # onData — a resposta entraria no processo vivo como texto digitado; o
        # cliente zera o xterm e escreve este bloco com a entrada muda. Os modos
        # privados em vigor vao na frente (o app pode te-los ligado antes do
        # comeco da cauda). O ConPTY enderecа a tela por coordenada absoluta,
        # entao a cauda repõe as linhas nos lugares certos; tentou-se trocar o
        # replay por um repaint do ConPTY via resize, e o ConPTY NAO redesenha
        # (medido em 02-09-2026).
        sessao.redimensionar(max(rows, 5), max(cols, 20))
        await ws.send_text(json.dumps({"t": "repintar", "d": sessao.modos_ativos() + sessao.replay()}))
        if sessao.agente:
            # O claude continua la dentro: o cabecalho volta com o estado certo.
            await ws.send_text(json.dumps({"t": "agente", "d": sessao.agente}))

    async def bombear():
        while True:
            tipo, val = await fila.get()
            await ws.send_text(json.dumps({"t": tipo, "d": val}))
            if tipo == "fim":
                return

    tarefa = asyncio.create_task(bombear())
    try:
        while True:
            msg = json.loads(await ws.receive_text())
            tipo = msg.get("t")
            if tipo == "in":
                sessao.escrever(msg.get("d", ""))
            elif tipo == "titulo":
                aplicar_titulo(sessao, str(msg.get("d") or ""))
            elif tipo == "resize":
                sessao.redimensionar(int(msg.get("rows", PADRAO[0])),
                                     int(msg.get("cols", PADRAO[1])))
    except (WebSocketDisconnect, json.JSONDecodeError, RuntimeError, ValueError):
        pass
    finally:
        tarefa.cancel()
        sessao.assinantes.discard(fila)
        # NAO encerra a sessao: sair da pagina nao pode matar o processo. Quem
        # mata e o botao de fechar o painel (`/api/terminal/{id}/encerrar`).


# ------------------------------------------------- eventos (servidor -> janela)

# Canal servidor -> janela (`/ws/eventos`): a pagina fica assinada e recebe
# "abriu um painel", "fechou um painel", "me manda a tela do painel X". E o que
# deixa a CLI `cw` (um agente num painel, um script, ele no terminal) criar e
# dirigir cards SEM passar pela interface — a base dos "nodes" da Demanda 2.
EVENTOS = set()


def emitir(tipo, dados):
    for fila in list(EVENTOS):
        fila.put_nowait({"t": tipo, **dados})


@app.websocket("/ws/eventos")
async def ws_eventos(ws: WebSocket, t: str = Query(default="")):
    if not t or not secrets.compare_digest(t, TOKEN):
        await ws.close(code=4401)
        return
    await ws.accept()
    fila = asyncio.Queue()
    EVENTOS.add(fila)

    async def bombear():
        while True:
            await ws.send_text(json.dumps(await fila.get()))

    tarefa = asyncio.create_task(bombear())
    try:
        while True:
            await ws.receive_text()                          # so mantem a conexao
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        tarefa.cancel()
        EVENTOS.discard(fila)


def resolver_alvo(texto, cfg=None):
    """Nome de projeto (rotulo), caminho de pasta ou nome de servidor -> alvo
    no formato de core.projetos()/core.hosts(). Pasta qualquer tambem vale."""
    cfg = cfg or core.config()
    t = (texto or "").strip()
    tl = t.lower()
    if not t:
        return None
    for p in core.projetos(cfg):
        if p["id"].lower() == tl or p["rotulo"].lower() == tl or p["nome"].lower() == tl \
                or os.path.normcase(p["caminho"].rstrip("\\/")) == os.path.normcase(t.rstrip("\\/")):
            return p
    for h in core.hosts(cfg):
        if h["rotulo"].lower() == tl or h["id"].lower() == tl or h["id"].lower() == "h:" + tl:
            return h
    if os.path.isdir(t):
        caminho = os.path.abspath(t)
        nome = os.path.basename(caminho.rstrip("\\/")) or caminho
        return {"id": "p:" + caminho, "tipo": "local", "nome": nome, "rotulo": nome,
                "caminho": caminho, "cli_id": None}
    return None


def escolher_cli(alvo, pedido, cfg=None):
    """Mesma precedencia da paleta: pedido explicito > cli do projeto > ativa > primeira."""
    cfg = cfg or core.config()
    clis = core.clis(cfg)
    if pedido:
        pl = pedido.strip().lower()
        for c in clis:
            if (c.get("id") or "").lower() == pl or (c.get("rotulo") or "").lower() == pl:
                return c
        raise HTTPException(status_code=400, detail="CLI desconhecida: %s (tem: %s)" % (
            pedido, ", ".join(c.get("rotulo") or c.get("id") or "?" for c in clis)))
    for c in clis:
        if c.get("id") and c.get("id") == alvo.get("cli_id"):
            return c
    for c in clis:
        if c.get("ativa"):
            return c
    return clis[0] if clis else {}


def _vaga(paineis, w, h):
    """A direita do painel mais a direita, na mesma linha dele. Simples de
    proposito: a janela nao esta aqui para dizer onde ha espaco visivel."""
    ts = [p for p in paineis if isinstance(p, dict) and "x" in p]
    if not ts:
        return 40, 30
    direita = max(ts, key=lambda p: p.get("x", 0) + p.get("w", 0))
    return direita.get("x", 0) + direita.get("w", 0) + 40, direita.get("y", 30)


@app.post("/api/paineis")
async def api_criar_painel(req: Request, t: str = Query(default=""), origem: str = Query(default="")):
    """Cria um painel de terminal SEM passar pela janela: resolve o alvo,
    escolhe a CLI, sobe o PTY agora, grava o def no canvas.json e avisa a
    janela (se houver) para desenhar o card. Sem janela, o card aparece na
    proxima abertura — o processo ja estara rodando."""
    _confere(t)
    try:
        c = await req.json()
    except ValueError:
        raise HTTPException(status_code=400, detail="json invalido")
    return criar_painel(c, origem)


_WORKTREE_NOME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,40}$")


def _git_saida(args, cwd):
    """Executa uma operação Git sem shell e devolve stdout limpo.

    O nome da frente vem da interface, portanto nunca pode atravessar um shell.
    """
    try:
        p = subprocess.run(
            ["git", "-C", cwd, *args],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace",
            timeout=30, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise HTTPException(status_code=400, detail="Git indisponível ou demorou demais") from exc
    if p.returncode:
        detalhe = (p.stderr or "").strip().splitlines()
        raise HTTPException(status_code=400, detail=detalhe[-1][:240] if detalhe else "operação Git recusada")
    return (p.stdout or "").strip()


def _excluir_worktrees(raiz):
    """Põe `.worktrees/` no exclude local do repo (não versionado)."""
    try:
        excluir = _git_saida(["rev-parse", "--git-path", "info/exclude"], raiz)
        if not os.path.isabs(excluir):
            excluir = os.path.join(raiz, excluir)
        with open(excluir, "r", encoding="utf-8", errors="replace") as fh:
            linhas = fh.read().splitlines()
        if ".worktrees/" not in linhas:
            with open(excluir, "a", encoding="utf-8") as fh:
                fh.write(("\n" if linhas and linhas[-1].strip() else "") + ".worktrees/\n")
    except (OSError, HTTPException):
        pass                                       # excluir é conveniência, não requisito


def _worktrees_registrados(raiz):
    """`git worktree list --porcelain` em dicionários (worktree, branch, HEAD)."""
    itens, atual = [], {}
    for linha in _git_saida(["worktree", "list", "--porcelain"], raiz).splitlines():
        if not linha.strip():
            if atual:
                itens.append(atual)
                atual = {}
            continue
        chave, _, valor = linha.partition(" ")
        atual[chave] = valor
    if atual:
        itens.append(atual)
    return itens


def criar_worktree(c):
    """Cria uma frente local em `<repo>/.worktrees/<nome>`.

    O worktree fica ligado ao repositório original, mas possui diretório e
    branch próprios. Não removemos a frente ao fechar o card: fechar um
    terminal não pode apagar trabalho do usuário.

    Projeto que é SUBPASTA do repositório (ex.: repo/painel) abre o card na
    mesma subpasta dentro do worktree (repo/.worktrees/<nome>/painel): trocar
    a pasta de trabalho do agente era o que fazia a frente "não funcionar".
    """
    if set(c) - {"alvo", "nome"}:
        raise HTTPException(status_code=400, detail="campos desconhecidos no worktree")
    cfg = core.config()
    alvo = resolver_alvo(c.get("alvo", ""), cfg)
    if not alvo or alvo.get("tipo") == "servidor":
        raise HTTPException(status_code=400, detail="frente isolada exige um projeto local")
    nome = c.get("nome")
    if not isinstance(nome, str):
        raise HTTPException(status_code=400, detail="nome deve ser texto")
    nome = nome.strip()
    if not _WORKTREE_NOME.fullmatch(nome):
        raise HTTPException(status_code=400, detail="nome inválido (use letras, números, ponto, hífen ou sublinhado)")
    origem = os.path.realpath(os.path.abspath(alvo.get("caminho") or ""))
    if not os.path.isdir(origem):
        raise HTTPException(status_code=400, detail="projeto local inexistente")
    raiz = os.path.realpath(_git_saida(["rev-parse", "--show-toplevel"], origem))
    relativo = os.path.relpath(origem, raiz)
    if relativo == os.curdir:
        relativo = ""
    elif relativo.startswith(".."):
        raise HTTPException(status_code=400, detail="projeto fora do repositório Git")
    pasta = os.path.join(raiz, ".worktrees", nome)
    cwd = os.path.join(os.path.realpath(pasta), relativo) if relativo else os.path.realpath(pasta)
    if os.path.exists(pasta):
        # Clicar duas vezes com o mesmo nome não pode dar erro nem apagar
        # trabalho: se a pasta JÁ é um worktree deste repo, reusa e abre a
        # frente existente na branch dela.
        registro = None
        for w in _worktrees_registrados(raiz):
            if os.path.normcase(os.path.realpath(w.get("worktree") or "")) == os.path.normcase(os.path.realpath(pasta)):
                registro = w
                break
        if not registro:
            raise HTTPException(status_code=409, detail="já existe uma pasta com esse nome")
        _excluir_worktrees(raiz)
        if relativo:
            os.makedirs(cwd, exist_ok=True)
        return {
            "nome": nome,
            "branch": (registro.get("branch") or "refs/heads/canvas/" + nome).replace("refs/heads/", ""),
            "origem": raiz,
            "caminho": os.path.realpath(pasta),
            "cwd": cwd,
            "reuso": True,
            "projeto": {"id": alvo["id"], "rotulo": alvo.get("rotulo") or alvo.get("nome")},
        }
    branch = "canvas/" + nome
    # A branch e a pasta são criadas numa única operação. O argumento --, além
    # de documentar a fronteira, impede que um nome futuro seja interpretado
    # como opção do Git.
    _git_saida(["worktree", "add", "-b", branch, "--", pasta, "HEAD"], raiz)
    _excluir_worktrees(raiz)
    if relativo:
        # Pasta só com arquivos ignorados (ou vazia) não vem no checkout; o card
        # precisa abrir na subpasta mesmo assim.
        os.makedirs(cwd, exist_ok=True)
    return {
        "nome": nome,
        "branch": branch,
        "origem": raiz,
        "caminho": os.path.realpath(pasta),
        "cwd": cwd,
        "reuso": False,
        "projeto": {"id": alvo["id"], "rotulo": alvo.get("rotulo") or alvo.get("nome")},
    }


@app.post("/api/worktrees")
async def api_criar_worktree(req: Request, t: str = Query(default="")):
    _confere(t)
    try:
        c = await req.json()
    except ValueError:
        raise HTTPException(status_code=400, detail="json invalido")
    if not isinstance(c, dict):
        raise HTTPException(status_code=400, detail="json deve ser um objeto")
    return criar_worktree(c)


def criar_painel(c, origem=""):
    """O corpo do endpoint acima, sem HTTP.

    """
    cfg = core.config()
    alvo = resolver_alvo(c.get("alvo", ""), cfg)
    if not alvo:
        raise HTTPException(status_code=404, detail="alvo nao encontrado: %r (nome de projeto, pasta ou servidor)" % c.get("alvo"))
    servidor = alvo.get("tipo") == "servidor"
    # Harness + modelo. `--harness` manda; sem ele, o perfil de CLI (--cli) continua valendo
    # e, se o id do perfil for um harness conhecido, o painel ja nasce marcado com ele.
    registro = harnesses.carregar(cfg)
    harness_id = (c.get("harness") or "").strip().lower() or None
    modelo = tier = None
    if servidor:
        cli = {}
        harness_id = None
    elif harness_id:
        try:
            h = harnesses.obter(harness_id, cfg, exigir_ativo=True)
            modelo = harnesses.resolver_modelo(h, c.get("modelo"))
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        tier = harnesses.tier_de(h, modelo)
        cli = {"id": harness_id, "rotulo": h.get("rotulo"), "comando": harnesses.comando_lancamento(h, modelo),
               "shell": h.get("shell")}
    else:
        cli = escolher_cli(alvo, c.get("cli"), cfg)
        if (cli.get("id") or "").lower() in registro:
            harness_id = cli["id"].lower()
            if c.get("modelo"):
                try:
                    h = harnesses.obter(harness_id, cfg)
                    modelo = harnesses.resolver_modelo(h, c.get("modelo"))
                    tier = harnesses.tier_de(h, modelo)
                    cli = {**cli, "comando": harnesses.comando_lancamento(h, modelo)}
                except ValueError as exc:
                    raise HTTPException(status_code=400, detail=str(exc))
    shell = (c.get("shell") or cli.get("shell") or cfg.get("shell") or "bash").lower()
    comando = c["cmd"] if c.get("cmd") is not None else (cli.get("comando") or "")
    estado = areas.ler_estado(area_atual())
    paineis = estado.get("paineis", [])
    padrao = (estado.get("padrao") or {}).get("terminal") or {}
    w, h = int(padrao.get("w") or 620), int(padrao.get("h") or 380)
    x, y = _vaga(paineis, w, h)
    usados = [p.get("n") or 1 for p in paineis if p.get("project_id") == alvo["id"] and p.get("tipo") != "editor"]
    n = 1
    while n in usados:
        n += 1
    terminal_id = "t-" + secrets.token_hex(4)
    definicao = {
        "tipo": "terminal", "terminal_id": terminal_id,
        "project_id": alvo["id"], "project_name": alvo.get("rotulo") or alvo.get("nome"),
        "project_path": alvo.get("caminho") or "", "server_id": alvo["id"] if servidor else None,
        "alvo": alvo.get("alvo"), "cli": cli.get("id"), "cli_rotulo": cli.get("rotulo") or ("SSH" if servidor else None),
        "shell": shell, "cmd": comando, "cwd": "", "cd": "",
        "n": n, "fonte": int((estado.get("padrao") or {}).get("fonteTerminal") or 14),
        "x": x, "y": y, "w": w, "h": h, "z": max([p.get("z") or 0 for p in paineis] + [10]) + 1,
        "min": False, "fix": False, "antes": None, "origem": "cw",
        "harness": harness_id, "modelo": modelo, "tier": tier,
        "nome": ((c.get("nome") or "").strip() or None),      # titulo do card (`cw novo --nome`)
    }
    # O processo sobe AGORA, como o ws_pty faria: quando a janela desenhar o
    # card e conectar, vai reatar nele.
    cols, rows = int(c.get("cols") or PADRAO[1]), int(c.get("rows") or PADRAO[0])
    if servidor:
        comando_real = core.comando_ssh(alvo["id"], cfg) or comando
        pasta = os.path.expanduser("~")
    else:
        comando_real = comando
        pasta = alvo.get("caminho") or os.path.expanduser("~")
        if not os.path.isdir(pasta):
            pasta = os.path.expanduser("~")
    area = area_atual()
    try:
        sessao = SessaoPty(terminal_id, _argv(shell, comando_real), pasta, (max(rows, 5), max(cols, 20)), area=area)
        sessao.comando = comando_real
    except Exception as exc:                                # noqa: BLE001
        raise HTTPException(status_code=500, detail="nao subiu o terminal: %s: %s" % (type(exc).__name__, exc))
    SESSOES[terminal_id] = sessao
    paineis.append(definicao)
    estado["paineis"] = paineis
    areas.gravar_estado(estado, area_atual())
    definicao["area"] = area
    emitir("novo_painel", {"def": definicao, "area": area})
    return definicao


@app.delete("/api/paineis/{terminal_id}")
def api_fechar_painel(terminal_id: str, t: str = Query(default="")):
    """Fecha o painel de vez: mata o processo, tira do canvas.json, avisa a janela."""
    _confere(t)
    area = area_do_painel(terminal_id) or area_atual()
    s = SESSOES.pop(terminal_id, None)
    if s:
        s.encerrar()
    estado = areas.ler_estado(area)
    antes = len(estado.get("paineis", []))
    estado["paineis"] = [p for p in estado.get("paineis", []) if p.get("terminal_id") != terminal_id]
    if len(estado["paineis"]) != antes:
        areas.gravar_estado(estado, area)
    emitir("fechar_painel", {"id": terminal_id, "area": area})
    return {"ok": True, "encerrado": bool(s), "removido": len(estado["paineis"]) != antes}






def encerrar_tudo():
    """Fechar o app: grava a tela de todo mundo e mata os processos SEM apagar
    as telas — na proxima abertura cada painel volta mostrando onde parou."""
    gravar_sessoes_sujas()
    for s in list(SESSOES.values()):
        s.encerrar(apagar=False)
    SESSOES.clear()
