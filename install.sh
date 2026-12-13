#!/bin/sh
# Instala (ou atualiza) o Canvas Infinito no Linux e no macOS. Uso:
#   curl -fsSL https://github.com/eversonsantos-dev-code/canvas-infinito/releases/latest/download/install.sh | sh
set -eu
REPO=eversonsantos-dev-code/canvas-infinito
DEST="${CANVAS_DIR:-$HOME/.local/share/canvas-infinito}"
BIN="$HOME/.local/bin"

for c in python3 curl tar bash; do
  command -v "$c" >/dev/null 2>&1 || { echo "Falta o comando '$c'. Instale e rode de novo."; exit 1; }
done
python3 -c 'import sys; sys.exit(sys.version_info < (3, 10))' || { echo "Precisa do Python 3.10 ou mais novo."; exit 1; }

TAG=$(curl -fsSLI -o /dev/null -w '%{url_effective}' "https://github.com/$REPO/releases/latest")
TAG=${TAG##*/}
echo "Baixando o Canvas Infinito $TAG..."
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
curl -fsSL "https://github.com/$REPO/archive/refs/tags/$TAG.tar.gz" | tar xz -C "$TMP" --strip-components=1

# daemon vivo da versao anterior segura os arquivos: para antes de trocar
[ -x "$DEST/venv/bin/python" ] && "$DEST/venv/bin/python" "$DEST/app/workspace/canvas/app_canvas.py" --parar >/dev/null 2>&1 || true
mkdir -p "$DEST" "$BIN"
rm -rf "$DEST/app"
mv "$TMP" "$DEST/app"
trap - EXIT

echo "Instalando dependencias..."
[ -x "$DEST/venv/bin/python" ] || python3 -m venv "$DEST/venv" || { echo "Falhou criar o venv (no Debian/Ubuntu: sudo apt install python3-venv)."; exit 1; }
"$DEST/venv/bin/python" -m pip install -q --upgrade pip
"$DEST/venv/bin/python" -m pip install -q -r "$DEST/app/scripts/instalador/requirements-app.txt"

cat > "$BIN/canvas-infinito" <<EOF
#!/bin/sh
exec "$DEST/venv/bin/python" "$DEST/app/workspace/canvas/app_canvas.py" "\$@"
EOF
chmod +x "$BIN/canvas-infinito"

if [ "$(uname)" = Linux ]; then
  mkdir -p "$HOME/.local/share/applications"
  cat > "$HOME/.local/share/applications/canvas-infinito.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Canvas Infinito
Exec=$BIN/canvas-infinito
Icon=$DEST/app/workspace/canvas/ui/ds/icone/icon.svg
Terminal=false
Categories=Development;
EOF
fi

echo "Pronto. Para abrir: canvas-infinito"
case ":$PATH:" in *":$BIN:"*) ;; *) echo "(adicione $BIN ao PATH, ou rode $BIN/canvas-infinito)";; esac
