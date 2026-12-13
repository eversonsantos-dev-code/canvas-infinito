"""Gera dist/CanvasInfinito-Setup.exe (Inno Setup): Python embutido + deps + app + Git (so instala se faltar).
Uso: python scripts/instalador/construir.py   (precisa de uv e Inno Setup 6; baixa Python/Git uma vez em build/cache)"""
import datetime, os, shutil, subprocess, sys, urllib.request, zipfile
AQUI = os.path.dirname(os.path.abspath(__file__)); R = os.path.dirname(os.path.dirname(AQUI))
B = os.path.join(R, "build"); CACHE = os.path.join(B, "cache"); STAGE = os.path.join(B, "stage"); OUT = os.path.join(R, "dist")
PY = "https://www.python.org/ftp/python/3.12.8/python-3.12.8-embed-amd64.zip"
GIT = "https://github.com/git-for-windows/git/releases/download/v2.47.1.windows.1/Git-2.47.1-64-bit.exe"
ISCC = os.path.expandvars(r"%LOCALAPPDATA%\Programs\Inno Setup 6\ISCC.exe")
SKIP_DIR = {"__pycache__", "evidencia", "fixtures"}
SKIP_FILE = {"hosts_cli.py", "hosts_web.py", "hosts_web.html", "hosts_acesso.py", "lancador.py", "pty_unix.py", "testar.py"}

def baixa(url):
    os.makedirs(CACHE, exist_ok=True); f = os.path.join(CACHE, url.rsplit("/", 1)[1])
    if not os.path.exists(f):
        print("baixando", url); urllib.request.urlretrieve(url, f + ".part"); os.replace(f + ".part", f)
    return f

shutil.rmtree(STAGE, ignore_errors=True); os.makedirs(STAGE)
py = os.path.join(STAGE, "python")
zipfile.ZipFile(baixa(PY)).extractall(py)
pth = os.path.join(py, "python312._pth")
open(pth, "w").write("python312.zip\n.\n%s\nimport site\n" % os.path.join("Lib", "site-packages"))  # site liga o site-packages
subprocess.check_call(["uv", "pip", "install", "--quiet", "--target", os.path.join(py, "Lib", "site-packages"),
                       "--python-version", "3.12", "--python-platform", "windows", "-r", os.path.join(AQUI, "requirements-app.txt")])
for d, ds, fs in os.walk(os.path.join(R, "workspace")):
    ds[:] = [x for x in ds if x not in SKIP_DIR]
    for f in fs:
        if f in SKIP_FILE or f.startswith("teste_") or f.endswith(".pyc"):
            continue
        dst = os.path.join(STAGE, "app", os.path.relpath(os.path.join(d, f), R))
        os.makedirs(os.path.dirname(dst), exist_ok=True); shutil.copy2(os.path.join(d, f), dst)
subprocess.check_call([ISCC, "/Q", "/DStage=" + STAGE, "/DGit=" + baixa(GIT), "/DOut=" + OUT,
                       "/DVersao=" + datetime.date.today().strftime("%Y.%m.%d"), os.path.join(AQUI, "canvas.iss")])
print(os.path.join(OUT, "CanvasInfinito-Setup.exe"), os.path.getsize(os.path.join(OUT, "CanvasInfinito-Setup.exe")) // 2**20, "MB")
