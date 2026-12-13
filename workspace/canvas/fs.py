"""
fs.py — a arvore de arquivos (somente leitura) dos projetos locais e dos servidores, com UMA interface.

A lateral de arquivos do canvas nao sabe se a pasta esta no disco ou numa VPS: pede `obter(raiz_id)` e usa
`listar` / `buscar`. Local e `p:<caminho>`; servidor e `h:<id>` (o mesmo id do hosts.json; `h:<id>|<pasta>`,
o id de um projeto mapeado do servidor, cai no mesmo host).

So navegar: nao ha ler, escrever, criar, renomear nem excluir. Segredo continua marcado na listagem
(`segredo: true`, pelo `eh_segredo()` do segredos.py) e a busca por conteudo nunca abre segredo.
"""

import errno
import logging
import os
import posixpath
import re
import shlex
import socket
import stat
import sys
import threading
import time

# O paramiko imprime "Socket exception ..." no stderr pela thread do transporte toda vez que um servidor
# derruba a conexao. O erro real ja chega pelo ErroFs.
logging.getLogger("paramiko").setLevel(logging.CRITICAL)

_AQUI = os.path.dirname(os.path.abspath(__file__))
_PAI = os.path.dirname(_AQUI)
if _PAI not in sys.path:
    sys.path.insert(0, _PAI)

import segredos                                  # noqa: E402  (eh_segredo, eh_binario, IGNORAR)
import ssh_hosts                                 # noqa: E402

CABECA = 8192                        # bytes lidos para decidir se e binario

# ------------------------------------------------------------------ busca
# Uma busca sem teto trava o app: `os.walk` num projeto com 200k arquivos, ou um `grep -r` numa VPS,
# seguram a resposta ate o navegador desistir. Os tetos abaixo existem para a busca SEMPRE responder.
LIMITE_BUSCA = 200                   # resultados devolvidos
TETO_VARREDURA = 40000               # arquivos olhados antes de desistir
SEGUNDOS_BUSCA = 6.0                 # relogio: responder incompleto > nao responder
MAX_POR_ARQUIVO = 5                  # linhas por arquivo na busca por conteudo
LIMITE_GREP = 1024 * 1024            # arquivo maior que 1 MB nao entra no conteudo
TRECHO = 160                         # caracteres do pedaco de linha mostrado


class ErroFs(Exception):
    """Erro que vira resposta 4xx com a mensagem para o usuario."""


def _decodificar(dados):
    try:
        return dados.decode("utf-8")
    except UnicodeDecodeError:
        return dados.decode("latin-1")


def _entrada(nome, eh_pasta, tam, mtime):
    return {"nome": nome, "tipo": "d" if eh_pasta else "f",
            "tam": 0 if eh_pasta else int(tam or 0), "mod": int(mtime or 0),
            "segredo": (not eh_pasta) and segredos.eh_segredo(nome)}


def _termo(termo):
    """Uma letra so casa com meio projeto e a resposta vira lixo — o piso e 2."""
    termo = (termo or "").strip()
    if len(termo) < 2:
        raise ErroFs("a busca precisa de pelo menos 2 caracteres")
    return termo


def _trecho(linha, alvo):
    """O pedaco mostrado tem de conter o que ele procurou: a janela e centrada no achado."""
    linha = linha.rstrip("\r\n").replace("\t", "    ")
    if len(linha) <= TRECHO:
        return linha.strip()
    ini = max(0, linha.lower().find(alvo) - TRECHO // 3)
    return ("…" if ini else "") + linha[ini:ini + TRECHO].strip()


# ------------------------------------------------------------------ local

class FsLocal:
    tipo = "local"

    def __init__(self, raiz):
        self.raiz = os.path.realpath(raiz)
        if not os.path.isdir(self.raiz):
            raise ErroFs("pasta nao existe: %s" % raiz)

    def _abs(self, rel):
        """Confina tudo a raiz do projeto. `..` que escape vira erro, nao passeio pelo disco."""
        alvo = os.path.realpath(os.path.join(self.raiz, (rel or "").lstrip("/\\")))
        if alvo != self.raiz and not alvo.startswith(self.raiz + os.sep):
            raise ErroFs("caminho fora do projeto")
        return alvo

    def listar(self, rel=""):
        pasta = self._abs(rel)
        out = []
        with os.scandir(pasta) as it:
            for e in it:
                if e.name in segredos.IGNORAR:
                    continue
                try:
                    st = e.stat(follow_symlinks=False)
                except OSError:
                    continue
                out.append(_entrada(e.name, e.is_dir(follow_symlinks=False), st.st_size, st.st_mtime))
        out.sort(key=lambda x: (x["tipo"] != "d", x["nome"].lower()))
        return out

    def buscar(self, termo, rel="", conteudo=False, limite=LIMITE_BUSCA):
        """Varre a arvore INTEIRA a partir de `rel` — por nome ou por conteudo.

        - Segredo nao entra na busca por conteudo: `.env` e chave nunca sao ABERTOS aqui. Voltam contados.
        - O lixo nao conta (`node_modules`, `.git`, `dist`...).
        - Cortou, avisa: `truncado` sobe para a tela dizer "tem mais".
        """
        termo = _termo(termo)
        alvo = termo.lower()
        caminho_alvo = ("/" in termo) or ("\\" in termo)
        alvo_caminho = alvo.replace("\\", "/")
        base = self._abs(rel)
        itens, varridos, n_segredos, truncado = [], 0, 0, False
        prazo = time.time() + SEGUNDOS_BUSCA
        for pasta, dirs, arqs in os.walk(base):
            dirs[:] = [d for d in sorted(dirs) if d not in segredos.IGNORAR]
            if truncado:
                break
            for nome in ([] if conteudo else dirs) + sorted(arqs):
                if len(itens) >= limite or varridos >= TETO_VARREDURA or time.time() > prazo:
                    truncado = True
                    break
                varridos += 1
                cheio = os.path.join(pasta, nome)
                relativo = os.path.relpath(cheio, self.raiz)
                if not conteudo:
                    onde = (relativo if caminho_alvo else nome).lower().replace("\\", "/")
                    if alvo_caminho not in onde:
                        continue
                    itens.append(self._achado(cheio, relativo, nome))
                    continue
                if segredos.eh_segredo(nome):
                    n_segredos += 1
                    continue
                if segredos.eh_binario(nome):
                    continue
                try:
                    if os.path.getsize(cheio) > LIMITE_GREP:
                        continue
                    with open(cheio, "rb") as f:
                        dados = f.read(LIMITE_GREP)
                except OSError:
                    continue
                if b"\x00" in dados[:CABECA]:
                    continue
                achados = 0
                for n, linha in enumerate(_decodificar(dados).splitlines(), 1):
                    if alvo not in linha.lower():
                        continue
                    achados += 1
                    itens.append(dict(self._achado(cheio, relativo, nome), linha=n, trecho=_trecho(linha, alvo)))
                    if achados >= MAX_POR_ARQUIVO or len(itens) >= limite:
                        break
        return {"itens": itens, "truncado": truncado, "varridos": varridos,
                "segredos": n_segredos, "termo": termo}

    def _achado(self, cheio, relativo, nome):
        try:
            st = os.stat(cheio)
            tam, mod, pasta = st.st_size, st.st_mtime, stat.S_ISDIR(st.st_mode)
        except OSError:
            tam, mod, pasta = 0, 0, False
        d = _entrada(nome, pasta, tam, mod)
        d["caminho"] = relativo
        return d


# ------------------------------------------------------------------- sftp

class FsSftp:
    """Uma conexao por host, preguicosa, com reconexao em queda.

    O paramiko nao e thread-safe e o FastAPI roda estas funcoes num pool de threads — por isso o lock por
    host. Sem ele, dois cliques rapidos na arvore corrompem o canal.
    """
    tipo = "sftp"

    TCP_TIMEOUT = 4          # porta fechada/filtrada falha aqui, em 4s, com motivo
    SSH_TIMEOUT = 12         # handshake + auth

    def __init__(self, host, key_path):
        self.host = host
        self.key_path = key_path
        self.cli = None
        self.sftp = None
        self.lock = threading.RLock()
        self.home = None
        self.raiz = None
        self.ultimo_uso = 0

    # ------------------------------------------------------------ conexao
    def _porta_responde(self):
        """Antes de qualquer SSH: a porta abre? Servidor desligado ou firewall falham aqui, com motivo."""
        s = socket.socket()
        s.settimeout(self.TCP_TIMEOUT)
        try:
            s.connect((self.host.get("hostname"), int(self.host.get("port") or 22)))
            return True
        except OSError:
            return False
        finally:
            s.close()

    def _garantir(self):
        if self.sftp is not None:
            return
        hp = "%s:%s" % (self.host.get("hostname"), self.host.get("port") or 22)
        if not self._porta_responde():
            raise ErroFs("sem resposta em %s (servidor desligado, firewall, ou a porta cadastrada nao e a do SSH)" % hp)
        try:
            self.cli = ssh_hosts.connect(self.host, key_path=self.key_path, timeout=self.SSH_TIMEOUT)
        except Exception as exc:                            # noqa: BLE001
            nome = type(exc).__name__
            if "Authentication" in nome:
                raise ErroFs("chave recusada por %s — instale a chave na central HOSTS" % hp)
            if "timed out" in str(exc).lower() or nome in ("timeout", "TimeoutError"):
                raise ErroFs("a porta abre mas o SSH nao completa o handshake em %ds" % self.SSH_TIMEOUT)
            raise ErroFs("%s: %s" % (nome, str(exc)[:120]))
        self.sftp = self.cli.open_sftp()
        self.home = self.sftp.normalize(".")
        rp = self.host.get("remote_path") or ""
        self.raiz = self._expandir(rp) if rp else self.home

    def _derrubar(self):
        for o in (self.sftp, self.cli):
            try:
                if o:
                    o.close()
            except Exception:                               # noqa: BLE001
                pass
        self.sftp = self.cli = None

    # errnos que o SFTP devolve para "o ARQUIVO tem problema" — nao sao queda de conexao e nao podem
    # derrubar o canal (o paramiko sinaliza "nao existe" com IOError(ENOENT), subclasse de OSError).
    ERRNO_DE_ARQUIVO = {errno.ENOENT, errno.EACCES, errno.EEXIST, errno.ENOTDIR,
                        errno.EISDIR, errno.ENOTEMPTY, errno.EPERM, errno.EINVAL}

    def _com(self, fn):
        """Roda `fn(sftp)`. So RECONECTA (uma vez) se a conexao JA EXISTIA e caiu no meio."""
        with self.lock:
            self.ultimo_uso = time.time()
            tentativas = (1, 2) if self.sftp is not None else (1,)
            for tentativa in tentativas:
                try:
                    self._garantir()
                    return fn(self.sftp)
                except ErroFs:
                    raise
                except (OSError, EOFError) as exc:
                    if getattr(exc, "errno", None) in self.ERRNO_DE_ARQUIVO:
                        raise                               # erro do arquivo, canal esta bom
                    self._derrubar()
                    if tentativa == tentativas[-1]:
                        raise ErroFs("conexao com o servidor caiu: %s" % exc)
                except Exception as exc:                    # noqa: BLE001
                    if type(exc).__name__ in ("SSHException", "ChannelException", "timeout"):
                        self._derrubar()
                        if tentativa == tentativas[-1]:
                            raise ErroFs("conexao com o servidor caiu: %s" % exc)
                        continue
                    raise

    def fechar(self):
        with self.lock:
            self._derrubar()

    # ----------------------------------------------------------- caminhos
    def _expandir(self, caminho):
        """`~` e `~/x` (como vem do remote_path e do mapa de projetos) viram a home do usuario no servidor."""
        if caminho == "~" or caminho.startswith("~/"):
            return posixpath.normpath((self.home or "/") + caminho[1:])
        return caminho

    def _abs(self, rel):
        """No servidor NAO ha confinamento: e a VPS dele. Absoluto vale como esta; relativo parte da raiz."""
        rel = self._expandir(rel or "")
        if rel.startswith("/"):
            return posixpath.normpath(rel)
        return posixpath.normpath(posixpath.join(self.raiz or "/", rel))

    # ------------------------------------------------------------ operacoes
    def listar(self, rel=""):
        def fn(s):
            pasta = self._abs(rel)
            out = [_entrada(a.filename, stat.S_ISDIR(a.st_mode or 0), a.st_size, a.st_mtime)
                   for a in s.listdir_attr(pasta)]
            out.sort(key=lambda x: (x["tipo"] != "d", x["nome"].lower()))
            return {"caminho": pasta, "itens": out}
        return self._com(fn)

    # Busca remota NAO e listdir recursivo: quem varre e o proprio servidor, com `find`/`grep` (so leitura), e
    # o que trafega e so a resposta. O termo vai SEMPRE por shlex.quote: o campo de busca nao pode virar linha
    # de comando na VPS.
    PODAS = ("node_modules", ".git", "__pycache__", ".venv", "venv", "dist",
             "build", ".next", "vendor", ".cache", "site-packages")
    SEGREDOS = (".env", ".env.*", "*.key", "*.pem", "*.p12", "*.pfx", "*.ppk",
                "id_rsa", "id_ed25519", "credentials", "secrets", ".netrc")

    def buscar(self, termo, rel="", conteudo=False, limite=LIMITE_BUSCA):
        termo = _termo(termo)
        q = shlex.quote

        def fn(s):
            base = self._abs(rel)
            if conteudo:
                excluir = " ".join("--exclude=%s" % q(x) for x in self.SEGREDOS)
                excluir += " " + " ".join("--exclude-dir=%s" % q(p) for p in self.PODAS)
                cmd = ("grep -rIins -m %d %s -e %s -- %s 2>/dev/null | head -n %d"
                       % (MAX_POR_ARQUIVO, excluir, q(termo), q(base), limite))
            else:
                podar = " -o ".join("-name %s" % q(p) for p in self.PODAS)
                cmd = ("find %s \\( %s \\) -prune -o -iname %s -printf '%%y\\t%%s\\t%%T@\\t%%p\\n' "
                       "2>/dev/null | head -n %d" % (q(base), podar, q("*%s*" % termo), limite))
            return self._rodar(cmd)
        saida = self._com(fn)
        itens = []
        for linha in saida.splitlines():
            achado = self._linha_grep(linha, termo) if conteudo else self._linha_find(linha)
            if achado:
                itens.append(achado)
        return {"itens": itens[:limite], "truncado": len(itens) >= limite,
                "varridos": len(itens), "segredos": 0, "termo": termo}

    def _rodar(self, cmd):
        _, out, _ = self.cli.exec_command(cmd, timeout=SEGUNDOS_BUSCA * 4)
        return out.read().decode("utf-8", "replace")

    def _linha_find(self, linha):
        partes = linha.split("\t", 3)
        if len(partes) != 4:
            return None
        tipo, tam, mod, caminho = partes
        d = _entrada(posixpath.basename(caminho), tipo == "d", tam, float(mod or 0))
        d["caminho"] = caminho
        return d

    def _linha_grep(self, linha, termo):
        partes = linha.split(":", 2)                  # `arquivo:numero:texto` — o texto pode ter ":", o numero nao
        if len(partes) != 3 or not partes[1].isdigit():
            return None
        caminho, n, texto = partes
        d = _entrada(posixpath.basename(caminho), False, 0, 0)
        d.update(caminho=caminho, linha=int(n), trecho=_trecho(texto, termo.lower()))
        return d


# ------------------------------------------------------------------- pool

_POOL = {}
_POOL_LOCK = threading.Lock()


def obter(raiz_id):
    """'p:<caminho>' -> FsLocal novo (barato); 'h:<id>' ou 'h:<id>|<pasta>' -> FsSftp do pool (um por host)."""
    raiz_id = raiz_id or ""
    if raiz_id.startswith("p:"):
        return FsLocal(raiz_id[2:])
    if raiz_id.startswith("h:"):
        hid = raiz_id[2:].split("|", 1)[0]
        with _POOL_LOCK:
            if hid not in _POOL:
                data = ssh_hosts.load_hosts()
                host = ssh_hosts.get(data, hid)
                if not host:
                    raise ErroFs("servidor desconhecido: %s" % hid)
                _POOL[hid] = FsSftp(host, ssh_hosts.key_for(data, host))
            return _POOL[hid]
    raise ErroFs("raiz invalida")


def fechar_tudo():
    with _POOL_LOCK:
        for f in _POOL.values():
            f.fechar()
        _POOL.clear()


# ------------------------------------------------ caminho impresso -> arquivo

# Caminho impresso num terminal vem sujo: entre aspas, parenteses, virgula colada. Isso sai antes de perguntar
# ao disco. O `.` NAO entra: `.env` e `.gitignore` comecam com ele.
LIXO_BORDA = "\"'`()[]<>{},;:"
UNIDADE = re.compile(r"^[A-Za-z]:[\\/]")


def resolver(raiz_id, texto, base=""):
    """De um caminho IMPRESSO para um arquivo/pasta que existe de verdade, e de qual raiz ele e.

    Local, o que volta e a raiz do PROJETO que contem o caminho. Fora de todo projeto (e fora da pasta pedida)
    a resposta e nao: um log com `~/.ssh/id_rsa` nao vira caminho navegavel.
    """
    alvo = (texto or "").strip().strip(LIXO_BORDA).strip()
    if not alvo:
        raise ErroFs("caminho vazio")
    if len(alvo) > 400:
        raise ErroFs("caminho comprido demais para ser caminho")
    if raiz_id.startswith("h:"):
        return _resolver_remoto(raiz_id, alvo, base)
    if raiz_id.startswith("p:"):
        return _resolver_local(obter(raiz_id).raiz, alvo)
    raise ErroFs("raiz invalida")


def _resolver_local(cwd, alvo):
    absoluto = os.path.isabs(alvo) or bool(UNIDADE.match(alvo))
    tentativas = [alvo] if absoluto else []
    tentativas.append(os.path.join(cwd, alvo.lstrip("\\/")))
    for cand in tentativas:
        try:
            real = os.path.realpath(cand)
            st = os.stat(real)
        except OSError:
            continue
        raiz = _dono(real, cwd)
        if not raiz:
            return {"ok": False, "motivo": "fora dos projetos: %s" % alvo}
        return {"ok": True, "raiz": "p:" + raiz, "tipo_raiz": "local",
                "caminho": "" if real == raiz else os.path.relpath(real, raiz),
                "tipo": "d" if stat.S_ISDIR(st.st_mode) else "f",
                "nome": os.path.basename(real)}
    return {"ok": False, "motivo": "nao achei: %s" % alvo}


def _dono(alvo, cwd):
    """A raiz do projeto que contem `alvo` (a mais funda); senao a pasta pedida; senao nada."""
    import core

    def dentro(raizes):
        achou = [r for r in raizes if alvo == r or alvo.startswith(r + os.sep)]
        return max(achou, key=len) if achou else ""
    return (dentro([os.path.realpath(p["caminho"]) for p in core.projetos()])
            or (dentro([os.path.realpath(cwd)]) if cwd else ""))


def _resolver_remoto(raiz_id, alvo, base):
    f = obter(raiz_id)

    def fn(s):
        caminho = f._abs(alvo if alvo.startswith(("/", "~")) else posixpath.join(base or f.raiz or "/", alvo))
        st = s.stat(caminho)
        return {"ok": True, "raiz": raiz_id, "tipo_raiz": "servidor",
                "caminho": caminho, "nome": posixpath.basename(caminho),
                "tipo": "d" if stat.S_ISDIR(st.st_mode or 0) else "f"}
    try:
        return f._com(fn)
    except (OSError, IOError, ErroFs):
        return {"ok": False, "motivo": "nao achei no servidor: %s" % alvo}
