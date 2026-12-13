"""
hosts_acesso.py
Login (so senha) da tela de servidores SSH. A senha existe so como hash
Argon2id em <config>/acesso.json (modo 600); a sessao vive na memoria do
processo. O primeiro acesso so se cria pelo terminal (hosts_cli.py acesso), nunca
pelo navegador: quem abrir a pagina antes de voce nao consegue "tomar" a conta.
"""

import json
import os
import secrets
import threading
import time

import ssh_hosts

SESSAO_TTL = 8 * 3600
MAX_FALHAS = 5                  # tentativas, na janela abaixo
JANELA = 900                    # 15 min: com PIN de 6 digitos, 5 tentativas/15 min tornam a forca bruta inviavel
SENHA_MIN = 12
PIN_MIN = 6                     # so digitos
CHAVE = "acesso"                # limite de tentativas unico: so ha uma senha

_TRAVA = threading.Lock()
_sessoes = {}                   # token -> (expira em, hash da senha no login)
MAX_CHAVES = 1000               # teto do dicionario de falhas
_falhas = {}                    # chave -> [instantes das tentativas]
_DUMMY = None


def _ph():
    from argon2 import PasswordHasher
    return PasswordHasher()


def caminho():
    return os.path.join(ssh_hosts.config_dir(), "acesso.json")


def configurado():
    return os.path.exists(caminho())


def criar(senha):
    """Cria ou troca a senha. Levanta ValueError com a regra que falhou."""
    senha = senha or ""
    if not (len(senha) >= SENHA_MIN or (senha.isascii() and senha.isdigit() and len(senha) >= PIN_MIN)):
        raise ValueError("senha: minimo de %d caracteres, ou PIN de %d digitos ou mais"
                         % (SENHA_MIN, PIN_MIN))
    corpo = json.dumps({"hash": _ph().hash(senha)})
    pasta = os.path.dirname(caminho())
    os.chmod(pasta, 0o700)
    tmp = os.path.join(pasta, ".acesso.%s.tmp" % secrets.token_hex(6))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(corpo)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, caminho())
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise
    # Trocar a senha muda o hash; sessao_valida() compara o hash do login com o
    # atual, entao as sessoes abertas morrem mesmo vindo de outro processo (CLI).


def _carregar():
    try:
        with open(caminho(), "r", encoding="utf-8") as f:
            d = json.load(f)
        return d["hash"]
    except (OSError, ValueError, KeyError):
        return None


def _verificar(senha):
    """Mesmo custo de tempo com acesso criado ou nao."""
    global _DUMMY
    from argon2.exceptions import InvalidHashError, VerificationError
    cred = _carregar()
    if _DUMMY is None:
        _DUMMY = _ph().hash("dummy-" + secrets.token_hex(8))
    alvo = cred or _DUMMY
    try:
        ok = _ph().verify(alvo, senha or "")
    except (VerificationError, InvalidHashError):
        ok = False
    return bool(ok and cred)


def _reservar(chave):
    """Confere a janela e ja registra a tentativa, tudo sob a trava: sem race."""
    agora = time.time()
    with _TRAVA:
        f = [t for t in _falhas.get(chave, []) if agora - t < JANELA]
        if len(f) >= MAX_FALHAS:
            _falhas[chave] = f
            return max(1, int(JANELA - (agora - f[0])) + 1)
        if chave not in _falhas and len(_falhas) >= MAX_CHAVES:
            for k in [k for k, v in _falhas.items() if not v or agora - v[-1] >= JANELA]:
                del _falhas[k]
            if len(_falhas) >= MAX_CHAVES:             # ainda cheio: descarta o mais antigo
                del _falhas[min(_falhas, key=lambda k: _falhas[k][0])]
        f.append(agora)
        _falhas[chave] = f
    return 0


def login(senha):
    """Devolve (token, 0), (None, 0) senha errada, ou (None, segundos) bloqueado."""
    w = _reservar(CHAVE)
    if w:
        return None, w
    if not _verificar(senha):
        return None, 0
    cred = _carregar()
    token = secrets.token_urlsafe(32)
    with _TRAVA:
        _falhas.pop(CHAVE, None)
        _sessoes[token] = (time.time() + SESSAO_TTL, cred or "")
    return token, 0


def sessao_valida(token):
    if not token:
        return False
    agora = time.time()
    cred = _carregar()
    with _TRAVA:
        for t in [t for t, (exp, _h) in _sessoes.items() if exp < agora]:
            del _sessoes[t]
        sessao = _sessoes.get(token)
    return bool(sessao and cred and sessao[1] == cred)


def sair(token):
    with _TRAVA:
        _sessoes.pop(token, None)
