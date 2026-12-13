"""
_guarda/sitecustomize.py — a trava que impede um gate de apagar o proprio projeto.

06-09-2026, duas vezes no mesmo dia: `teste_git_canvas.py` reatribuiu a variavel que o
`finally` apaga (`raiz = tempfile.mkdtemp(...)` virou `raiz = dirname(dirname(__file__))`)
e o `shutil.rmtree(raiz)` do fim levou a `workspace/` inteira — saindo VERDE, 52 asseroes
ok. Como o hook global de `PreToolUse` apontava para um arquivo la dentro, o Claude Code
parou de funcionar em TODOS os projetos.

Consertar aquele gate resolve aquele gate. Isto aqui resolve a CLASSE: `testar.py` poe esta
pasta no `PYTHONPATH` de todo subprocesso de teste, o Python importa `sitecustomize`
sozinho na subida, e a partir dai `shutil.rmtree`, `os.rmdir`, `os.remove` e `os.unlink`
passam por uma conferencia de caminho antes de tocar no disco.

Zonas protegidas (apagar dentro delas nunca e coisa de teste):
  - a raiz do repo do projeto (a pasta que contem `workspace/`);
  - a pasta de estado REAL do usuario (`~/ClaudeWorkspace`).

Fora dali nao mexe em nada — `tempfile.gettempdir()` continua livre, que e onde teste
apaga de verdade.

A recusa e RUIDOSA de proposito: imprime a pilha no stderr e levanta `PermissionError`.
Gate que tentava apagar o projeto tem de ficar VERMELHO; o desastre anterior foi silencioso
justamente porque apagar tudo e passar verde eram a mesma saida.

Desligar (so para depurar a propria trava): `CW_GUARDA=0` no ambiente.
"""

import os
import shutil
import sys
import traceback

_AQUI = os.path.dirname(os.path.abspath(__file__))                 # .../workspace/canvas/_guarda
_CANVAS = os.path.dirname(_AQUI)                                   # .../workspace/canvas
_REPO = os.path.dirname(os.path.dirname(_CANVAS))                  # .../CLAUDE-KIT

# Fontes de codigo e conteudo: nenhum teste tem motivo para apagar um destes.
EXTENSOES = (".py", ".js", ".css", ".html", ".md", ".sh", ".ico", ".png")


def _norm(p):
    try:
        return os.path.normcase(os.path.realpath(str(p)))
    except (OSError, ValueError, TypeError):
        return None


def _zonas():
    z = [_norm(_REPO)]
    estado = os.path.join(os.path.expanduser("~"), "ClaudeWorkspace")
    z.append(_norm(estado))
    return [x for x in z if x]


ZONAS = _zonas()
ORIGINAIS = {}


def _protegido(caminho):
    """True se `caminho` esta DENTRO de uma zona protegida (ou e a propria zona)."""
    alvo = _norm(caminho)
    if not alvo:
        return False
    for z in ZONAS:
        if alvo == z or alvo.startswith(z + os.sep):
            return True
    return False


def _recusar(operacao, caminho, motivo):
    linha = "[GUARDA] RECUSADO %s(%s) — %s" % (operacao, caminho, motivo)
    print(linha, file=sys.stderr)
    print("[GUARDA] quem chamou:", file=sys.stderr)
    for l in traceback.format_stack()[:-2][-6:]:
        print("   " + l.rstrip(), file=sys.stderr)
    # [FALHA] na linha para o testar.py mostrar o motivo no resumo do gate.
    print("  [FALHA] %s" % linha, file=sys.stderr)
    raise PermissionError(linha)


def _instalar():
    if os.environ.get("CW_GUARDA") == "0":
        return
    if getattr(shutil, "_cw_guarda", False):
        return

    _rmtree, _rmdir, _remove, _unlink = shutil.rmtree, os.rmdir, os.remove, os.unlink
    # Guardadas para o gate da propria trava limpar a fixture que ele cria dentro do repo.
    # Nao e porta dos fundos: quem chama precisa importar este modulo de proposito.
    ORIGINAIS.update(rmtree=_rmtree, rmdir=_rmdir, remove=_remove, unlink=_unlink)

    def rmtree(path, *a, **kw):
        if _protegido(path):
            _recusar("shutil.rmtree", path, "apagar pasta dentro do projeto ou do estado real")
        return _rmtree(path, *a, **kw)

    def _completo(path, kw):
        """No Linux o `shutil.rmtree` apaga por descritor: chama `os.unlink(nome, dir_fd=fd)` com o
        nome RELATIVO ao pai, que resolveria contra o cwd. Com `dir_fd`, o pai vem de /proc/self/fd."""
        fd = kw.get("dir_fd")
        if fd is None:
            return path
        try:
            return os.path.join(os.readlink("/proc/self/fd/%d" % fd), str(path))
        except OSError:
            return path

    def rmdir(path, *a, **kw):
        if _protegido(_completo(path, kw)):
            _recusar("os.rmdir", _completo(path, kw), "apagar pasta dentro do projeto ou do estado real")
        return _rmdir(path, *a, **kw)

    def _apagar_arquivo(nome, original, path, a, kw):
        # Arquivo solto e menos grave que uma arvore: so recusa se for FONTE dentro do repo.
        if _protegido(_completo(path, kw)) and str(path).lower().endswith(EXTENSOES):
            _recusar(nome, _completo(path, kw), "apagar arquivo-fonte dentro do projeto")
        return original(path, *a, **kw)

    def remove(path, *a, **kw):
        return _apagar_arquivo("os.remove", _remove, path, a, kw)

    def unlink(path, *a, **kw):
        return _apagar_arquivo("os.unlink", _unlink, path, a, kw)

    shutil.rmtree, os.rmdir, os.remove, os.unlink = rmtree, rmdir, remove, unlink
    shutil._cw_guarda = True


try:
    _instalar()
except BaseException:                                              # noqa: BLE001
    # A trava nunca pode ser o motivo de um gate nao subir.
    pass
