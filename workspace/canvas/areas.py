"""
areas.py — AREAS DE TRABALHO (03-09-2026, pedido dele): uma por pasta de projeto, isoladas.

A area "principal" e a pasta de estado de sempre — nada migra. Cada outra area e a subpasta
areas/<id>/ com o MESMO conjunto de arquivos (canvas.json, tarefas.json, auditoria.jsonl,
cenario.json, cenarios/, agentes.json, grafo.json). O daemon segura os terminais de todas;
cada painel sabe a area dele (CW_AREA no ambiente e `sessao.area`); o `cw` de um painel so
enxerga a area dele. O indice fica em areas.json (id, nome, caminho, ativa).
"""

import json
import os
import re
import shutil
import time
import unicodedata

import core

PRINCIPAL = "principal"


def pasta(area=None):
    base = core.pasta_estado()
    a = (area or PRINCIPAL).strip()
    return base if a == PRINCIPAL else os.path.join(base, "areas", a)


def caminho_indice():
    return os.path.join(core.pasta_estado(), "areas.json")


def _ler_indice():
    try:
        with open(caminho_indice(), encoding="utf-8") as f:
            d = json.load(f)
        if isinstance(d, dict) and isinstance(d.get("areas"), list):
            return d
    except (OSError, ValueError):
        pass
    return {"areas": [], "ativa": PRINCIPAL}


def _gravar_indice(d):
    os.makedirs(core.pasta_estado(), exist_ok=True)
    tmp = caminho_indice() + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, indent=1)
    os.replace(tmp, caminho_indice())


def lista():
    """Na ordem guardada em `ordem` (arrastar as abas); sem ela: a principal primeiro, depois a de criacao."""
    d = _ler_indice()
    out = [{"id": PRINCIPAL, "nome": d.get("nome_principal") or "Principal", "caminho": None, "criado_em": None}]
    for a in d["areas"]:
        if isinstance(a, dict) and a.get("id") and a["id"] != PRINCIPAL:
            out.append(a)
    pos = {i: n for n, i in enumerate(d.get("ordem") or []) if isinstance(i, str)}
    # sort estavel: area fora da `ordem` (criada depois) fica no fim, na ordem de criacao
    out.sort(key=lambda a: pos.get(a["id"], len(pos)))
    return out


def ids():
    return [a["id"] for a in lista()]


def existe(area):
    return (area or PRINCIPAL) in ids()


def obter(area):
    return next((a for a in lista() if a["id"] == (area or PRINCIPAL)), None)


def slug(nome):
    s = unicodedata.normalize("NFKD", nome or "").encode("ascii", "ignore").decode("ascii").lower()
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    return s[:32] or "area"


def criar(nome, caminho=None):
    nome = (nome or "").strip()
    if not nome:
        raise ValueError("nome da area vazio")
    d = _ler_indice()
    usados = set(ids())
    base = "a-" + slug(nome)
    aid, n = base, 2
    while aid in usados:
        aid = "%s-%d" % (base, n)
        n += 1
    a = {"id": aid, "nome": nome[:60], "caminho": os.path.normpath(caminho) if caminho else None,
         "criado_em": time.strftime("%d-%m-%Y %H:%M:%S")}
    d["areas"].append(a)
    _gravar_indice(d)
    os.makedirs(pasta(aid), exist_ok=True)
    return a




def renomear(area, nome):
    """Troca so o NOME da aba; o id (pasta e estado em disco) fica, entao nada se perde."""
    nome = (nome or "").strip()[:60]
    if not nome:
        raise ValueError("nome da area vazio")
    if not existe(area):
        raise ValueError("area desconhecida: %s" % area)
    d = _ler_indice()
    if area == PRINCIPAL:
        d["nome_principal"] = nome
    else:
        for x in d["areas"]:
            if x.get("id") == area:
                x["nome"] = nome
    _gravar_indice(d)
    return obter(area)


def reordenar(ordem):
    """Guarda a ordem das abas. Ignora id desconhecido; area que faltar na lista vai para o fim."""
    d = _ler_indice()
    d["ordem"] = [i for i in dict.fromkeys(ordem or []) if existe(i)]
    _gravar_indice(d)
    return ids()


def ativa():
    a = _ler_indice().get("ativa") or PRINCIPAL
    return a if existe(a) else PRINCIPAL


def definir_ativa(area):
    d = _ler_indice()
    d["ativa"] = area if existe(area) else PRINCIPAL
    _gravar_indice(d)
    return d["ativa"]


def caminho_estado(area=None):
    a = (area or PRINCIPAL).strip()
    return core.ESTADO_PATH if a == PRINCIPAL else os.path.join(pasta(a), "canvas.json")


def ler_estado(area=None):
    a = (area or PRINCIPAL).strip()
    return core.ler_estado() if a == PRINCIPAL else core.ler_estado(caminho_estado(a))


def gravar_estado(d, area=None):
    a = (area or PRINCIPAL).strip()
    if a == PRINCIPAL:
        return core.gravar_estado(d)
    os.makedirs(pasta(a), exist_ok=True)
    return core.gravar_estado(d, caminho_estado(a))


def todas_paineis():
    """[(area_id, def)] de todas as areas."""
    out = []
    for a in ids():
        for p in ler_estado(a).get("paineis", []):
            out.append((a, p))
    return out


def area_do_painel(terminal_id):
    for a, p in todas_paineis():
        if p.get("terminal_id") == terminal_id:
            return a
    return None


def remover(area):
    """Apaga uma area SEM paineis (a principal nunca)."""
    a = (area or "").strip()
    if a == PRINCIPAL or not a:
        raise ValueError("a area principal nao se remove")
    if not existe(a):
        raise ValueError("area desconhecida: %s" % a)
    if ler_estado(a).get("paineis"):
        raise ValueError("a área \"%s\" ainda tem terminais; feche-os antes de remover" % obter(a)["nome"])
    shutil.rmtree(pasta(a), ignore_errors=True)
    d = _ler_indice()
    d["areas"] = [x for x in d["areas"] if x.get("id") != a]
    d["ordem"] = [x for x in d.get("ordem") or [] if x != a]
    if d.get("ativa") == a:
        d["ativa"] = PRINCIPAL
    _gravar_indice(d)
    return True
