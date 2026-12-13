"""pty_unix.py — PTY de verdade no Linux, com a superficie do antigo PTY do Windows.

`SessaoPty` (server.py) so conhece esta superficie: `spawn`, `read`, `write`, `setwinsize`,
`isalive`, `exitstatus`, `terminate`, `close` e `pid`. O filho vira lider de sessao e o PTY e o
terminal de controle dele, entao Ctrl+C (byte 0x03) gera SIGINT no grupo em primeiro plano.
"""

import codecs
import errno
import fcntl
import os
import pty
import signal
import struct
import subprocess
import termios


class PtyProcess:
    def __init__(self, proc, mestre):
        self._proc = proc
        self._mestre = mestre
        self.pid = proc.pid
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._fechado = False

    @classmethod
    def spawn(cls, argv, cwd=None, env=None, dimensions=(30, 100)):
        mestre, escravo = pty.openpty()
        try:
            cls._dimensionar(mestre, *dimensions)

            def filho():
                os.setsid()
                fcntl.ioctl(0, termios.TIOCSCTTY, 0)

            proc = subprocess.Popen(
                list(argv), cwd=cwd or None, env=env, stdin=escravo, stdout=escravo,
                stderr=escravo, preexec_fn=filho, close_fds=True)
        except BaseException:
            os.close(mestre)
            raise
        finally:
            os.close(escravo)
        return cls(proc, mestre)

    @staticmethod
    def _dimensionar(fd, linhas, colunas):
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", int(linhas), int(colunas), 0, 0))

    # Leitura bloqueante: devolve "" no fim (EOF ou EIO, que e como o Linux avisa que o
    # ultimo descritor do lado escravo fechou).
    def read(self, tamanho=65536):
        while True:
            try:
                dados = os.read(self._mestre, tamanho)
            except OSError as exc:
                if exc.errno == errno.EINTR:
                    continue
                return ""
            if not dados:
                return ""
            texto = self._decoder.decode(dados)
            if texto:
                return texto

    def write(self, texto):
        dados = texto.encode("utf-8") if isinstance(texto, str) else bytes(texto)
        while dados:
            n = os.write(self._mestre, dados)
            dados = dados[n:]

    def setwinsize(self, linhas, colunas):
        self._dimensionar(self._mestre, linhas, colunas)

    def isalive(self):
        return self._proc.poll() is None

    @property
    def exitstatus(self):
        """Codigo de saida; negativo = morto por sinal (convencao do subprocess); None = vivo."""
        return self._proc.poll()

    def terminate(self):
        try:
            os.killpg(self.pid, signal.SIGHUP)
        except (ProcessLookupError, PermissionError):
            pass
        try:
            self._proc.wait(timeout=1)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(self.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            self._proc.wait()

    def close(self):
        if self._fechado:
            return
        self._fechado = True
        try:
            os.close(self._mestre)
        except OSError:
            pass
