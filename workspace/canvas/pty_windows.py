"""pty_windows.py — PTY de verdade no Windows (ConPTY via ctypes), mesma superficie do pty_unix.

`spawn`, `read`, `write`, `setwinsize`, `isalive`, `exitstatus`, `terminate`, `close` e `pid`.
O ConPTY nao fecha o pipe de saida quando o filho sai: uma thread espera o processo e fecha o
pseudoconsole, e so entao o `read` recebe EOF.
"""

import codecs
import ctypes
import os
import subprocess
import threading
from ctypes import wintypes

_k32 = ctypes.WinDLL("kernel32", use_last_error=True)

HPCON = wintypes.HANDLE
PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE = 0x00020016
EXTENDED_STARTUPINFO_PRESENT = 0x00080000
CREATE_UNICODE_ENVIRONMENT = 0x00000400
STARTF_USESTDHANDLES = 0x00000100
INFINITE = 0xFFFFFFFF
STILL_ACTIVE = 259


class COORD(ctypes.Structure):
    _fields_ = [("X", wintypes.SHORT), ("Y", wintypes.SHORT)]


class STARTUPINFOW(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR), ("lpDesktop", wintypes.LPWSTR),
                ("lpTitle", wintypes.LPWSTR), ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
                ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD), ("dwXCountChars", wintypes.DWORD),
                ("dwYCountChars", wintypes.DWORD), ("dwFillAttribute", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD),
                ("lpReserved2", ctypes.c_void_p), ("hStdInput", wintypes.HANDLE),
                ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE)]


class STARTUPINFOEXW(ctypes.Structure):
    _fields_ = [("StartupInfo", STARTUPINFOW), ("lpAttributeList", ctypes.c_void_p)]


class PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
                ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD)]


# ConPTY novo (conpty.dll + OpenConsole.exe do Windows Terminal 1.24, copiados do pywinpty) quando existe:
# o do Windows 10 redesenha a tela no lugar e o que sai por cima nao entra no scrollback do xterm
# (roda do mouse "nao funciona" no Claude Code). Sem a pasta, cai no kernel32.
_DLL_NOVA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor", "conpty", "conpty.dll")
try:
    _cpty = ctypes.WinDLL(_DLL_NOVA, use_last_error=True) if os.path.isfile(_DLL_NOVA) else _k32
except OSError:
    _cpty = _k32


def _assinar(nome, res, *args, dll=None):
    f = getattr(dll or _k32, nome)
    f.restype, f.argtypes = res, list(args)
    return f


_CreatePipe = _assinar("CreatePipe", wintypes.BOOL, ctypes.POINTER(wintypes.HANDLE),
                       ctypes.POINTER(wintypes.HANDLE), ctypes.c_void_p, wintypes.DWORD)
_CreatePseudoConsole = _assinar("CreatePseudoConsole", ctypes.c_long, COORD, wintypes.HANDLE,
                                wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(HPCON), dll=_cpty)
_ResizePseudoConsole = _assinar("ResizePseudoConsole", ctypes.c_long, HPCON, COORD, dll=_cpty)
_ClosePseudoConsole = _assinar("ClosePseudoConsole", None, HPCON, dll=_cpty)
_InitAttr = _assinar("InitializeProcThreadAttributeList", wintypes.BOOL, ctypes.c_void_p,
                     wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(ctypes.c_size_t))
_UpdateAttr = _assinar("UpdateProcThreadAttribute", wintypes.BOOL, ctypes.c_void_p, wintypes.DWORD,
                       ctypes.c_size_t, ctypes.c_void_p, ctypes.c_size_t, ctypes.c_void_p, ctypes.c_void_p)
_DeleteAttr = _assinar("DeleteProcThreadAttributeList", None, ctypes.c_void_p)
_CreateProcessW = _assinar("CreateProcessW", wintypes.BOOL, wintypes.LPCWSTR, wintypes.LPWSTR,
                           ctypes.c_void_p, ctypes.c_void_p, wintypes.BOOL, wintypes.DWORD,
                           ctypes.c_void_p, wintypes.LPCWSTR, ctypes.POINTER(STARTUPINFOEXW),
                           ctypes.POINTER(PROCESS_INFORMATION))
_ReadFile = _assinar("ReadFile", wintypes.BOOL, wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                     ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p)
_WriteFile = _assinar("WriteFile", wintypes.BOOL, wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                      ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p)
_CloseHandle = _assinar("CloseHandle", wintypes.BOOL, wintypes.HANDLE)
_WaitForSingleObject = _assinar("WaitForSingleObject", wintypes.DWORD, wintypes.HANDLE, wintypes.DWORD)
_GetExitCodeProcess = _assinar("GetExitCodeProcess", wintypes.BOOL, wintypes.HANDLE,
                               ctypes.POINTER(wintypes.DWORD))


def _erro(nome):
    return OSError(ctypes.get_last_error(), "%s falhou" % nome)


def _bloco_env(env):
    if env is None:
        return None
    texto = "".join("%s=%s\0" % (k, v) for k, v in sorted(env.items(), key=lambda kv: kv[0].upper())) + "\0"
    return ctypes.create_unicode_buffer(texto, len(texto))


class PtyProcess:
    def __init__(self, hpc, h_proc, pid, entrada, saida):
        self._hpc = hpc
        self._h_proc = h_proc
        self.pid = pid
        self._entrada = entrada      # nosso lado de escrita (stdin do console)
        self._saida = saida          # nosso lado de leitura (stdout do console)
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._trava = threading.Lock()
        self._pc_fechado = False
        self._fechado = False
        threading.Thread(target=self._vigiar, daemon=True).start()

    @classmethod
    def spawn(cls, argv, cwd=None, env=None, dimensions=(30, 100)):
        linhas, colunas = dimensions
        in_r, in_w, out_r, out_w = (wintypes.HANDLE() for _ in range(4))
        if not _CreatePipe(ctypes.byref(in_r), ctypes.byref(in_w), None, 0):
            raise _erro("CreatePipe")
        if not _CreatePipe(ctypes.byref(out_r), ctypes.byref(out_w), None, 0):
            _CloseHandle(in_r), _CloseHandle(in_w)
            raise _erro("CreatePipe")
        hpc = HPCON()
        hr = _CreatePseudoConsole(COORD(int(colunas), int(linhas)), in_r, out_w, 0, ctypes.byref(hpc))
        _CloseHandle(in_r), _CloseHandle(out_w)     # agora sao do pseudoconsole
        if hr != 0:
            _CloseHandle(in_w), _CloseHandle(out_r)
            raise OSError(hr, "CreatePseudoConsole falhou")

        tam = ctypes.c_size_t()
        _InitAttr(None, 1, 0, ctypes.byref(tam))
        lista = ctypes.create_string_buffer(tam.value)
        si = STARTUPINFOEXW()
        si.StartupInfo.cb = ctypes.sizeof(STARTUPINFOEXW)
        # Sem isto o filho herda o stdio redirecionado do pai e escreve fora do pseudoconsole.
        si.StartupInfo.dwFlags = STARTF_USESTDHANDLES
        si.lpAttributeList = ctypes.cast(lista, ctypes.c_void_p)
        pi = PROCESS_INFORMATION()
        try:
            if not _InitAttr(si.lpAttributeList, 1, 0, ctypes.byref(tam)):
                raise _erro("InitializeProcThreadAttributeList")
            try:
                if not _UpdateAttr(si.lpAttributeList, 0, PROC_THREAD_ATTRIBUTE_PSEUDOCONSOLE,
                                   hpc, ctypes.sizeof(HPCON), None, None):
                    raise _erro("UpdateProcThreadAttribute")
                linha = ctypes.create_unicode_buffer(subprocess.list2cmdline(list(argv)))
                if not _CreateProcessW(None, linha, None, None, False,
                                       EXTENDED_STARTUPINFO_PRESENT | CREATE_UNICODE_ENVIRONMENT,
                                       _bloco_env(env), cwd or None, ctypes.byref(si), ctypes.byref(pi)):
                    raise _erro("CreateProcessW")
            finally:
                _DeleteAttr(si.lpAttributeList)
        except BaseException:
            _ClosePseudoConsole(hpc)
            _CloseHandle(in_w), _CloseHandle(out_r)
            raise
        _CloseHandle(pi.hThread)
        return cls(hpc, pi.hProcess, pi.dwProcessId, in_w, out_r)

    def _vigiar(self):
        _WaitForSingleObject(self._h_proc, INFINITE)
        self._fechar_pc()

    def _fechar_pc(self):
        with self._trava:
            if self._pc_fechado:
                return
            self._pc_fechado = True
        _ClosePseudoConsole(self._hpc)   # quebra o pipe de saida: o read ve EOF

    # Leitura bloqueante: devolve "" no fim.
    def read(self, tamanho=65536):
        buf = ctypes.create_string_buffer(tamanho)
        lidos = wintypes.DWORD()
        while True:
            if not _ReadFile(self._saida, buf, tamanho, ctypes.byref(lidos), None) or not lidos.value:
                return ""
            texto = self._decoder.decode(buf.raw[:lidos.value])
            if texto:
                return texto

    def write(self, texto):
        dados = texto.encode("utf-8") if isinstance(texto, str) else bytes(texto)
        escritos = wintypes.DWORD()
        while dados:
            if not _WriteFile(self._entrada, dados, len(dados), ctypes.byref(escritos), None):
                raise _erro("WriteFile")
            dados = dados[escritos.value:]

    def setwinsize(self, linhas, colunas):
        if not self._pc_fechado:
            _ResizePseudoConsole(self._hpc, COORD(int(colunas), int(linhas)))

    def isalive(self):
        return _WaitForSingleObject(self._h_proc, 0) != 0

    @property
    def exitstatus(self):
        """Codigo de saida; None = vivo."""
        codigo = wintypes.DWORD()
        if not _GetExitCodeProcess(self._h_proc, ctypes.byref(codigo)) or codigo.value == STILL_ACTIVE:
            return None if self.isalive() else codigo.value
        return codigo.value

    def terminate(self):
        # /T leva junto os filhos (claude, node...): o equivalente do killpg.
        subprocess.run(["taskkill", "/T", "/F", "/PID", str(self.pid)], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, creationflags=subprocess.CREATE_NO_WINDOW)
        _WaitForSingleObject(self._h_proc, 2000)

    def close(self):
        if self._fechado:
            return
        self._fechado = True
        # ClosePseudoConsole pode esperar o pipe de saida esvaziar: fora da thread de quem fecha.
        threading.Thread(target=self._fechar_pc, daemon=True).start()
        _CloseHandle(self._entrada)
