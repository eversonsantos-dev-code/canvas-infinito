"""segredos.py — o que o canvas nao mostra: arquivo de segredo, binario, pastas ignoradas.

Extraido do antigo `code_view.py` (Tkinter). `fs.py` e `git_core.py` usam estas regras.
"""

import hashlib
import os

IGNORAR = {
    "node_modules", ".git", ".venv", "venv", "env", "__pycache__", "dist",
    "build", ".next", ".nuxt", "target", "vendor", ".idea", ".vscode",
    "coverage", ".pytest_cache", ".mypy_cache", ".ruff_cache", "graphify-out",
    ".gradle", ".dart_tool", "Pods", "DerivedData",
}

BINARIO = {
    ".png", ".jpg", ".jpeg", ".gif", ".bmp", ".ico", ".webp", ".pdf", ".zip",
    ".gz", ".tar", ".7z", ".rar", ".exe", ".dll", ".so", ".dylib", ".pyc",
    ".class", ".jar", ".apk", ".aab", ".mp3", ".mp4", ".mov", ".avi", ".mkv",
    ".ttf", ".otf", ".woff", ".woff2", ".eot", ".db", ".sqlite", ".sqlite3",
    ".pkl", ".npy", ".bin", ".dat", ".keystore", ".jks",
}

# Nao abre sozinho. A regra do usuario e clara: segredo nao se mostra nem
# "so pra conferir" — a conferencia se faz por hash.
SEGREDO_NOMES = {"credentials", "credential", "secrets", "secret",
                 "id_rsa", "id_ed25519", "id_ecdsa", "hosts.env", ".npmrc",
                 ".pypirc", ".netrc", "service-account.json"}
SEGREDO_EXT = {".key", ".pem", ".p12", ".pfx", ".keystore", ".jks", ".ppk"}


def eh_segredo(nome):
    """.env sim; .env.example nao — o exemplo existe justamente para ser lido."""
    baixo = nome.lower()
    if baixo in ("env.example", ".env.example", ".env.sample",
                 ".env.template"):
        return False
    if baixo == ".env" or baixo.startswith(".env."):
        return True
    if baixo in SEGREDO_NOMES:
        return True
    return os.path.splitext(baixo)[1] in SEGREDO_EXT


def impressao(dados):
    """SHA-256 truncado — responde 'esta preenchido?' e 'mudou?' sem vazar."""
    if not dados:
        return "VAZIO"
    return hashlib.sha256(dados).hexdigest()[:12]


def eh_binario(caminho, cabeca=b""):
    if os.path.splitext(caminho)[1].lower() in BINARIO:
        return True
    return b"\x00" in cabeca
