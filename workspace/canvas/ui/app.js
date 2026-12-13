/* app.js — liga um card do canvas a um PTY de verdade.
 *
 * O que este arquivo tem de provar (Fase 1):
 *   1. a TUI do `claude` renderiza igual ao Windows Terminal;
 *   2. o nome do projeto no cabecalho NAO depende do shell — e nosso, e fica.
 */

const q = new URLSearchParams(location.search);
const TOKEN = q.get("t") || "";
const CWD   = q.get("cwd") || "";
const NOME  = q.get("nome") || "PROJETO";
const SHELL = q.get("shell") || "powershell";
const CMD   = q.get("cmd") || "";

const $ = (id) => document.getElementById(id);

// O cabecalho e desenhado a partir da identidade da sessao (nome/caminho que o
// app conhece), nunca do titulo que o programa de dentro emite. Por isso ele
// sobrevive a comando rodando, a resize e a reabrir o app.
$("nome").textContent = NOME;
$("caminho").textContent = CWD;

/* ------------------------------------------------------------------ terminal */

// Tema e fonte do design system (ui/ds/design-terminal.js).
const term = new Terminal({
  ...window.ORCHESTRA_TERMINAL.options,
  cursorBlink: true,
  allowProposedApi: true,
  scrollback: 10000,
  theme: window.ORCHESTRA_TERMINAL.dark,
});;

const fit = new FitAddon.FitAddon();
term.loadAddon(fit);
term.open($("term"));

// WebGL e o renderer rapido (o mesmo caminho que o Orca usa). Se a GPU recusar,
// o xterm cai sozinho no renderer DOM — mais lento, mas nada quebra.
let motor = "DOM";
try {
  const webgl = new WebglAddon.WebglAddon();
  webgl.onContextLoss(() => webgl.dispose());
  term.loadAddon(webgl);
  motor = "WEBGL";
} catch (e) {
  motor = "DOM";
}
$("motor").textContent = motor;

fit.fit();

/* ----------------------------------------------------------------- conexao */

const url = `ws://${location.host}/ws/pty?t=${encodeURIComponent(TOKEN)}`
          + `&cwd=${encodeURIComponent(CWD)}&shell=${encodeURIComponent(SHELL)}`
          + `&cmd=${encodeURIComponent(CMD)}`
          + `&cols=${term.cols}&rows=${term.rows}`;
const ws = new WebSocket(url);

function estado(txt, classe) {
  $("estado").textContent = txt;
  $("pt").className = "pt " + (classe || "rodando");
}

ws.onopen = () => {
  estado("conectado", "rodando");
  term.focus();
};

ws.onmessage = (ev) => {
  const m = JSON.parse(ev.data);
  if (m.t === "out") term.write(m.d);
  else if (m.t === "fim") estado("processo encerrado", "parado");
  else if (m.t === "erro") { estado(m.d, "erro"); term.write("\r\n\x1b[31m" + m.d + "\x1b[0m\r\n"); }
};

ws.onclose = () => estado("desconectado", "parado");
ws.onerror = () => estado("erro de conexao", "erro");

// Teclado -> PTY. `onData` ja entrega a sequencia pronta (inclui Ctrl+C).
term.onData((d) => {
  if (ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify({ t: "in", d }));
});

// O resize precisa chegar no ConPTY, senao a TUI desenha na largura errada.
term.onResize(({ cols, rows }) => {
  $("dim").textContent = `${cols}x${rows} · ${motor}`;
  if (ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify({ t: "resize", cols, rows }));
  }
});

// Redimensionar a janela reflui o card; o ResizeObserver e mais confiavel que
// o evento `resize` do window quando o painel muda de tamanho sozinho.
let pendente = null;
new ResizeObserver(() => {
  clearTimeout(pendente);
  pendente = setTimeout(() => { try { fit.fit(); } catch (e) {} }, 60);
}).observe($("term"));

$("dim").textContent = `${term.cols}x${term.rows} · ${motor}`;
