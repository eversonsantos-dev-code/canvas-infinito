/* canvas.js — o espaco de trabalho: viewport, cards e persistencia.
 *
 * Todo card e um TERMINAL (local ou SSH), com identidade propria
 * (terminal_id — o id do card —, project_id, project_name, project_path,
 * server_id) gravada em disco. O nome no cabecalho vem SEMPRE dessa
 * identidade, nunca do titulo que o programa de dentro emite — e por isso ele
 * nao some quando o `claude` reescreve o titulo do terminal.
 *
 * Os cards vivem em #mundoEd, SEM transform, em pixels de TELA inteiros:
 * posicao = vista + (x,y)*zoom, tamanho = (w,h)*zoom. O zoom entra como
 * tamanho de fonte — e a fonte na tela NUNCA fica menor que a configurada:
 * afastar o zoom da menos colunas/linhas, nao letra menor. (#mundo continua
 * existindo, com o transform, para o fundo — nenhum card mora la.)
 */

import { Painel } from "/term.js";

const TOKEN = new URLSearchParams(location.search).get("t") || "";
const $ = (s) => document.querySelector(s);
const $$ = (s) => [...document.querySelectorAll(s)];
// Icone Lucide do sprite do design system (ui/ds/icons). Servido por http: o <use> externo funciona.
const ic = (nome, tam = 14) => `<svg class="i i-${tam}" aria-hidden="true"><use href="/ds/icons/lucide-sprite.svg#i-${nome}"/></svg>`;
// AREA de trabalho desta janela (areas.py): uma por projeto, isolada. Vai em toda
// chamada; a barra de abas troca de area recarregando a pagina com outro `area=`.
const AREA = new URLSearchParams(location.search).get("area") || "principal";
const api = (r) => `${r}${r.includes("?") ? "&" : "?"}t=${encodeURIComponent(TOKEN)}&area=${encodeURIComponent(AREA)}`;
const urlDaArea = (id) => `/?t=${encodeURIComponent(TOKEN)}&area=${encodeURIComponent(id)}`;

// Zoom minimo 5%: com dezenas de agentes o canvas precisa virar MAPA. Abaixo de
// LIMIAR_AZULEJO o card deixa de renderizar o terminal e vira um azulejo
// (nome, estado, ultima linha) — legivel de longe e barato de desenhar.
const ZOOM_MIN = 0.05, ZOOM_MAX = 2, LARG = 620, ALT = 380, CAB = 36;
const AZULEJO_LARG = 200, AZULEJO_ALT = 100;     // px de TELA abaixo dos quais o card vira azulejo
const LIMIAR_AZULEJO = 0.45;                     // so para "estou afastado?" na paleta (foco)
// Navegacao no modelo do n8n (03-09-2026, pedido dele: "veja como e no n8n"):
// roda = MOVER o canvas (Shift+roda = horizontal); Ctrl+roda e o pinch do
// trackpad = zoom no cursor; + / - zoom; 0 = 100%; 1 = enquadrar tudo; espaco
// ou botao do meio + arrastar = mover de qualquer lugar, ate por cima de um
// terminal. Passo dos botoes e do teclado = 1.2 (o do Vue Flow, que o n8n usa);
// notch do mouse com Ctrl = 1.1 (o n8n usa o do d3 e a comunidade reclama do salto).
const PASSO_RODA = 1.10, PASSO_BOTAO = 1.2;

let dados = { projetos: [], hosts: [], clis: [] };
let vista = { x: 40, y: 30, zoom: 1 };
const cards = new Map();          // terminal_id -> {def, el, painel}
let zTopo = 10;

// Tamanho e fonte que os PROXIMOS paineis herdam: o ultimo que o usuario
// ajustou (por alca, preset ou Ctrl+Alt+seta). Persistido em canvas.json.
let padrao = {
  terminal: { w: LARG, h: ALT }, fonteTerminal: 14,
  cliPorProjeto: {},               // ultima CLI escolhida (Tab na paleta) por projeto
};
let recentes = [];                 // ids abertos por ultimo, mais recente primeiro
const MIN_W = 280, MIN_H = 120;
// TETO de tamanho de mundo: um card nunca passa de uma tela QHD a 100%. Sem
// isto, redimensionar ou maximizar a 5% de zoom multiplicava por 20 (03-09-2026:
// 4 paineis dele com 14488x8290 e o padrao passando isso aos paineis novos —
// "mesmo a 5% os cards ficam grandes").
const MAX_W = 2600, MAX_H = 1600;
const TAM_PADRAO = { terminal: { w: LARG, h: ALT } };
const TAMANHO_ARRUMAR = { w: 640, h: 540 };   // alto o bastante para a TUI do Claude (status e prompt)
let INFLADOS = 0;                         // paineis normalizados na carga (ver iniciar)
const PRESETS = [
  ["Compacto", 520, 320], ["Padrão", 620, 380], ["Largo", 920, 420],
  ["Alto", 620, 660], ["Grande", 1020, 660],
];

/* --------------------------------------------------------------- persistir */

let pendente = null;
let semSalvar = false;   // recebendo workspaces de outro PC: gravar agora poria o estado velho por cima
function salvar() {
  if (semSalvar) return;
  clearTimeout(pendente);
  pendente = setTimeout(async () => {
    const paineis = [...cards.values()].map((c) => c.def);
    await fetch(api("/api/estado"), {
      method: "PUT", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ versao: 2, vista, paineis, padrao, recentes }),
    }).catch(() => {});
  }, 500);
}

function toast(msg, erro = false, ms = 4000) {
  const t = $("#toast");
  t.textContent = msg; t.style.display = "block";
  t.classList.toggle("erro", erro);
  clearTimeout(t._h);
  t._h = setTimeout(() => { t.style.display = "none"; }, ms);
}

/* ------------------------------------------------------------------ vista */

let tZoomFinal = null;
function aplicarVista() {
  $("#mundo").style.transform =
    `translate(${vista.x}px, ${vista.y}px) scale(${vista.zoom})`;
  $("#zoomLbl").textContent = Math.round(vista.zoom * 100) + "%";
  agendarMini();
  // A grade do fundo acompanha o pan e o zoom (dobrando o passo quando ficaria densa demais).
  let passo = 28 * vista.zoom;
  while (passo < 16) passo *= 2;
  Object.assign($("#tela").style, { backgroundPosition: `${vista.x}px ${vista.y}px`, backgroundSize: `${passo}px ${passo}px` });
  // Todo card e reposicionado em pixels de tela a cada pan/zoom. O TERMINAL so
  // re-rasteriza (fonte, grade, resize do PTY) 150ms depois do ultimo passo da
  // roda: fazer isso a cada notch custaria um re-render do WebGL por painel por
  // notch, e a TUI redesenharia a cada passo.
  for (const c of cards.values()) aplicarGeometria(c, { adiar: true });
  clearTimeout(tZoomFinal);
  tZoomFinal = setTimeout(() => {
    for (const c of cards.values()) if (c.painel && c._z !== vista.zoom) aplicarGeometria(c);
  }, 150);
  salvar();
}

function zoomPara(z, cx, cy) {
  const novo = Math.min(ZOOM_MAX, Math.max(ZOOM_MIN, z));
  const tela = $("#tela").getBoundingClientRect();
  const px = cx === undefined ? tela.width / 2 : cx - tela.left;
  const py = cy === undefined ? tela.height / 2 : cy - tela.top;
  vista.x = px - (px - vista.x) * (novo / vista.zoom);
  vista.y = py - (py - vista.y) * (novo / vista.zoom);
  vista.zoom = novo;
  aplicarVista();
}

/* Tecla 0 (n8n): volta a 100% mantendo o centro da tela no lugar. */
function zoomReset() { zoomPara(1); }

/* Minimapa (canto inferior esquerdo, como no n8n): um
   retangulo por card na cor dele e o retangulo da vista. Barato: e SVG
   com dezenas de rects, redesenhado a cada pan/zoom/arrasto. */
let MINI = null, miniAgendado = false;
function pintarMini() {
  const svg = $("#miniSvg");
  if (!svg) return;
  const cs = [...cards.values()];
  const tela = $("#tela").getBoundingClientRect();
  const vx0 = -vista.x / vista.zoom, vy0 = -vista.y / vista.zoom;
  const vw = tela.width / vista.zoom, vh = tela.height / vista.zoom;
  let x0 = vx0, y0 = vy0, x1 = vx0 + vw, y1 = vy0 + vh;
  for (const c of cs) {
    const d = c.def;
    x0 = Math.min(x0, d.x); y0 = Math.min(y0, d.y);
    x1 = Math.max(x1, d.x + d.w); y1 = Math.max(y1, d.y + (d.min ? CAB : d.h));
  }
  const W = 200, H = 128, m = 6;
  const s = Math.min((W - 2 * m) / Math.max(1, x1 - x0), (H - 2 * m) / Math.max(1, y1 - y0));
  const ox = m + ((W - 2 * m) - (x1 - x0) * s) / 2, oy = m + ((H - 2 * m) - (y1 - y0) * s) / 2;
  MINI = { x0, y0, s, ox, oy };
  let h = "";
  for (const c of cs) {
    // Cor de identificacao a 55%; quem espera voce em ambar solido.
    const d = c.def, espera = c.painel && c.painel.status === "aguardando";
    const cor = espera ? "var(--state-waiting-solid)" : `var(--id-${d.cor || 1})`;
    h += `<rect x="${(ox + (d.x - x0) * s).toFixed(1)}" y="${(oy + (d.y - y0) * s).toFixed(1)}" width="${Math.max(2, d.w * s).toFixed(1)}" height="${Math.max(2, (d.min ? CAB : d.h) * s).toFixed(1)}" rx="1.5" style="fill:${cor}" opacity="${espera ? 1 : .55}"/>`;
  }
  h += `<rect class="vista" x="${(ox + (vx0 - x0) * s).toFixed(1)}" y="${(oy + (vy0 - y0) * s).toFixed(1)}" width="${(vw * s).toFixed(1)}" height="${(vh * s).toFixed(1)}"/>`;
  svg.innerHTML = h;
}
function agendarMini() {
  if (miniAgendado) return;
  miniAgendado = true;
  requestAnimationFrame(() => { miniAgendado = false; pintarMini(); });
}
function irNoMini(e) {
  if (!MINI) return;
  const r = $("#miniSvg").getBoundingClientRect();
  const wx = MINI.x0 + (e.clientX - r.left - MINI.ox) / MINI.s;
  const wy = MINI.y0 + (e.clientY - r.top - MINI.oy) / MINI.s;
  const tela = $("#tela").getBoundingClientRect();
  vista.x = tela.width / 2 - wx * vista.zoom;
  vista.y = tela.height / 2 - wy * vista.zoom;
  aplicarVista();
}

/* Roda sem modificador, botao do meio, espaco+arrastar: mover a vista. */
function deslocar(dx, dy) {
  vista.x += dx; vista.y += dy;
  aplicarVista();
}

function visaoGeral() {
  const cs = [...cards.values()].map((c) => c.def);
  if (!cs.length) { vista = { x: 40, y: 30, zoom: 1 }; return aplicarVista(); }
  const x0 = Math.min(...cs.map((d) => d.x)), y0 = Math.min(...cs.map((d) => d.y));
  const x1 = Math.max(...cs.map((d) => d.x + d.w));
  const y1 = Math.max(...cs.map((d) => d.y + (d.min ? CAB : d.h)));
  const tela = $("#tela").getBoundingClientRect();
  // Enquadrar nunca passa de 100% (fitView do n8n: maxZoom = 1): um painel
  // sozinho nao vira um terminal gigante e borrado.
  const z = Math.min(1, Math.max(ZOOM_MIN,
    Math.min((tela.width - 80) / (x1 - x0), (tela.height - 80) / (y1 - y0))));
  vista.zoom = z;
  vista.x = (tela.width - (x1 - x0) * z) / 2 - x0 * z;
  vista.y = (tela.height - (y1 - y0) * z) / 2 - y0 * z;
  aplicarVista();
}

function centralizar(id) {
  const c = cards.get(id);
  if (!c) return;
  const tela = $("#tela").getBoundingClientRect();
  vista.x = tela.width / 2 - (c.def.x + c.def.w / 2) * vista.zoom;
  vista.y = tela.height / 2 - (c.def.y + c.def.h / 2) * vista.zoom;
  aplicarVista();
  focar(id);
}

/* Do mapa para o trabalho: o card ENQUADRADO na tela (ate 100%) e no centro —
   duplo clique no azulejo, ou escolher na paleta um painel ja aberto estando
   afastado. Enquadrar, nao "100%": um card de 1683px de altura a 100% estoura a
   tela (foi assim que ele ficou sem conseguir trabalhar em 02-09-2026). */
function focarZoom(id) {
  const c = cards.get(id);
  if (!c) return;
  const tela = $("#tela").getBoundingClientRect();
  const d = c.def;
  vista.zoom = Math.min(ZOOM_MAX, Math.max(ZOOM_MIN,
    Math.min(1, (tela.width - 80) / d.w, (tela.height - 80) / (d.min ? CAB : d.h))));
  d.z = ++zTopo;
  centralizar(id);
}

/* ------------------------------------------------------------ posicionar */

function vagaLivre(w = LARG, h = ALT) {
  const usados = [...cards.values()].map((c) => c.def);
  const PX = w + 26, PY = h + 26;
  for (let linha = 0; linha < 40; linha++) {
    for (let col = 0; col < 40; col++) {
      const x = 40 + col * PX, y = 30 + linha * PY;
      const bate = usados.some((d) =>
        x < d.x + d.w + 12 && x + w + 12 > d.x && y < d.y + d.h + 12 && y + h + 12 > d.y);
      if (!bate) return { x, y };
    }
  }
  return { x: 40, y: 30 };
}

/* ------------------------------------------------------------------ card */

// Texto em MAIUSCULAS no DOM (os gates legados leem o textContent); a caixa de frase do DS vem do CSS (.cx).
const ROTULO = {
  conectando: "CONECTANDO", rodando: "RODANDO", processando: "PROCESSANDO",
  erro: "ERRO", offline: "OFFLINE",
  // Terminais NATIVOS: aqui dentro nao ha processo nenhum — o que se sabe e se a JANELA
  // do Windows Terminal existe e o que o TITULO dela diz (o claude/opencode escrevem nele).
  aberta: "ABERTA", fechada: "FECHADA",
  // Vindos dos hooks do Claude Code (term.js `receberAgente`):
  trabalhando: "TRABALHANDO", aguardando: "AGUARDANDO VOCÊ", pronto: "PRONTO",
};
// Estado do term.js -> data-state do design system (so estes 5 mudam o visual do card).
const ESTADO_DS = { trabalhando: "working", aguardando: "waiting", pronto: "ready", erro: "error", offline: "offline" };
const ICONE_ESTADO = { working: "loader-circle", waiting: "hand", ready: "circle-check", error: "circle-x", offline: "unplug" };
const icEstado = (ds, tam = 14) => ic(ICONE_ESTADO[ds] || "square-terminal", tam).replace('class="i ', ds === "working" ? 'class="i spin ' : 'class="i ');

const CAB_HTML = `
    <div class="cab">
      <span class="pt conectando"></span>
      <span class="ic">${ic("chevron-right")}</span>
      <span class="chip"></span>
      <span class="nome"></span>
      <span class="tag clitag"></span>
      <span class="sub"></span>
      <span class="tag est"></span>
      <span class="tag num"></span>
      <span class="acoes"><span class="grupo g1">
        <button data-a="novo"  aria-label="Outro terminal deste projeto" title="Outro terminal deste projeto">${ic("plus")}</button>
        <button data-a="iso"   aria-label="Nova frente isolada (git worktree)" title="Nova frente isolada: Claude numa cópia própria do repositório (git worktree), sem mexer nos arquivos das outras sessões">${ic("git-branch-plus")}</button>
        </span><span class="grupo g2">
        <button data-a="tam"   aria-label="Tamanho do painel" title="Tamanho do painel (presets, lembrar tamanho)">${ic("scaling")}</button>
        <button data-a="fix"   aria-label="Fixar no lugar" title="Fixar no lugar">${ic("pin")}</button>
        </span><span class="grupo g3">
        <button data-a="max"   aria-label="Maximizar" title="Maximizar (duplo clique no cabeçalho)">${ic("maximize-2")}</button>
        <button data-a="min"   aria-label="Minimizar" title="Minimizar">${ic("minus")}</button>
        <button data-a="fech"  aria-label="Fechar terminal" title="Fechar (encerra o processo)">${ic("x")}</button>
      </span></span>
    </div>`;

/* opts.cmd: comando EFETIVO desta abertura, sem mudar o `def.cmd` gravado —
   `opts.restaurar`: o painel veio do canvas.json sem processo vivo — o servidor
   decide com que flags o claude volta (`--resume <id>`/`--continue`) sem que
   o `def.cmd` gravado mude. */
function criarCard(def, opts = {}) {
  if (!def.tipo) def.tipo = "terminal";     // cards antigos do canvas.json nao traziam o tipo
  const el = document.createElement("div");
  el.className = "card " + def.tipo + (def.min ? " minimizado" : "") + (def.fix ? " fixado" : "");
  el.dataset.id = def.terminal_id;
  el.innerHTML = CAB_HTML +
    // Linha de progresso e barra "aguardando" ficam POR CIMA do terminal (nao mudam a grade do PTY).
    `<div class="corpo"><div class="progresso"></div><div class="espera">${ic("hand")}<span class="txt"></span>
      <button class="bt sec responder" title="Focar o terminal para responder">Responder <kbd>Enter</kbd></button></div></div>` +
    ["n", "s", "e", "w", "ne", "nw", "se", "sw"]
      .map((d) => `<div class="alca ${d}" data-d="${d}"></div>`).join("") +
    // Azulejo: o que o card vira abaixo de LIMIAR_AZULEJO (ver aplicarGeometria).
    `<div class="azulejo"><span class="az-pt pt"></span><div class="az-nome"><span class="chip"></span><span></span></div>
      <div class="az-est"></div><div class="az-linha"></div>
      <button class="az-fechar" data-a="fech" aria-label="Fechar terminal" title="Fechar (encerra o processo)">${ic("x", 14)}</button></div>`;
  // Cor de identificacao: em sequencia no workspace e gravada no card (nao muda ao recarregar).
  if (!(Number.isInteger(def.cor) && def.cor >= 1 && def.cor <= 8)) def.cor = (cards.size % 8) + 1;
  el.style.setProperty("--card-id", `var(--id-${def.cor})`);
  $("#mundoEd").appendChild(el);
  el.querySelector(".responder").addEventListener("click", (e) => {
    e.stopPropagation();
    const c = cards.get(def.terminal_id);
    if (c && c.painel) c.painel.xterm.focus();
  });
  el.querySelector(".azulejo").addEventListener("dblclick", (e) => { e.stopPropagation(); focarZoom(def.terminal_id); });
  el.querySelector(".az-fechar").addEventListener("click", (e) => { e.stopPropagation(); fechar(def.terminal_id); });
  el.querySelector(".az-fechar").addEventListener("dblclick", (e) => e.stopPropagation());

  const c = { def, el };
  if (def.tipo === "web") {
    // Card WEB: uma pagina qualquer (o sistema de quem usa o canvas) num iframe.
    // no-referrer: a URL do canvas leva o token; sandbox sem allow-top-navigation.
    const f = document.createElement("iframe");
    f.src = def.url;
    f.referrerPolicy = "no-referrer";
    f.setAttribute("sandbox", "allow-scripts allow-same-origin allow-forms allow-popups allow-modals allow-downloads");
    f.setAttribute("allow", "clipboard-write");
    el.querySelector(".corpo").appendChild(f);
  }
  c.painel = def.tipo === "web" ? null : new Painel(el.querySelector(".corpo"), {
    id: def.terminal_id, token: TOKEN, fonte: def.fonte,
    caminho: def.server_id ? "" : (def.cwd || def.project_path),
    shell: def.shell, cli: def.cli || "", cmd: opts.cmd !== undefined ? opts.cmd : def.cmd,
    restaurar: !!opts.restaurar, harness: def.harness || "",
    host: def.server_id || "", cd: def.cd || "", tmux: def.tmux || "",
    aoStatus: (s, p) => pintarStatus(el, s, p), aoAviso: (m) => toast(m),
    aoCli: (cli) => trocarCliDoDef(c, cli),
  });
  el.querySelector(".num").textContent = `TERMINAL ${String(def.n || 1).padStart(2, "0")}`;
  // Qual CLI roda aqui — para nao confundir "claude" com "terminal puro" no
  // meio de seis paineis do mesmo projeto. Com harness/modelo: "opencode · deepseek-v3".
  if (def.tipo === "web") {
    el.querySelector(".num").textContent = "";
    el.querySelector(".clitag").textContent = "WEB";
    el.querySelector(".pt").className = "pt rodando";
    el.querySelector('.acoes button[data-a="novo"]').title = "Outro card com esta página";
  } else {
    el.querySelector(".clitag").textContent = cliCurta(def).toUpperCase();
    el.querySelector(".clitag").title = def.cli_rotulo || "";
  }
  // Frente isolada funciona para qualquer harness local. O servidor cria o
  // worktree; não usamos flags específicas de Claude/OpenCode.
  el.querySelector('.acoes button[data-a="iso"]').hidden = def.tipo === "web" || !!def.server_id;
  cards.set(def.terminal_id, c);

  // Titulo = o nome dado ao painel (`cw novo --nome`), quando houver; o projeto vai
  // para a linha apagada ao lado.
  pintarNome(c);

  aplicarGeometria(c);
  iconesDoCard(c);
  ligarCard(c);
  el.addEventListener("mousedown", () => focar(def.terminal_id), true);
  focar(def.terminal_id);
  atualizarContador();
  return c;
}

/* Minimizar vira "restaurar" (chevron-down) e maximizar vira "restaurar" (minimize-2). */
function iconesDoCard(c) {
  const bMin = c.el.querySelector('.acoes button[data-a="min"]'), bMax = c.el.querySelector('.acoes button[data-a="max"]');
  bMin.innerHTML = ic(c.def.min ? "chevron-down" : "minus");
  bMin.title = bMin.ariaLabel = c.def.min ? "Restaurar" : "Minimizar";
  bMax.innerHTML = ic(c.def.antes ? "minimize-2" : "maximize-2");
  bMax.ariaLabel = c.def.antes ? "Restaurar tamanho" : "Maximizar";
  bMax.title = (c.def.antes ? "Restaurar tamanho" : "Maximizar") + " (duplo clique no cabeçalho)";
}

function pintarNome(c) {
  const def = c.def, el = c.el;
  el.querySelector(".nome").textContent = def.nome || def.project_name;
  el.querySelector(".nome").title = "Duplo clique para dar um nome a este painel";
  const caminho = def.tipo === "web" ? def.url
    : def.server_id ? (def.alvo || def.project_path) : (def.cwd || def.project_path);
  el.querySelector(".sub").textContent = def.nome ? `${def.project_name} · ${caminho}` : caminho;
  el.querySelector(".sub").title = caminho;
}

/* Renomear o painel no proprio cabecalho: Enter salva, Esc cancela, vazio volta ao projeto. */
function renomearPainel(c) {
  const alvo = c.el.querySelector(".nome");
  const inp = document.createElement("input");
  inp.className = "nome-ed"; inp.value = c.def.nome || ""; inp.placeholder = c.def.project_name || "";
  inp.maxLength = 60;
  let feito = false;
  const fim = (ok) => {
    if (feito) return; feito = true;
    if (ok) { c.def.nome = inp.value.trim(); salvar(); }
    inp.replaceWith(alvo); pintarNome(c);
    if (c.el.querySelector(".az-nome")) pintarAzulejo(c);
  };
  inp.addEventListener("keydown", (e) => {
    e.stopPropagation();
    if (e.key === "Enter") fim(true); else if (e.key === "Escape") fim(false);
  });
  inp.addEventListener("mousedown", (e) => e.stopPropagation());
  inp.addEventListener("dblclick", (e) => e.stopPropagation());
  inp.addEventListener("blur", () => fim(true));
  alvo.replaceWith(inp); inp.focus(); inp.select();
}

/* Pilula da CLI no cabecalho, mono e curta: claude, opencode, bash, ssh. */
function cliCurta(def) {
  if (def.server_id) return "ssh";
  const ag = rotuloAgente(def);
  if (ag) return ag.toLowerCase();
  const exe = (def.cmd || "").trim().split(/\s+/)[0];
  return (exe || def.shell || "shell").split(/[\\/]/).pop().replace(/\.exe$/i, "").toLowerCase();
}

function rotuloAgente(def) {
  if (!def.harness) return "";
  const modelo = (def.modelo || "").split("/").pop();
  return [def.harness, modelo].filter(Boolean).join(" · ");
}

/* O CLI que esta rodando DENTRO do card manda: se o usuario sai do Claude e
   abre o OpenCode (ou o contrario), o def acompanha para o reinicio nao voltar
   o outro CLI. Quem denuncia e o titulo OSC (term.js -> Painel.aoCli). */
function trocarCliDoDef(c, cli) {
  const d = c.def;
  if (cli === "opencode") {
    if (d.cli === "opencode" && /^opencode(\s|$)/.test(d.cmd || "")) return;
    Object.assign(d, { cli: "opencode", cli_rotulo: "OpenCode", cmd: "opencode", shell: "bash", harness: "" });
  } else if (cli === "claude") {
    // Nao sobrescreve `claude --resume <id>`: a conversa daquele painel continua.
    if (d.cli === "claude" && /^claude(\s|$)/.test(d.cmd || "")) return;
    Object.assign(d, { cli: "claude", cli_rotulo: "Claude Code", cmd: "claude", shell: "bash", harness: "" });
  } else {
    return;
  }
  padrao.cliPorProjeto[d.project_id] = d.cli;
  const tag = c.el.querySelector(".clitag");
  if (tag) { tag.textContent = cliCurta(d).toUpperCase(); tag.title = d.cli_rotulo; }
  salvar();
}

/* Conteudo do azulejo: nome, estado (com a cor do ponto) e a ultima linha
   nao vazia do terminal — o suficiente para saber de longe quem e e o que faz. */
function pintarAzulejo(c) {
  const el = c.el, d = c.def;
  const nome = el.querySelector(".az-nome span:last-child");
  nome.textContent = d.nome || ((d.project_name || "?") + (d.n > 1 ? ` #${d.n}` : ""));
  if (d.tipo === "web") {
    el.querySelector(".az-pt").className = "az-pt pt rodando";
    el.querySelector(".az-est").innerHTML = ic("globe", 20) + "<span>web</span>";
    el.querySelector(".az-linha").textContent = d.url;
    el.querySelector(".azulejo").title = `${nome.textContent} · ${d.url} — duplo clique para abrir a 100%`;
    return;
  }
  let linha = "";
  const s = c.painel.status;
  const cls = "pt " + s;
  const est = el.querySelector(".est").textContent || ROTULO[s] || s;
  const b = c.painel.xterm.buffer.active;
  for (let y = b.baseY + b.cursorY; y >= 0 && y > b.baseY + b.cursorY - 40; y--) {
    const t = (b.getLine(y)?.translateToString(true) || "").trim();
    if (t) { linha = t; break; }
  }
  el.querySelector(".az-pt").className = "az-pt " + cls;
  const quem = rotuloAgente(d);
  el.querySelector(".az-est").innerHTML = icEstado(ESTADO_DS[s], 20) + `<span${est === est.toUpperCase() ? ' class="cx"' : ""}>${esc(quem ? `${quem} · ${est}` : est)}</span>`;
  if (s === "aguardando" && el.dataset.esperaDesde) linha = (el.querySelector(".espera .txt")?.dataset.motivo || "aguardando") + " · " + tempoEspera(el);
  el.querySelector(".az-linha").textContent = linha;
  el.querySelector(".azulejo").title = `${nome.textContent} · ${est}${linha ? " · " + linha : ""} — duplo clique para abrir a 100%`;
}

function pintarStatus(el, s, painel) {
  el.querySelector(".pt").className = "pt " + s;
  if (el.classList.contains("azulejo")) {
    const c = [...cards.values()].find((x) => x.el === el);
    if (c) queueMicrotask(() => pintarAzulejo(c));
  }
  // data-state do design system: so le o estado que o term.js ja calculou.
  const ds = ESTADO_DS[s];
  if (ds) el.dataset.state = ds; else delete el.dataset.state;
  // Quando entrou em "aguardando" (para o "ha N min"; zera ao recarregar a pagina).
  if (ds === "waiting") el.dataset.esperaDesde = el.dataset.esperaDesde || Date.now(); else delete el.dataset.esperaDesde;
  const est = el.querySelector(".est");
  est.className = "tag est " + s;
  const a = painel && painel.agente;
  // Com hook: "Trabalhando" mostra a ferramenta ("Bash: pnpm test"); "Aguardando" diz o porque
  // (PERMISSÃO ou RESPONDA). Os prefixos "Trabalhando · " e "Aguardando · " vem do CSS.
  let txt = ROTULO[s] || s.toUpperCase(), titulo = "", cls = "txt cx";
  if (a && s === "trabalhando" && a.ferramenta) {
    txt = a.ferramenta.length > 34 ? a.ferramenta.slice(0, 33) + "…" : a.ferramenta;
    titulo = a.ferramenta; cls = "txt ferr";
  } else if (a && s === "aguardando") {
    txt = a.motivo === "pergunta" ? "RESPONDA" : "PERMISSÃO";
    titulo = a.ferramenta || "o agente está esperando você"; cls = "txt cx esp";
  } else if (s === "aguardando") {
    titulo = "o agente está esperando você";
  } else if (s === "erro" && painel && painel.saidaCode) {
    txt = "ERRO · CÓDIGO " + painel.saidaCode;
  }
  est.innerHTML = (ds ? icEstado(ds) : "") + `<span class="${cls}">${esc(txt)}</span>`;
  est.title = titulo;
  const espera = el.querySelector(".espera .txt");
  if (espera) {
    espera.dataset.motivo = a && a.motivo === "pergunta" ? "Pergunta para você" : "Pedido de permissão";
    espera.title = titulo;
    pintarEspera(el);
  }
  atualizarContador();
}

/* Card -> pixels de TELA, INTEIROS, sem transform.
   Inteiro importa: o canvas WebGL do xterm num deslocamento fracionario (o pan
   dele era y=375,37px) e reamostrado com filtro bilinear pelo compositor. Era
   o "fosco" que sobrava mesmo com a fonte rasterizada no tamanho certo: o
   terminal vivia dentro do #mundo com scale(z) e depois scale(1/z), e a
   posicao final na tela nao caia em pixel inteiro.
   `adiar`: so o retangulo; a re-rasterizacao do terminal (fonte, grade,
   resize do PTY) fica para o debounce de aplicarVista. */
function aplicarGeometria(c, { adiar = false } = {}) {
  const d = c.def, z = vista.zoom;
  d.w = Math.min(MAX_W, Math.max(MIN_W, d.w || MIN_W));
  d.h = Math.min(MAX_H, Math.max(MIN_H, d.h || MIN_H));
  // Cabecalho em pixels REAIS: num card estreito na tela (zoom baixo) as tags
  // e os botoes secundarios nao cabem — ficam so nome, tamanho, minimizar, fechar.
  c.el.classList.toggle("estreito", d.w * z < 480);
  c.el.classList.toggle("sem-caminho", d.w * z < 600);
  // Azulejo quando o card fica PEQUENO DEMAIS NA TELA para ser um terminal
  // (menos de ~22 colunas ou ~5 linhas) — pelo tamanho em pixels de tela, nao
  // pela porcentagem do zoom: quem trabalha a 38% com cards altos continua
  // vendo terminais (02-09-2026: o limiar por zoom travou o canvas dele).
  // O terminal nem e medido nem redimensionado no azulejo (nada de resize no
  // PTY a cada notch com 30 paineis); o card tem o tamanho REAL do zoom, sem o
  // piso do cabecalho: a 5% e um ponto de 19px, e e assim que vira mapa.
  const az = !d.min && (d.w * z < AZULEJO_LARG || d.h * z < AZULEJO_ALT);
  const hReal = az ? Math.max(12, Math.round(d.h * z))
    : d.min ? CAB : Math.max(CAB + 10, Math.round(d.h * z));
  Object.assign(c.el.style, {
    left: Math.round(vista.x + d.x * z) + "px", top: Math.round(vista.y + d.y * z) + "px",
    width: Math.round(d.w * z) + "px", height: hReal + "px", zIndex: d.z || 1,
  });
  c.el.classList.toggle("azulejo", az);
  c.el.classList.toggle("mini", az && hReal < 56);
  c.el.classList.toggle("ponto", az && hReal < 26);
  if (az) { pintarAzulejo(c); return; }
  if (d.min) return;
  if (adiar) return;
  c._z = z;
  if (c.painel) c.painel.ajustar(Math.round(d.w * z), Math.max(10, hReal - CAB), z);
}

function focar(id) {
  for (const [k, c] of cards) c.el.classList.toggle("focado", k === id);
  const c = cards.get(id);
  if (!c) return;
  c.def.z = ++zTopo;
  c.el.style.zIndex = c.def.z;
  if (c.painel) c.painel.aoFocar();
}

function focado() {
  return [...cards.values()].find((c) => c.el.classList.contains("focado")) || null;
}

/* ------------------------------------------------------- mover e esticar */

function ligarCard(c) {
  const cab = c.el.querySelector(".cab");

  // Arrastar: pelo cabecalho e, no modo azulejo (sem cabecalho), pelo proprio
  // azulejo — arrumar o mapa afastado e justamente quando mais se arrasta.
  const iniciarArrasto = (e) => {
    if (e.target.closest("button") || c.def.fix || e.button !== 0) return;
    e.preventDefault();
    const x0 = e.clientX, y0 = e.clientY, dx = c.def.x, dy = c.def.y;
    document.body.classList.add("arrastando");
    const mover = (ev) => {
      // Divide pelo zoom: 10px de mouse com zoom 0.5 sao 20px de mundo.
      c.def.x = Math.round(dx + (ev.clientX - x0) / vista.zoom);
      c.def.y = Math.round(dy + (ev.clientY - y0) / vista.zoom);
      aplicarGeometria(c, { adiar: true });
    };
    const soltar = () => {
      document.removeEventListener("mousemove", mover);
      document.removeEventListener("mouseup", soltar);
      document.body.classList.remove("arrastando");
      salvar();
    };
    document.addEventListener("mousemove", mover);
    document.addEventListener("mouseup", soltar);
  };
  cab.addEventListener("mousedown", iniciarArrasto);
  c.el.querySelector(".azulejo").addEventListener("mousedown", iniciarArrasto);

  // Duplo clique no cabecalho: maximiza / restaura (padrao de janela).
  cab.addEventListener("dblclick", (e) => {
    if (e.target.closest(".nome")) { e.stopPropagation(); renomearPainel(c); return; }
    if (!e.target.closest("button")) acao("max", c);
  });

  // Alcas: qualquer borda ou canto. Puxar pela esquerda/topo move x/y junto
  // para a borda oposta ficar parada, como numa janela de verdade.
  for (const alca of c.el.querySelectorAll(".alca")) {
    alca.addEventListener("mousedown", (e) => {
      e.preventDefault(); e.stopPropagation();
      const dir = alca.dataset.d, x0 = e.clientX, y0 = e.clientY;
      const g0 = { x: c.def.x, y: c.def.y, w: c.def.w, h: c.def.h };
      document.body.classList.add("arrastando");
      const mover = (ev) => {
        const dx = (ev.clientX - x0) / vista.zoom, dy = (ev.clientY - y0) / vista.zoom;
        let { x, y, w, h } = g0;
        if (dir.includes("e")) w = g0.w + dx;
        if (dir.includes("s")) h = g0.h + dy;
        if (dir.includes("w")) { w = g0.w - dx; x = g0.x + dx; }
        if (dir.includes("n")) { h = g0.h - dy; y = g0.y + dy; }
        if (w < MIN_W) { if (dir.includes("w")) x = g0.x + g0.w - MIN_W; w = MIN_W; }
        if (h < MIN_H) { if (dir.includes("n")) y = g0.y + g0.h - MIN_H; h = MIN_H; }
        Object.assign(c.def, { x: Math.round(x), y: Math.round(y), w: Math.round(w), h: Math.round(h) });
        aplicarGeometria(c);
      };
      const soltar = () => {
        document.removeEventListener("mousemove", mover);
        document.removeEventListener("mouseup", soltar);
        document.body.classList.remove("arrastando");
        lembrarTamanho(c);
        salvar();
      };
      document.addEventListener("mousemove", mover);
      document.addEventListener("mouseup", soltar);
    });
  }

  c.el.querySelector(".acoes").addEventListener("click", (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    e.stopPropagation();
    acao(b.dataset.a, c);
  });
}

async function acao(a, c) {
  const d = c.def;
  if (a === "min") {
    d.min = !d.min;
    c.el.classList.toggle("minimizado", d.min);
    aplicarGeometria(c);
  } else if (a === "max") {
    if (d.antes) {
      const v = d.antes.vista;
      Object.assign(d, { x: d.antes.x, y: d.antes.y, w: d.antes.w, h: d.antes.h });
      d.antes = null;
      if (v) { vista = { ...v }; aplicarVista(); }
    } else {
      // Maximizar = ocupar a tela A 100%: o tamanho de mundo e o da tela, e a
      // vista vai a 100% em cima do card. NUNCA tela/zoom — a 5% dava 30000px de
      // mundo e todo painel seguinte nascia gigante.
      d.antes = { x: d.x, y: d.y, w: d.w, h: d.h, vista: { ...vista } };
      const tela = $("#tela").getBoundingClientRect();
      // 16px de margem e 52px livres embaixo para o HUD recolhido.
      d.w = Math.min(MAX_W, Math.round(tela.width) - 32);
      d.h = Math.min(MAX_H, Math.round(tela.height) - 16 - 52);
      d.min = false;
      c.el.classList.remove("minimizado");
      vista = { zoom: 1, x: 16 - d.x, y: 16 - d.y };
      aplicarVista();
    }
    aplicarGeometria(c);
  } else if (a === "fix") {
    d.fix = !d.fix;
    c.el.classList.toggle("fixado", d.fix);
  } else if (a === "tam") {
    const b = c.el.querySelector('.acoes button[data-a="tam"]').getBoundingClientRect();
    menuTamanhos(c, b.left, b.bottom + 4);
    return;
  } else if (a === "novo") {
    if (d.tipo === "web") { abrirWeb(d.url, d.nome); return; }
    // Outro terminal DESTE card: mesma pasta (worktree incluído) e a CLI sem
    // `-w`, que criaria um worktree novo em vez de abrir na frente atual.
    abrirPainel(baseDe(d), d.shell, comandoSemWorktree(d), {
      cwd: d.cwd || "", worktree: d.worktree || "", worktree_branch: d.worktree_branch || "",
      harness: d.harness || d.cli || "", cli: dados.clis.find((x) => x.id === d.cli),
      naoPreferir: true,
    });
    return;
  } else if (a === "iso") {
    const nome = (prompt("Nome da frente isolada (ex.: esteira-agenda):") || "").trim()
      .toLowerCase().normalize("NFD").replace(/[\u0300-\u036f]/g, "")
      .replace(/[^a-z0-9._-]+/g, "-").replace(/^-+|-+$/g, "").slice(0, 41);
    if (!nome) return;
    const botao = c.el.querySelector('.acoes button[data-a="iso"]');
    botao.disabled = true;
    try {
      const r = await fetch(api("/api/worktrees"), {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ alvo: d.project_path, nome }),
      });
      const resposta = await r.json();
      if (!r.ok) throw new Error(resposta.detail || "não consegui criar a frente");
      // A frente herda a CLI da origem. `claude -w nome` (card antigo) não pode
      // atravessar: o isolamento agora é do Canvas, não da CLI.
      const cli = dados.clis.find((x) => x.id === d.cli);
      const nova = abrirPainel(baseDe(d), d.shell, comandoSemWorktree(d), {
        cwd: resposta.cwd || resposta.caminho, worktree: resposta.caminho,
        worktree_branch: resposta.branch, cli, harness: d.harness || d.cli || "",
        naoPreferir: true,
      });
      nova.nome = nome;
      pintarNome(cards.get(nova.terminal_id));
      salvar();
      centralizar(nova.terminal_id);
      toast(`${resposta.reuso ? "frente isolada aberta" : "frente isolada criada"}: ${nome} · ${resposta.cwd || resposta.caminho}`);
    } catch (e) {
      toast(e.message || "não consegui criar a frente isolada", true);
    } finally {
      botao.disabled = false;
    }
    return;
  } else if (a === "fech") {
    fechar(d.terminal_id);
    return;
  }
  iconesDoCard(c);
  atualizarHud();
  salvar();
}

function baseDe(d) {
  return {
    id: d.project_id, tipo: d.server_id ? "servidor" : "local",
    nome: d.project_name, rotulo: d.project_name,
    caminho: d.project_path, alvo: d.alvo,
    host_id: d.server_id || undefined, remoto: d.tmux ? d.cd : undefined, tmux: d.tmux || undefined,
  };
}

/* Card antigo de frente do Claude guarda `claude -w nome` no cmd. Esse `-w` é
   do Claude Code e criaria OUTRO worktree dentro do worktree do Canvas; a
   frente nova tem de rodar a CLI limpa na pasta que o servidor criou. */
function comandoSemWorktree(d) {
  const cmd = (d.cmd || "").trim();
  if (!/^claude(\s|$)/.test(cmd)) return cmd;
  return cmd.replace(/(^|\s)(?:-w|--worktree)(?:=|\s+)[^\s]+/g, "$1")
    .replace(/\s+/g, " ").trim() || "claude";
}

/* opts.semEncerrar: o servidor ja matou o processo (fechado pela CLI `cw`) —
   so tira o card da tela. */
async function fechar(id, opts = {}) {
  const c = cards.get(id);
  if (!c) return;
  if (c.painel) c.painel.destruir();
  if (!opts.semEncerrar && c.def.tipo !== "web") fetch(api(`/api/terminal/${encodeURIComponent(id)}/encerrar`), { method: "POST" }).catch(() => {});
  c.el.remove();
  cards.delete(id);
  atualizarContador();
  salvar();
}

/* ------------------------------------------------------------ abrir novo */

function novoId() { return "t-" + Math.random().toString(36).slice(2, 10); }

function proximoN(projectId) {
  const usados = [...cards.values()]
    .filter((c) => c.def.project_id === projectId)
    .map((c) => c.def.n || 1);
  let n = 1;
  while (usados.includes(n)) n++;
  return n;
}

function identidade(alvo) {
  return {
    project_id: alvo.id, project_name: alvo.rotulo || alvo.nome,
    project_path: alvo.caminho || "",
    server_id: alvo.tipo === "servidor" ? (alvo.host_id || alvo.id) : null, alvo: alvo.alvo || null,
  };
}

/* extra: {cli} escolhida agora na paleta; {cwd, cd} pasta local / remota;
   {harness, worktree, worktree_branch} preservam a identidade da frente. */
function abrirPainel(alvo, shell, cmd, extra = {}) {
  const cli = cliPara(alvo, extra.cli);
  // `naoPreferir`: clonar um card (+) nao muda a CLI preferida do projeto.
  if (extra.cli && !extra.naoPreferir) { padrao.cliPorProjeto[alvo.id] = extra.cli.id; }
  let rotulo = cli.rotulo || null;
  registrarRecente(alvo.id);
  const t = padrao.terminal;
  const vaga = vagaLivre(t.w, t.h);
  const def = {
    tipo: "terminal", terminal_id: novoId(), ...identidade(alvo),
    cli: cli.id || null, cli_rotulo: rotulo, shell: shell || cli.shell || "powershell",
    cmd: cmd !== undefined ? cmd : (cli.comando || ""),
    cwd: extra.cwd || "", cd: extra.cd || alvo.remoto || "", tmux: alvo.tmux || "",
    harness: extra.harness || alvo.harness || "",
    worktree: extra.worktree || "", worktree_branch: extra.worktree_branch || "",
    n: proximoN(alvo.id), fonte: padrao.fonteTerminal || 14,
    x: vaga.x, y: vaga.y, w: t.w, h: t.h, z: ++zTopo, min: false, fix: false, antes: null,
  };
  criarCard(def);
  salvar();
  return def;
}

/* URL aceita no card web: so http(s), e nunca o proprio canvas (com allow-same-origin
   a pagina leria o token e mandaria nos terminais). */
function urlWeb(texto) {
  let u;
  try { u = new URL(/^[a-z][a-z0-9+.-]*:\/\//i.test(texto) ? texto : "http://" + texto); } catch { return null; }
  if (u.protocol !== "http:" && u.protocol !== "https:") return null;
  if (u.origin === location.origin) return null;
  return u.href;
}

function abrirWeb(texto, nome) {
  const url = urlWeb(String(texto || "").trim());
  if (!url) { toast("endereço inválido (só http/https, e não o próprio canvas)", true); return null; }
  const t = padrao.web || padrao.terminal;
  const vaga = vagaLivre(t.w, t.h);
  const def = {
    tipo: "web", terminal_id: novoId(), url, nome: nome || "",
    project_id: "w:" + url, project_name: new URL(url).host,
    x: vaga.x, y: vaga.y, w: t.w, h: t.h, z: ++zTopo, min: false, fix: false, antes: null,
  };
  criarCard(def);
  salvar();
  centralizar(def.terminal_id);
  return def;
}

/* -------------------------------------------------------------- tamanhos */

/* O ultimo tamanho ajustado vira o tamanho dos PROXIMOS paineis do mesmo tipo.
   Maximizar nao conta (e temporario, e o proximo painel nasceria gigante). */
function lembrarTamanho(c) {
  const d = c.def;
  if (d.antes) return;
  padrao[d.tipo] = { w: d.w, h: d.h };
  salvar();
}

function aplicarPreset(c, w, h) {
  const d = c.def;
  d.antes = null; d.min = false;
  c.el.classList.remove("minimizado");
  d.w = Math.max(MIN_W, w); d.h = Math.max(MIN_H, h);
  aplicarGeometria(c);
  lembrarTamanho(c);
  salvar();
}

function redimensionarPasso(c, tecla) {
  const d = c.def, P = 40;
  if (tecla === "ArrowRight") d.w += P;
  else if (tecla === "ArrowLeft") d.w = Math.max(MIN_W, d.w - P);
  else if (tecla === "ArrowDown") d.h += P;
  else if (tecla === "ArrowUp") d.h = Math.max(MIN_H, d.h - P);
  aplicarGeometria(c);
  lembrarTamanho(c);
  salvar();
}

function mudarFonte(c, delta) {
  const f = c.painel.mudarFonte(delta);
  c.def.fonte = f;
  padrao.fonteTerminal = f;
  aplicarGeometria(c);
  salvar();
  toast(`fonte ${f}px`);
}

/* Tamanhos PERSONALIZADOS: os dele, com nome, em `padrao.presets` (canvas.json).
   Pedido de 02-09-2026: "preciso personalizar o tamanho e achar um tamanho
   ideal para replicar" — daí o L×A livre, o salvar com nome, o "aplicar em
   todos" e o titulo dizendo quanto isso da NA TELA no zoom atual (colunas e
   linhas do terminal incluidas: e isso que decide se o tamanho e bom). */
function presetsPersonalizados() {
  if (!Array.isArray(padrao.presets)) padrao.presets = [];
  return padrao.presets;
}

function salvarPreset(nome, w, h) {
  const ps = presetsPersonalizados();
  const i = ps.findIndex((p) => p.nome === nome);
  const p = { nome, w, h };
  if (i >= 0) ps[i] = p; else ps.push(p);
  salvar();
}

function apagarPreset(nome) {
  padrao.presets = presetsPersonalizados().filter((p) => p.nome !== nome);
  salvar();
}

function aplicarEmTodos(tipo, w, h) {
  let n = 0;
  for (const c of cards.values()) {
    if ((c.def.tipo || "terminal") !== tipo || c.def.min) continue;
    c.def.antes = null;
    c.def.w = Math.max(MIN_W, w); c.def.h = Math.max(MIN_H, h);
    aplicarGeometria(c);
    n++;
  }
  padrao[tipo] = { w: Math.max(MIN_W, w), h: Math.max(MIN_H, h) };
  salvar();
  return n;
}

function menuTamanhos(c, x, y) {
  let m = $("#menuTam");
  if (!m) { m = document.createElement("div"); m.id = "menuTam"; document.body.appendChild(m); }
  const d = c.def, z = vista.zoom;
  const tipo = d.tipo || "terminal";
  // A fonte e em pixels de tela e nao encolhe ao afastar o zoom; so acima de
  // 100% ela cresce — e so ai vale a pena dizer "na tela".
  const fonteInfo = c.painel
    ? ` · fonte ${c.painel.fonte}px` + (z > 1.001 ? ` → ${c.painel.fonteNaTela}px na tela` : "")
    : "";
  const grade = c.painel ? ` · ${c.painel.xterm.cols} col × ${c.painel.xterm.rows} lin` : "";
  const naTela = `${Math.round(d.w * z)}×${Math.round(d.h * z)} na tela (${Math.round(z * 100)}%)`;
  const meus = presetsPersonalizados();
  const atual = (w, h) => `<span class="marca">${w === d.w && h === d.h ? ic("check") : ""}</span>`;
  m.innerHTML = `<div class="cabecalho"><b>Tamanho do painel</b><span class="titulo">Agora ${d.w}×${d.h}${grade}${fonteInfo} · ${naTela}</span></div>` +
    PRESETS.map(([n, w, h]) =>
      `<div class="mi" data-w="${w}" data-h="${h}">${atual(w, h)}${n}<small>${w}×${h}</small></div>`).join("") +
    `<div class="sep"></div><div class="titulo">Meus tamanhos</div>` +
    (meus.length ? meus.map((p) =>
      `<div class="mi" data-w="${p.w}" data-h="${p.h}">${atual(p.w, p.h)}${esc(p.nome)}<small>${p.w}×${p.h}</small><span class="apagar" data-apagar="${esc(p.nome)}" title="Apagar este preset" aria-label="Apagar este preset">${ic("x")}</span></div>`).join("")
      : `<div class="vazio">nenhum ainda — defina abaixo e salve com um nome</div>`) +
    `<div class="form">
       <label>L <input type="number" id="tamW" value="${d.w}" min="${MIN_W}" step="10"></label>
       <label>A <input type="number" id="tamH" value="${d.h}" min="${MIN_H}" step="10"></label>
       <button class="bt sec" data-f="aplicar" title="Aplica neste painel">Aplicar</button>
       <input id="tamNome" placeholder="nome do preset" maxlength="24">
       <button class="bt" data-f="salvar" title="Salva em Meus tamanhos e aplica">Salvar</button>
       <button class="bt sec largo" data-f="todos" title="Aplica L×A em todos os painéis deste tipo e nos próximos">Aplicar em todos os ${tipo === "terminal" ? "terminais" : tipo + "s"}</button>
     </div>
     <div class="sep"></div>
     <div class="mi" data-a="tela"><span class="marca"></span>Ajustar à tela<small>duplo clique</small></div>
     <div class="mi" data-a="lembrar"><span class="marca"></span>Usar este tamanho nos novos painéis</div>
     <div class="sep"></div>
     <div class="mi" data-a="f+"><span class="marca"></span>Fonte maior<small>Ctrl =</small></div>
     <div class="mi" data-a="f-"><span class="marca"></span>Fonte menor<small>Ctrl −</small></div>`;
  m.hidden = false;
  m.style.left = Math.min(x, innerWidth - 350) + "px";
  m.style.top = Math.min(y, innerHeight - 460) + "px";
  const lerLA = () => {
    const w = Math.max(MIN_W, Math.round(+m.querySelector("#tamW").value || 0));
    const h = Math.max(MIN_H, Math.round(+m.querySelector("#tamH").value || 0));
    return [w, h];
  };
  const acaoForm = (f) => {
    const [w, h] = lerLA();
    if (f === "aplicar") { aplicarPreset(c, w, h); m.hidden = true; }
    else if (f === "salvar") {
      const nome = m.querySelector("#tamNome").value.trim();
      if (!nome) { toast("dê um nome ao preset", true); m.querySelector("#tamNome").focus(); return; }
      salvarPreset(nome, w, h); aplicarPreset(c, w, h); m.hidden = true;
      toast(`preset "${nome}" salvo: ${w}×${h}`);
    } else if (f === "todos") {
      const n = aplicarEmTodos(tipo, w, h); m.hidden = true;
      toast(`${n} painéis agora com ${w}×${h} (e os próximos também)`);
    }
  };
  m.querySelectorAll("#tamW, #tamH, #tamNome").forEach((inp) => {
    inp.addEventListener("keydown", (e) => {
      e.stopPropagation();                        // nao vira atalho do workspace
      if (e.key === "Enter") acaoForm(inp.id === "tamNome" ? "salvar" : "aplicar");
      if (e.key === "Escape") m.hidden = true;
    });
  });
  m.onclick = (e) => {
    const ap = e.target.closest(".apagar");
    if (ap) { e.stopPropagation(); apagarPreset(ap.dataset.apagar); menuTamanhos(c, x, y); return; }
    const bt = e.target.closest("[data-f]");
    if (bt) { acaoForm(bt.dataset.f); return; }
    const it = e.target.closest(".mi");
    if (!it) return;
    m.hidden = true;
    if (it.dataset.w) aplicarPreset(c, +it.dataset.w, +it.dataset.h);
    else if (it.dataset.a === "tela") acao("max", c);
    else if (it.dataset.a === "lembrar") { d.antes = null; lembrarTamanho(c); toast(`novos painéis nascem com ${d.w}×${d.h}`); }
    else if (it.dataset.a === "f+") mudarFonte(c, +1);
    else if (it.dataset.a === "f-") mudarFonte(c, -1);
  };
}

/* Reorganiza todos os paineis (menos os fixados) numa grade quase quadrada
   (4 -> 2x2, 6 -> 3x2, 9 -> 3x3), sem sobreposicao, e reenquadra. Os terminais
   voltam ao TAMANHO_ARRUMAR e saem do minimizado: manter o tamanho de cada um
   deixava a grade torta e o enquadramento caia a ~30% (13-12-2026). Num canvas infinito "a largura da tela" nao significa
   nada como limite — a primeira versao empilhava tudo numa coluna so. */
function arrumar() {
  const lista = [...cards.values()].filter((c) => !c.def.fix);
  if (!lista.length) return;
  for (const c of lista) {
    if (c.def.tipo === "web") continue;
    Object.assign(c.def, TAMANHO_ARRUMAR, { min: false, antes: null });
    c.el.classList.remove("minimizado");
  }
  arrumarGrade(lista.sort((a, b) => (a.def.z || 0) - (b.def.z || 0)));
  visaoGeral();
  salvar();
}

function arrumarGrade(lista) {
  const n = lista.length, cols = Math.ceil(Math.sqrt(n)), GAP = 26;
  const largCol = [], altLin = [];
  lista.forEach((c, i) => {
    const col = i % cols, lin = Math.floor(i / cols), d = c.def;
    largCol[col] = Math.max(largCol[col] || 0, d.w);
    altLin[lin] = Math.max(altLin[lin] || 0, d.min ? CAB : d.h);
  });
  lista.forEach((c, i) => {
    const col = i % cols, lin = Math.floor(i / cols), d = c.def;
    d.x = 40 + largCol.slice(0, col).reduce((s, w) => s + w + GAP, 0);
    d.y = 30 + altLin.slice(0, lin).reduce((s, h) => s + h + GAP, 0);
    aplicarGeometria(c);
  });
}

/* -------------------------------------------------------------- contador */

function atualizarContador() {
  const ds = [...cards.values()];
  const ts = ds.filter((c) => c.def.tipo !== "web");
  const estadoDe = (c) => (c.painel ? c.painel.status : "conectando");
  const conta = (s) => ts.filter((c) => estadoDe(c) === s).length;
  // Resumo dos agentes: so os estados com contagem > 0. "Aguardando" e um botao que leva ate o proximo.
  const pilula = (n, cls, icone, um, varios, title) => n
    ? `<span class="pill ${cls}" title="${title}">${ic(icone, 14)}${n} ${n === 1 ? um : varios}</span>` : "";
  const ag = conta("aguardando");
  $("#contador").innerHTML =
    (ag ? `<button class="bt aguardando" data-a="aguardando" title="Ir até o próximo terminal que espera você (Ctrl+.)">${ic("hand")}<span title="aguardando você (permissão ou pergunta)">${ag} aguardando você</span></button>` : "") +
    pilula(conta("processando") + conta("trabalhando"), "pill-working", "loader-circle", "trabalhando", "trabalhando", "processando ou com o agente trabalhando") +
    pilula(conta("rodando") + conta("pronto"), "pill-ready", "circle-check", "pronto", "prontos", "rodando ou prontos") +
    pilula(conta("erro"), "pill-error", "circle-x", "erro", "erros", "terminais com erro") +
    pilula(conta("offline"), "pill-offline", "unplug", "offline", "offline", "terminais encerrados") +
    pilula(ds.length - ts.length, "", "globe", "web", "web", "cards web");
  atualizarHud();
  agendarMini();
  $("#vazio").style.display = ds.length ? "none" : "flex";
  if (!ds.length) pintarVazio();
}

/* "Pedido de permissao · ha 2 min" na barra do card aguardando (e no azulejo dele). */
function tempoEspera(el) {
  const m = Math.floor((Date.now() - Number(el.dataset.esperaDesde || Date.now())) / 60000);
  return m < 1 ? "agora" : `há ${m} min`;
}
function pintarEspera(el) {
  const t = el.querySelector(".espera .txt");
  if (t && el.dataset.esperaDesde) t.textContent = `${t.dataset.motivo} · ${tempoEspera(el)}`;
}

/* Canvas vazio: titulo com o nome da area e os 5 projetos recentes (clique abre como na paleta). */
function pintarVazio() {
  const area = AREAS.find((a) => a.id === AREA);
  $("#vazioTitulo").textContent = "Abra o primeiro terminal" + (area ? " de " + area.nome : "");
  const todos = itens();
  const rec = recentes.map((id) => todos.find((x) => x.id === id)).filter(Boolean).slice(0, 5);
  $("#vazioRecentes").innerHTML = rec.length ? `<div class="rotulo">Recentes</div>` + rec.map((x) => `
    <button class="rec" data-id="${esc(x.id)}"><span class="ic">${ic(x.tipo === "servidor" ? "square-terminal" : "folder")}</span>
      <span>${esc(x.rotulo)}</span><span class="c">${esc(x.alvo || x.caminho)}</span></button>`).join("") : "";
}

/* HUD recolhido com um card maximizado; ponto ambar se outro card espera voce. */
function atualizarHud() {
  const max = [...cards.values()].find((c) => c.def.antes);
  document.body.classList.toggle("com-max", !!max);
  document.body.classList.toggle("espera-fora", [...cards.values()].some((c) => c !== max && c.painel && c.painel.status === "aguardando"));
}

/* Ctrl+. (e o botao ambar da barra): proximo card que espera voce, nesta aba ou em outra
   (troca de aba e foca la). Centraliza a 100% e foca o terminal. Ciclo entre eles. */
let ultimoAguardando = null;
async function irParaAguardando() {
  if (focarAguardandoLocal()) return true;
  await carregarAreas();
  const outra = AREAS.find((a) => a.id !== AREA && a.aguardando > 0);
  if (outra) { irParaArea(outra.id, true); return true; }
  toast("nenhum terminal espera você agora");
  return false;
}
function focarAguardandoLocal() {
  const lista = [...cards.values()].filter((c) => c.painel && c.painel.status === "aguardando");
  if (!lista.length) return false;
  const i = lista.findIndex((c) => c.def.terminal_id === ultimoAguardando);
  const c = lista[(i + 1) % lista.length];
  ultimoAguardando = c.def.terminal_id;
  if (c.def.min) acao("min", c);
  vista.zoom = 1;
  centralizar(c.def.terminal_id);
  c.painel.xterm.focus();
  return true;
}

/* --------------------------------------------------------------- paleta */

let filtrados = [], sel = 0, cliTemp = null;

/* Qual CLI abre para este alvo. Precedencia: (1) escolha explicita agora (Tab),
   (2) ultima escolhida para este projeto no canvas, (3) `project_cli` do config
   do app antigo, (4) a CLI ativa do config, (5) a primeira da lista. */
function cliPara(alvo, explicita) {
  const porId = (id) => id && dados.clis.find((c) => c.id === id);
  return explicita || porId((padrao.cliPorProjeto || {})[alvo.id]) || porId(alvo.cli_id)
    || dados.clis.find((c) => c.ativa) || dados.clis[0] || {};
}

function registrarRecente(id) {
  recentes = [id, ...recentes.filter((x) => x !== id)].slice(0, 30);
  salvar();
}

function abertosIds() { return [...cards.values()].map((c) => c.def.project_id); }

function secaoDe(x) {
  if (x.aberto) return "NO CANVAS";
  if (x.recente < 9999) return "RECENTES";
  return x.tipo === "servidor" ? "SERVIDORES" : "PROJETOS";
}
const ORDEM_SECAO = { "NO CANVAS": 0, "RECENTES": 1, "PROJETOS": 2, "SERVIDORES": 3 };

/* Pasta colada na paleta (C:\...\PROJETO, com ou sem aspas) vira projeto local na hora,
   mesmo em subpasta que a varredura nao lista. Devolve null se nao parece caminho absoluto. */
function pastaDigitada(q) {
  const c = q.trim().replace(/^["']|["']$/g, "").replace(/[\\/]+$/, "");
  if (!/^[a-z]:[\\/]./i.test(c)) return null;
  return { id: "p:" + c, tipo: "local", rotulo: c.split(/[\\/]/).pop(), caminho: c, cli_id: null };
}

function itens() {
  const ja = new Set(abertosIds());
  const pos = new Map(recentes.map((id, i) => [id, i]));
  // Pastas coladas antes voltam pelos RECENTES (nao estao na varredura).
  const conhecidos = new Set([...dados.projetos, ...dados.hosts].map((x) => x.id));
  const colados = recentes.filter((id) => !conhecidos.has(id)).map((id) => pastaDigitada(id.slice(2))).filter(Boolean);
  return [...dados.projetos, ...colados, ...dados.hosts].map((x) => ({
    ...x, aberto: ja.has(x.id), recente: pos.has(x.id) ? pos.get(x.id) : 9999,
  }));
}

/* "/" na paleta: os comandos do canvas, cada um com uma linha dizendo o que
   faz — quem nao decorou atalho acha por aqui (como o "/" do Claude Code).
   `acao` devolve false para manter a paleta aberta. */
let armadoEncerrar = 0;
const COMANDOS = [
  { cmd: "/mapear", desc: "Lê as pastas de projeto dos servidores (servidores.json) e mostra cada projeto na lista, abrindo em tmux",
    acao: () => { mapearServidores(); } },
  { cmd: "/painel", desc: "Abre um terminal num projeto ou servidor — apague a barra e digite o nome",
    acao: () => false },
  { cmd: "/web", desc: "Abre uma página (http/https) num card — digite /web e o endereço, ex.: /web localhost:3000",
    acao: () => { abrirPaleta(); $("#busca").value = "/web "; pintarLista("/web "); } },
  { cmd: "/arrumar", desc: "Organiza todos os painéis em grade, sem sobreposição", acao: () => arrumar() },
  { cmd: "/geral", desc: "Enquadra todos os painéis (vira mapa de azulejos)  ·  tecla 1 ou Ctrl+0", acao: () => visaoGeral() },
  { cmd: "/100", desc: "Zoom 100% mantendo o centro  ·  tecla 0  (roda move · Ctrl+roda dá zoom · + −)", acao: () => zoomReset() },
  { cmd: "/foco", desc: "Vai até um painel aberto a 100% — escolha na lista No canvas", acao: () => false },
  { cmd: "/sincronizar", desc: "Workspaces entre PCs pelo GitHub: recebe as abas do outro PC (se mudaram) ou envia as daqui",
    acao: () => { syncInfo && syncInfo.pendente ? receberSync() : enviarSync(); } },
  { cmd: "/atualizar", desc: "Baixa a versão nova do canvas do GitHub (se mudou o servidor, reinicia: encerra os terminais e abre outra aba)",
    acao: () => { atualizarCanvas(); } },
  { cmd: "/ajuda", desc: "Atalhos do canvas",
    acao: () => abrirAjuda() },
  { cmd: "/encerrar", desc: "Para o servidor e encerra TODOS os terminais (fechar a janela não encerra nada)",
    acao: () => {
      if (Date.now() - armadoEncerrar < 5000) { armadoEncerrar = 0; encerrarTudo(false); return; }
      armadoEncerrar = Date.now();
      toast("escolha /encerrar de novo, em até 5s, para confirmar");
      return false;
    } },
];


function pintarComandos(t) {
  const q = t.slice(1);
  // Quem casa pelo NOME vem antes de quem casa so pela descricao ("/ge" e
  // /geral, nao /painel por causa de "digite o nome").
  const nome = COMANDOS.filter((c) => c.cmd.slice(1).startsWith(q));
  const desc = COMANDOS.filter((c) => !nome.includes(c) && q && c.desc.toLowerCase().includes(q));
  filtrados = [...nome, ...desc].map((c) => ({ ...c, comando: true, rotulo: c.cmd }));
  sel = 0; cliTemp = null;
  $("#lista").innerHTML = `<div class="secao">Comandos</div>` + filtrados.map((x, i) => `
    <div class="item comando ${x.cmd === "/encerrar" ? "perigo" : ""} ${i === 0 ? "sel" : ""}" data-i="${i}">
      <span class="ic">/</span>
      <span class="t">${x.cmd}</span>
      <span class="c">${x.desc}</span>
    </div>`).join("") + (filtrados.length ? "" : `<div class="secao">nenhum comando com "${esc(t)}"</div>`);
}

function abrirAjuda() { $("#ajuda").hidden = false; }
function fecharAjuda() { $("#ajuda").hidden = true; }

function pintarLista(q) {
  const web = q.trim().match(/^\/web\s+(\S+)/i);   // antes do toLowerCase: a URL tem maiusculas
  if (web) {
    const url = urlWeb(web[1]);
    filtrados = url ? [{ comando: true, rotulo: "/web", acao: () => { abrirWeb(url); } }] : [];
    sel = 0;
    $("#lista").innerHTML = `<div class="secao">Página num card</div>` + (url
      ? `<div class="item sel" data-i="0"><span class="ic">${ic("globe")}</span><span class="t">abrir</span><span class="c">${esc(url)}</span></div>`
      : `<div class="secao">endereço inválido (só http/https, e não o próprio canvas)</div>`);
    return;
  }
  const t = q.trim().toLowerCase();
  if (t.startsWith("/")) return pintarComandos(t);
  const pasta = pastaDigitada(q);
  if (pasta) {
    const existe = itens().find((x) => x.tipo !== "servidor" && x.caminho.toLowerCase() === pasta.caminho.toLowerCase());
    filtrados = [existe || { ...pasta, aberto: abertosIds().includes(pasta.id), recente: 9999 }];
  } else filtrados = itens()
    .filter((x) => !t || x.rotulo.toLowerCase().includes(t) || (x.caminho || "").toLowerCase().includes(t))
    .sort((a, b) => ORDEM_SECAO[secaoDe(a)] - ORDEM_SECAO[secaoDe(b)]
      || (b.fixo ? 1 : 0) - (a.fixo ? 1 : 0)
      || a.recente - b.recente
      || a.rotulo.localeCompare(b.rotulo, "pt", { sensitivity: "base" }))
    .slice(0, 300);   // 80 cortava os SERVIDORES fora (81 projetos + 12 hosts)
  sel = 0; cliTemp = null;
  let ultima = null;
  $("#lista").innerHTML = filtrados.map((x, i) => {
    const s = secaoDe(x);
    const cab = s !== ultima ? `<div class="secao">${s}</div>` : "";
    ultima = s;
    return cab + `
    <div class="item ${i === 0 ? "sel" : ""}" data-i="${i}">
      <span class="ic" title="${x.tipo === "servidor" ? "Servidor" : "Projeto local"}">${ic(x.tipo === "servidor" ? "square-terminal" : "folder")}</span>
      <span class="t">${esc(x.rotulo)}</span>${x.aberto ? '<span class="aberto">aberto</span>' : ""}
      <span class="c">${esc(x.alvo || x.caminho)}</span>
      ${x.tipo === "servidor" ? '<span class="pill pill-cli clitag">SSH</span>' : `
      <select class="tag clitag cli-select" aria-label="CLI para ${esc(x.rotulo)}" title="Escolha a CLI e clique no projeto para abrir">
        ${dados.clis.map((c) => `<option value="${esc(c.id)}" ${c.id === cliPara(x).id ? "selected" : ""}>${esc(c.rotulo)} · ${esc(c.shell)}</option>`).join("")}
      </select>`}
    </div>`;
  }).join("");
}

/* Tab na paleta: cicla a CLI com que ESTE item vai abrir. So para projeto local. */
function ciclarCli() {
  const x = filtrados[sel];
  if (!x || x.comando || x.tipo === "servidor" || !dados.clis.length) return;
  const atual = (cliTemp || cliPara(x)).id;
  const i = dados.clis.findIndex((c) => c.id === atual);
  cliTemp = dados.clis[(i + 1) % dados.clis.length];
  const tag = $$(".item")[sel]?.querySelector(".clitag");
  if (tag) { tag.value = cliTemp.id; tag.classList.add("temp"); }
}

function moverSel(d) {
  const ns = $$(".item");
  if (!ns.length) return;
  if (cliTemp) {                                   // desfaz a troca do item anterior
    const tag = ns[sel]?.querySelector(".clitag");
    if (tag) { tag.value = cliPara(filtrados[sel]).id; tag.classList.remove("temp"); }
    cliTemp = null;
  }
  ns[sel]?.classList.remove("sel");
  sel = (sel + d + ns.length) % ns.length;
  ns[sel].classList.add("sel");
  ns[sel].scrollIntoView({ block: "nearest" });
}

function abrirPaleta() {
  $("#paleta").classList.add("aberta");
  $("#busca").value = "";
  pintarLista("");
  $("#busca").focus();
}
function fecharPaleta() { $("#paleta").classList.remove("aberta"); cliTemp = null; }

async function mapearServidores() {
  toast("Mapeando os servidores…");
  try {
    const r = await fetch(api("/api/servidores/mapear"), { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" }).then((x) => x.json());
    const falhas = (r.resultado || []).filter((x) => x.erro);
    dados = await fetch(api("/api/dados")).then((x) => x.json());
    const total = (r.resultado || []).reduce((n, x) => n + (x.projetos || []).length, 0);
    toast(`${total} projeto(s) mapeado(s)` + (falhas.length ? ` · falhou: ${falhas.map((x) => x.host).join(", ")}` : ""), falhas.length > 0);
  } catch (e) { toast("Não consegui mapear os servidores", true); }
}

function escolher(forcarNovo = false) {
  const x = filtrados[sel];
  if (!x) return;
  if (x.comando) {
    fecharPaleta();
    if (x.acao() === false) abrirPaleta();       // o comando quer a paleta de volta (ex.: /painel)
    return;
  }
  const escolhida = cliTemp;
  fecharPaleta();
  // Ja esta no canvas e nao pediu outra CLI: vai ate ele em vez de duplicar —
  // e, se estava afastado (mapa), traz para 100%. Servidor nunca cai aqui (varios terminais
  // do mesmo servidor e o uso normal) e Shift+Enter forca um painel novo em qualquer item.
  if (x.aberto && !escolhida && !forcarNovo && (x.tipo !== "servidor" || x.tmux)) {
    const c = [...cards.values()].find((c) => c.def.project_id === x.id);
    if (c) return vista.zoom < LIMIAR_AZULEJO ? focarZoom(c.def.terminal_id) : centralizar(c.def.terminal_id);
  }
  const novo = abrirPainel(x, undefined, undefined, { cli: escolhida });
  if (novo) centralizar(novo.terminal_id);
}

/* ------------------------------------------------ mouse sob o zoom (xterm) */

/* ------------------------------------------------- areas de trabalho */

let AREAS = [];
async function carregarAreas() {
  try { AREAS = (await fetch(api("/api/areas")).then((r) => r.json())).areas || []; } catch (e) { AREAS = []; }
  pintarAbas();
  if (!cards.size) pintarVazio();
}

let ABA_ARRASTADA = null;
async function moverAba(de, para, depois) {
  if (!de || de === para) return;
  const ids = AREAS.map((x) => x.id).filter((i) => i !== de);
  ids.splice(ids.indexOf(para) + (depois ? 1 : 0), 0, de);
  AREAS = ids.map((i) => AREAS.find((x) => x.id === i));
  pintarAbas();
  try { await fetch(api("/api/areas/ordem"), { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ordem: ids }) }); } catch (e) { /* nada */ }
}

function pintarAbas() {
  const el = $("#abas");
  if (!el) return;
  el.innerHTML = AREAS.map((a) => `<button class="aba-area ${a.id === AREA ? "ativa" : ""}" data-area="${esc(a.id)}"
      title="${esc(a.nome)}${a.caminho ? " · " + esc(a.caminho) : ""} · ${a.paineis} painéis, ${a.vivos} vivos${a.aguardando ? " · " + a.aguardando + " aguardando você" : ""} · duplo clique renomeia"><span class="aba-nome">${esc(a.nome)}</span>${a.vivos ? ` <small>${a.vivos}</small>` : ""}${a.aguardando && a.id !== AREA ? `<span class="aba-alerta">${ic("hand", 14)}${Number(a.aguardando) || 0}</span>` : ""}<span class="aba-ed" title="Renomear esta área">${ic("pencil", 14)}</span>${a.id !== "principal" ? `<span class="aba-x" title="Remover esta área">${ic("x", 14)}</span>` : ""}</button>`).join("") +
    `<button class="aba-area nova" id="abaNova" aria-label="Nova área de trabalho" title="Nova área de trabalho (um projeto isolado)">${ic("plus")}</button>`;
  for (const b of el.querySelectorAll(".aba-area[data-area]")) {
    const a = AREAS.find((x) => x.id === b.dataset.area);
    b.addEventListener("click", (e) => e.target.closest(".aba-x") ? removerArea(a)
      : e.target.closest(".aba-ed") ? pedirAreaNova(a, b) : irParaArea(a.id));
    b.addEventListener("dblclick", () => pedirAreaNova(a, b));
    b.draggable = true;  // arrastar a aba muda a ordem (guardada no servidor)
    b.addEventListener("dragstart", (e) => { ABA_ARRASTADA = a.id; e.dataTransfer.effectAllowed = "move"; e.dataTransfer.setData("text/plain", a.id); b.style.opacity = ".4"; });
    b.addEventListener("dragend", () => { ABA_ARRASTADA = null; b.style.opacity = ""; });
    b.addEventListener("dragover", (e) => { if (ABA_ARRASTADA && ABA_ARRASTADA !== a.id) { e.preventDefault(); e.dataTransfer.dropEffect = "move"; } });
    b.addEventListener("drop", (e) => { e.preventDefault(); moverAba(ABA_ARRASTADA, a.id, e.clientX > b.getBoundingClientRect().left + b.offsetWidth / 2); });
  }
  $("#abaNova").addEventListener("click", () => pedirAreaNova());
  const ativa = el.querySelector(".aba-area.ativa");
  if (ativa) ativa.scrollIntoView({ inline: "nearest", block: "nearest" });
  if (!el.dataset.roda) {  // roda do mouse rola as abas na horizontal (muitas areas nao cabem)
    el.dataset.roda = "1";
    el.addEventListener("wheel", (e) => { if (e.deltaY) { el.scrollLeft += e.deltaY; e.preventDefault(); } }, { passive: false });
  }
}

async function removerArea(a) {
  if (!confirm(`Remover a área "${a.nome}"?`)) return;
  const r = await fetch(api(`/api/areas/${encodeURIComponent(a.id)}`), { method: "DELETE" }).catch(() => null);
  if (!r || !r.ok) { toast("não removi a área: " + ((r && (await r.json()).detail) || "sem servidor"), true); return; }
  if (a.id === AREA) location.href = urlDaArea("principal"); else carregarAreas();
}

async function irParaArea(id, focarAguardando = false) {
  if (id === AREA) return;
  await salvarAgora();
  try { await fetch(api("/api/areas/ativa"), { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ area: id }) }); } catch (e) { /* nada */ }
  location.href = urlDaArea(id) + (focarAguardando ? "&foco=aguardando" : "");
}

/* Sem `area`: cria uma nova. Com `area` (duplo clique na aba): o campo entra no lugar da aba e renomeia. */
function pedirAreaNova(area, aba) {
  const el = $("#abas");
  if (el.querySelector("#abaInput")) return;
  const inp = document.createElement("input");
  inp.id = "abaInput";
  inp.placeholder = area ? "novo nome (Enter salva · Esc cancela)" : "nome da área (Enter cria · Esc cancela)";
  if (area) { inp.value = area.nome; aba.replaceWith(inp); inp.select(); } else el.insertBefore(inp, $("#abaNova"));
  inp.focus();
  if (area) inp.addEventListener("blur", () => pintarAbas());
  inp.addEventListener("keydown", async (e) => {
    e.stopPropagation();
    if (e.key === "Escape") { if (area) pintarAbas(); else inp.remove(); return; }
    if (e.key !== "Enter") return;
    const nome = inp.value.trim();
    if (!nome) return;
    if (area) {
      const r = await fetch(api(`/api/areas/${encodeURIComponent(area.id)}`), {
        method: "PATCH", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ nome }) }).catch(() => null);
      if (!r || !r.ok) toast("não renomeei a área", true);
      carregarAreas();
      return;
    }
    // Se o nome bate com um projeto conhecido, a area ja nasce apontando para a pasta dele.
    const proj = (dados.projetos || []).find((p) => (p.rotulo || p.nome || "").toLowerCase() === nome.toLowerCase());
    let a;
    try {
      const r = await fetch(api("/api/areas"), { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ nome, caminho: proj ? proj.caminho : null }) });
      if (!r.ok) { toast("não criei a área: " + ((await r.json()).detail || r.status), true); return; }
      a = await r.json();
    } catch (err) { toast("não criei a área", true); return; }
    irParaArea(a.id);
  });
}

function salvarAgora() {
  clearTimeout(pendente);
  const paineis = [...cards.values()].map((c) => c.def);
  return fetch(api("/api/estado"), {
    method: "PUT", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ versao: 2, vista, paineis, padrao, recentes }),
  }).catch(() => {});
}

/* ------------------------------------------------------------- entradas */

function ligarTela() {
  const tela = $("#tela");
  // Nao ha corretor de mouse: nenhum card fica dentro de transform, entao as
  // coordenadas do mouse ja caem na celula certa do xterm em qualquer zoom.

  // Mover a vista arrastando — os tres jeitos do n8n: o FUNDO com o botao
  // esquerdo, o botao do MEIO em qualquer lugar, ou ESPACO segurado em qualquer
  // lugar. Com meio/espaco o clique e engolido na captura: o card (e o xterm
  // dentro dele) nem fica sabendo — da para arrastar por cima de um terminal.
  let espaco = false;
  const iniciarPan = (e) => {
    tela.classList.add("arrastando");
    const x0 = e.clientX, y0 = e.clientY, vx = vista.x, vy = vista.y;
    const mover = (ev) => { vista.x = vx + (ev.clientX - x0); vista.y = vy + (ev.clientY - y0); aplicarVista(); };
    const soltar = () => {
      tela.classList.remove("arrastando");
      document.removeEventListener("mousemove", mover);
      document.removeEventListener("mouseup", soltar);
    };
    document.addEventListener("mousemove", mover);
    document.addEventListener("mouseup", soltar);
  };
  tela.addEventListener("mousedown", (e) => {
    if (e.button === 1 || (espaco && e.button === 0)) {
      e.preventDefault(); e.stopPropagation();
      iniciarPan(e);
    }
  }, true);
  // Botao do meio: sem isto o Chromium/WebView2 ainda arma o "autoscroll".
  tela.addEventListener("auxclick", (e) => { if (e.button === 1) e.preventDefault(); });
  tela.addEventListener("mousedown", (e) => {
    if (e.button !== 0 || e.target.closest(".card")) return;
    // Clicar no fundo solta o foco de quem o tinha (terminal, campo da paleta):
    // os atalhos do workspace voltam a valer sem precisar "sair" do painel.
    if (document.activeElement && document.activeElement !== document.body) {
      try { document.activeElement.blur(); } catch (err) { /* nada */ }
    }
    iniciarPan(e);
  });
  // "Foco no canvas" = nada digitando (terminal, paleta, input).
  const teclaLivre = () => !document.activeElement || document.activeElement === document.body;
  window.addEventListener("keydown", (e) => {
    if (e.code !== "Space") return;
    if (teclaLivre()) { if (!e.repeat) { espaco = true; tela.classList.add("pan"); } e.preventDefault(); }
  });
  window.addEventListener("keyup", (e) => { if (e.code === "Space") { espaco = false; tela.classList.remove("pan"); } });
  window.addEventListener("blur", () => { espaco = false; tela.classList.remove("pan"); });

  tela.addEventListener("wheel", (e) => {
    // Modelo do n8n: roda = MOVER; Ctrl+roda (e o pinch do trackpad, que o
    // navegador entrega com ctrlKey) = zoom no cursor; Shift+roda = horizontal.
    // Roda DENTRO de um terminal rola o conteudo dele (o xterm precisa
    // do scrollback); num azulejo ou minimizado nao ha o que rolar: move.
    const card = e.target.closest(".card");
    const gestoZoom = e.ctrlKey || e.metaKey;
    if (card && !gestoZoom && !card.classList.contains("azulejo") && !card.classList.contains("minimizado")) {
      // Dentro do xterm, ele mesmo trata (scrollback ou roda para a TUI).
      if (e.target.closest(".xterm")) return;
      // Cabecalho, padding e alcas: a alca da direita ocupa os 7px da borda,
      // justamente onde fica a barra de rolagem nativa/da TUI. Em vez de o
      // evento morrer ali, manda a roda para o terminal do card.
      const c = cards.get(card.dataset.id);
      const xtermEl = c && c.painel && c.painel.xterm.element;
      if (xtermEl) {
        e.preventDefault();
        const r = xtermEl.getBoundingClientRect();
        xtermEl.dispatchEvent(new WheelEvent("wheel", {
          deltaX: e.deltaX, deltaY: e.deltaY, deltaMode: e.deltaMode,
          clientX: r.left + r.width / 2, clientY: r.top + r.height / 2,
          bubbles: true, cancelable: true, shiftKey: e.shiftKey, altKey: e.altKey,
        }));
      }
      return;
    }
    e.preventDefault();
    const esc = e.deltaMode === 1 ? 16 : e.deltaMode === 2 ? tela.clientHeight : 1;
    const dx = e.deltaX * esc, dy = e.deltaY * esc;
    if (gestoZoom) {
      // Notch de mouse (delta grande) = passo fixo; pinch (deltas pequenos) = proporcional.
      const f = Math.abs(dy) >= 40 ? (dy < 0 ? PASSO_RODA : 1 / PASSO_RODA) : Math.pow(2, -dy * 0.01);
      zoomPara(vista.zoom * f, e.clientX, e.clientY);
    } else if (e.shiftKey && !dx) {
      deslocar(-dy, 0);
    } else {
      deslocar(-dx, -dy);
    }
  }, { passive: false });

  addEventListener("keydown", (e) => {
    if (!$("#ajuda").hidden) {
      if (e.key === "Escape") { e.preventDefault(); fecharAjuda(); }
      return;
    }
    const naPaleta = $("#paleta").classList.contains("aberta");
    if (naPaleta) {
      if (e.target.matches(".cli-select") && e.key !== "Escape") return;
      if (e.key === "Escape") { e.preventDefault(); fecharPaleta(); }
      else if (e.key === "ArrowDown") { e.preventDefault(); moverSel(1); }
      else if (e.key === "ArrowUp") { e.preventDefault(); moverSel(-1); }
      else if (e.key === "Enter") { e.preventDefault(); escolher(e.shiftKey); }
      else if (e.key === "Tab") { e.preventDefault(); ciclarCli(); }
      return;
    }
    if (teclaLivre() && !e.ctrlKey && !e.altKey && !e.metaKey) {
      // Zoom pelo teclado, como no n8n — so com o foco no canvas: num terminal
      // "1" e "0" sao texto.
      if (e.key === "+" || e.key === "=") { e.preventDefault(); return zoomPara(vista.zoom * PASSO_BOTAO); }
      if (e.key === "-" || e.key === "_") { e.preventDefault(); return zoomPara(vista.zoom / PASSO_BOTAO); }
      if (e.key === "0") { e.preventDefault(); return zoomReset(); }
      if (e.key === "1") { e.preventDefault(); return visaoGeral(); }
      if (e.key === "Escape") {
        const m = [...cards.values()].find((c) => c.def.antes);
        if (m) { e.preventDefault(); return acao("max", m); }
      }
    }
    const k = e.key.toLowerCase();
    if (e.ctrlKey && !e.shiftKey && k === "p") { e.preventDefault(); abrirPaleta(); }
    else if (e.ctrlKey && e.shiftKey && k === "t") {
      e.preventDefault();
      const f = focado();
      if (f) abrirPainel(baseDe(f.def), f.def.shell, f.def.cmd);
      else abrirPaleta();
    } else if (e.ctrlKey && e.key === "0") { e.preventDefault(); visaoGeral(); }
    else if (e.ctrlKey && !e.altKey && !e.shiftKey && e.key === ".") { e.preventDefault(); irParaAguardando(); }
    else if (e.ctrlKey && e.altKey && e.key.startsWith("Arrow")) {
      const f = focado();
      if (f && !f.def.min && !f.def.fix) { e.preventDefault(); redimensionarPasso(f, e.key); }
    } else if (e.ctrlKey && !e.altKey && (e.key === "=" || e.key === "+")) {
      // Sempre preventDefault: o WebView2 vem com o zoom DE PAGINA ligado
      // (IsZoomControlEnabled) e Ctrl+= escalaria a janela inteira.
      e.preventDefault();
      const f = focado();
      if (f) mudarFonte(f, +1); else zoomPara(vista.zoom * PASSO_BOTAO);
    } else if (e.ctrlKey && !e.altKey && (e.key === "-" || e.key === "_")) {
      e.preventDefault();
      const f = focado();
      if (f) mudarFonte(f, -1); else zoomPara(vista.zoom / PASSO_BOTAO);
    }
  });

  $("#busca").addEventListener("input", (e) => pintarLista(e.target.value));
  $("#lista").addEventListener("click", (e) => {
    const it = e.target.closest(".item");
    if (!it) return;
    if (e.target.closest(".cli-select")) {
      if (sel !== +it.dataset.i) moverSel(+it.dataset.i - sel);
      return;
    }
    if (sel !== +it.dataset.i) moverSel(+it.dataset.i - sel);
    escolher(e.shiftKey);
  });
  $("#lista").addEventListener("change", (e) => {
    const i = +e.target.closest(".item").dataset.i;
    if (sel !== i) moverSel(i - sel);
    if (!e.target.matches(".cli-select")) return;
    const id = e.target.value;
    cliTemp = dados.clis.find((c) => c.id === id) || null;
    e.target.value = id;
    e.target.classList.add("temp");
    $("#busca").focus();
  });
  $("#paleta").addEventListener("mousedown", (e) => { if (e.target.id === "paleta") fecharPaleta(); });
  $("#ajuda").addEventListener("mousedown", (e) => { if (e.target.id === "ajuda" || e.target.closest(".fecharAjuda")) fecharAjuda(); });
  $("#btAjuda").onclick = abrirAjuda;

  $("#btAdd").onclick = abrirPaleta;
  $("#vazioAbrir").onclick = abrirPaleta;
  $("#vazioWeb").onclick = () => COMANDOS.find((c) => c.cmd === "/web").acao();
  $("#vazioRecentes").addEventListener("click", (e) => {
    const b = e.target.closest(".rec");
    const x = b && itens().find((i) => i.id === b.dataset.id);
    if (!x) return;
    const novo = abrirPainel(x);
    if (novo) centralizar(novo.terminal_id);
  });
  $("#contador").addEventListener("click", (e) => { if (e.target.closest('[data-a="aguardando"]')) irParaAguardando(); });
  $("#btGeral").onclick = visaoGeral;
  $("#btArrumar").onclick = arrumar;
  $("#btSair").onclick = () => armar($("#btSair"), "Confirmar? (encerra os terminais)", () => encerrarTudo(false));
  $("#sync").onclick = () => {
    if (syncInfo && syncInfo.pendente) armar($("#sync"), "clique de novo para receber", receberSync);
    else enviarSync();
  };
  $("#atualiza").onclick = () => armar($("#atualiza"),
    atualizaInfo && atualizaInfo.reinicia ? "de novo: encerra os terminais e atualiza" : "clique de novo para atualizar",
    atualizarCanvas);
  $("#servidor").onclick = () => {
    if (servidorInfo && servidorInfo.desatualizado) armar($("#servidor"), "clique de novo para reiniciar", () => encerrarTudo(true));
  };
  document.addEventListener("mousedown", (e) => {
    const m = $("#menuTam");
    if (m && !e.target.closest("#menuTam")) m.hidden = true;
  });
  $("#btMais").onclick = () => zoomPara(vista.zoom * PASSO_BOTAO);
  $("#btMenos").onclick = () => zoomPara(vista.zoom / PASSO_BOTAO);
  $("#btZoom100").onclick = zoomReset;
  $("#btRestaurar").onclick = () => { const m = [...cards.values()].find((c) => c.def.antes); if (m) acao("max", m); };
  $("#mini").addEventListener("mousedown", (e) => {
    e.preventDefault(); irNoMini(e);
    const mover = (ev) => irNoMini(ev);
    const soltar = () => { document.removeEventListener("mousemove", mover); document.removeEventListener("mouseup", soltar); };
    document.addEventListener("mousemove", mover); document.addEventListener("mouseup", soltar);
  });
  // Card novo, fechado, arrastado ou redimensionado: o minimapa acompanha.
  new MutationObserver(agendarMini).observe($("#mundoEd"), { childList: true, attributes: true, attributeFilter: ["style"], subtree: false });
  new MutationObserver(agendarMini).observe($("#mundoEd"), { attributes: true, attributeFilter: ["style"], subtree: true });
}

/* -------------------------------------------------------------- servidor */

/* O servidor e um DAEMON separado da janela (daemon.py): fechar a janela nao
   mata terminal nenhum. A barra mostra que ele vive e avisa se o codigo em
   disco mudou depois que ele subiu — com terminal vivo ninguem troca o daemon
   sozinho; e o usuario quem decide matar as sessoes para atualizar. */
let servidorInfo = null;

async function mostrarServidor() {
  const el = $("#servidor");
  if (!el) return;
  servidorInfo = await fetch(api("/api/daemon/info")).then((r) => r.json()).catch(() => null);
  if (!servidorInfo) { el.innerHTML = '<span class="dot"></span><span class="rot">Daemon sem resposta</span>'; el.className = "servidor erro"; el.title = "o daemon não respondeu"; return; }
  const i = servidorInfo;
  el.className = "servidor" + (i.desatualizado ? " velho" : "");
  el.innerHTML = '<span class="dot"></span><span class="rot">' + (i.desatualizado ? "Daemon com código antigo" : "Daemon") + "</span>";
  el.title = `Daemon vivo: fechar a janela não encerra nada · pid ${i.pid} · desde ${i.iniciado_em} · ${i.sessoes_vivas} terminal(is) vivo(s)`
    + (i.desatualizado ? " — o código mudou depois que o servidor subiu; clique para reiniciar (encerra os terminais)" : "");
}

/* Sync dos workspaces entre PCs (sync.py) e atualizacao do proprio canvas pelo GitHub.
   Tudo por textContent/title: nada vindo do servidor vira HTML. */
let syncInfo = null, atualizaInfo = null, avisouAtualizacao = false;

/* rede=false: ao abrir so mostra o botao, sem git; a rede (fetch) so depois de um clique. */
async function mostrarSync(rede = false) {
  const el = $("#sync");
  if (!el) return;
  syncInfo = await fetch(api("/api/sync?rede=" + (rede ? 1 : 0))).then((r) => r.json()).catch(() => null);
  const s = syncInfo;
  el.hidden = !(s && s.ligado);
  if (el.hidden) return;
  el.className = "servidor" + (s.pendente ? " velho" : s.erro ? " erro" : "");
  el.innerHTML = ic("cloud") + esc(s.pendente ? "mudou em outro PC" : s.erro ? "sync sem rede" : "sync");
  el.title = s.pendente
    ? `${s.de || "outro PC"} enviou ${s.quando || ""} — clique para receber (as abas daqui viram as de lá; terminal vivo fica)`
    : s.erro ? s.erro : "clique para enviar os workspaces ao GitHub (só envia quando você clica)";
}

async function enviarSync() {
  const r = await fetch(api("/api/sync/enviar"), { method: "POST" }).catch(() => null);
  const d = r ? await r.json().catch(() => ({})) : {};
  if (!r || !r.ok) toast("sync: " + (d.detail || "sem resposta"), true);
  else toast(d.enviado ? "workspaces enviados" : "workspaces já estavam em dia");
  mostrarSync(true);
}

async function receberSync() {
  semSalvar = true;
  clearTimeout(pendente);
  toast("recebendo os workspaces do outro PC… (projeto que falta é clonado; pode demorar)");
  const r = await fetch(api("/api/sync/receber"), { method: "POST" }).catch(() => null);
  const d = r ? await r.json().catch(() => ({})) : {};
  if (!r || !r.ok) { semSalvar = false; toast("sync: " + (d.detail || "sem resposta"), true); return; }
  const partes = ["recebido"];
  if ((d.clonados || []).length) partes.push(`${d.clonados.length} projeto(s) clonado(s)`);
  if ((d.faltando || []).length) partes.push(`${d.faltando.length} pasta(s) que não existem neste PC`);
  if ((d.erros || []).length) partes.push(`${d.erros.length} erro(s) ao clonar`);
  toast(partes.join(" · "), !!(d.erros || []).length);
  setTimeout(() => location.reload(), 1500);
}

async function mostrarAtualizacao() {
  const el = $("#atualiza");
  if (!el) return;
  atualizaInfo = await fetch(api("/api/atualizacao")).then((r) => r.json()).catch(() => null);
  const a = atualizaInfo;
  el.hidden = !(a && a.ok && a.atras);
  if (el.hidden) return;
  el.innerHTML = ic("download") + `atualizar canvas (<span class="num">${Number(a.atras) || 0}</span>)`;
  if (!avisouAtualizacao) {
    avisouAtualizacao = true;
    toast(`Versão nova do canvas disponível (${a.atras} mudança(s)) — clique em "⬆ atualizar canvas" na barra`, false, 15000);
  }
  el.title = (a.reinicia ? "versão nova no GitHub — reinicia o servidor: ENCERRA os terminais e abre outra aba"
                         : "versão nova no GitHub — só recarrega a página")
    + (a.sujo || a.frente ? " · este PC tem mudanças no código do canvas: atualize pelo git" : "");
}

async function atualizarCanvas() {
  toast("baixando a versão nova do canvas…");
  const r = await fetch(api("/api/atualizar"), { method: "POST" }).catch(() => null);
  const d = r ? await r.json().catch(() => ({})) : {};
  if (!r || !r.ok) { toast("atualizar: " + (d.detail || "sem resposta"), true); return; }
  if (d.nada) { toast("o canvas já está na versão mais nova"); return; }
  if (d.reinicia) toast("atualizado — reiniciando o servidor; o canvas abre numa aba nova", false);
  else { toast("atualizado — recarregando"); setTimeout(() => location.reload(), 800); }
}

/* Dois cliques para confirmar, sem dialogo modal: o WebView2 e o Playwright
   tratam confirm() de jeitos diferentes, e um modal trava a automacao. */
function armar(el, rotulo, acao) {
  // innerHTML: o botao pode ser so icone (Encerrar tudo); armado, ele mostra o texto da confirmacao.
  if (el.dataset.armado) { delete el.dataset.armado; el.innerHTML = el.dataset.original; acao(); return; }
  el.dataset.original = el.innerHTML; el.dataset.armado = "1"; el.textContent = rotulo;
  setTimeout(() => { if (el.dataset.armado) { delete el.dataset.armado; el.innerHTML = el.dataset.original; } }, 4000);
}

/* Parar o daemon = matar TODOS os terminais (as telas gravadas ficam: a
   proxima abertura volta como "sessao anterior" + claude --continue). Depois,
   a janela fecha (ou sobe um daemon novo e recarrega, se `reiniciar`). */
async function encerrarTudo(reiniciar = false) {
  const apiJanela = window.pywebview && window.pywebview.api;
  // REGRA (04-09-2026, ele: "tá bugando o sistema"): so PARA o servidor quem consegue
  // levantar outro. Antes a ordem era parar -> tentar reiniciar; quando a janela nao tinha a
  // API do pywebview (aba do navegador, painel embutido, API ainda nao injetada) o servidor
  // morria e nada subia — todos os terminais mortos e a tela inutil.
  if (reiniciar && !(apiJanela && apiJanela.reiniciar)) {
    toast("não consigo reiniciar por aqui — feche a janela e abra o app pelo atalho. Nada foi parado.", true);
    return false;
  }
  const r = await fetch(api("/api/daemon/parar"), { method: "POST" }).catch(() => null);
  if (!r || !r.ok) { toast("não consegui parar o servidor", true); return false; }
  if (reiniciar && apiJanela && apiJanela.reiniciar) {
    toast("reiniciando o servidor…");
    // A janela espera o daemon velho morrer, sobe outro e recarrega esta pagina
    // na URL nova. Se falhar, a pagina fica viva para avisar (o servidor ja parou).
    Promise.resolve(apiJanela.reiniciar())
      .then((ok) => { if (ok === false) toast("não consegui subir outro servidor — feche a janela e abra o app pelo atalho", true); })
      .catch((e) => toast("não consegui reiniciar o servidor: " + e, true));
  } else if (apiJanela && apiJanela.fechar) apiJanela.fechar();
  else toast(reiniciar ? "servidor parado — abra o app de novo" : "servidor parado");
  return true;
}

function esc(s) { return String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c])); }

/* --------------------------------------------------------------- eventos */

/* Canal servidor -> janela: a CLI `cw` (um agente num painel, um script) cria
   e fecha paineis pelo servidor, e a janela so REFLETE. Reconecta sozinho. */
function ligarEventos() {
  let ws;
  const abrir = () => {
    ws = new WebSocket(`ws://${location.host}/ws/eventos?t=${encodeURIComponent(TOKEN)}`);
    ws.onmessage = (ev) => {
      let m;
      try { m = JSON.parse(ev.data); } catch (e) { return; }
      if (m.area && m.area !== AREA) return;    // evento de OUTRA area
      if (m.t === "novo_painel" && m.def && !cards.has(m.def.terminal_id)) {
        zTopo = Math.max(zTopo, m.def.z || 0);
        criarCard(m.def);                   // o processo ja vive no servidor: o card reata nele
        atualizarContador();
        salvar();
        toast(`painel aberto pela CLI: ${m.def.project_name}`);
      } else if (m.t === "fechar_painel" && cards.has(m.id)) {
        fechar(m.id, { semEncerrar: true });
      } else if (m.t === "areas") {
        carregarAreas();
      }
    };
    ws.onclose = () => setTimeout(abrir, 3000);
    ws.onerror = () => { try { ws.close(); } catch (e) { /* nada */ } };
  };
  abrir();
}

/* ---------------------------------------------------------------- inicio */

async function iniciar() {
  // Sem `area=` na URL (a janela acabou de abrir): vai para a area ativa da ultima vez.
  if (!new URLSearchParams(location.search).get("area")) {
    try {
      const r = await fetch(api("/api/areas")).then((x) => x.json());
      if (r.ativa && r.ativa !== "principal") { location.replace(urlDaArea(r.ativa)); return; }
    } catch (e) { /* segue na principal */ }
  }
  carregarAreas();
  ligarTela();
  const [d, est] = await Promise.all([
    fetch(api("/api/dados")).then((r) => r.json()),
    fetch(api("/api/estado")).then((r) => r.json()),
  ]);
  dados = d;

  if (est.vista) vista = est.vista;
  // Migracao v1 -> v2 (02-09-2026): a fonte passou a ser em pixels DE TELA e
  // nao encolhe ao afastar o zoom. No v1 o valor era logico (fonte*zoom na
  // tela): "27 a 51%" eram 14px. O gravado vira o que ele VIA, arredondado,
  // com piso no padrao — 14 a 51% dava 7px, e 7px foi a reclamacao.
  if (!(est.versao >= 2)) {
    const zv = Math.min(1, (est.vista && est.vista.zoom) || 1);
    const migrar = (f) => Math.max(14, Math.round((f || 14) * zv));
    for (const def of est.paineis || []) if (def.fonte) def.fonte = migrar(def.fonte);
    if (est.padrao) est.padrao.fonteTerminal = migrar(est.padrao.fonteTerminal);
  }
  // So terminais: cards de editor/nota gravados por versoes antigas ficam de fora
  // (e saem do canvas.json no proximo salvar).
  est.paineis = (est.paineis || []).filter((def) => !def.tipo || def.tipo === "terminal" || def.tipo === "web");
  if (est.padrao && est.padrao.terminal) {
    const { editor, nota, fonteEditor, fonteNota, ...resto } = est.padrao;
    padrao = { ...padrao, ...resto };
  }
  // Tamanhos INFLADOS (acima do teto): voltam ao padrao do tipo — e o padrao
  // herdado tambem, senao o proximo painel nasce gigante de novo.
  for (const t of Object.keys(TAM_PADRAO)) {
    if (padrao[t] && (padrao[t].w > MAX_W || padrao[t].h > MAX_H)) padrao[t] = { ...TAM_PADRAO[t] };
  }
  for (const def of est.paineis || []) {
    if (def.w > MAX_W || def.h > MAX_H) {
      Object.assign(def, TAM_PADRAO.terminal);
      def.antes = null;
      INFLADOS++;
    }
  }
  if (!padrao.cliPorProjeto) padrao.cliPorProjeto = {};
  recentes = Array.isArray(est.recentes) ? est.recentes : [];
  // A celula do xterm e medida com a fonte do terminal: ela tem de estar carregada antes.
  await Promise.all(["400", "700"].map((p) => document.fonts.load(`${p} 14px "JetBrains Mono"`))).catch(() => {});
  await document.fonts.ready;
  aplicarVista();
  const vivos = new Set(est.vivos || []);
  for (const def of est.paineis || []) {
    zTopo = Math.max(zTopo, def.z || 0);
    // Restauracao apos queda/fechamento (nao ha processo vivo para reatar): o
    // cliente so AVISA (`restaurar`); quem decide como o claude volta e o
    // servidor (`--resume <session_id>` da conversa DESTE painel, ou `--continue`).
    const restaurar = !vivos.has(def.terminal_id);
    criarCard(def, restaurar ? { restaurar: true } : {});
  }
  atualizarContador();
  // Cards NATIVOS (janelas do Windows Terminal): o estado real vem do servidor, que
  // pergunta as janelas — uma vez agora (a janela pode ter sido aberta noutra aba) e
  // depois de tempo em tempo, sem ninguem clicando.
  mostrarServidor();
  mostrarSync();
  mostrarAtualizacao();
  ligarEventos();
  setInterval(() => { for (const c of cards.values()) if (c.el.dataset.esperaDesde) { pintarEspera(c.el); if (c.el.classList.contains("azulejo")) pintarAzulejo(c); } }, 30000);
  setInterval(carregarAreas, 15000);
  // Veio de outra aba pelo Ctrl+. : foca o card que espera assim que o estado do agente chegar.
  if (new URLSearchParams(location.search).get("foco") === "aguardando") {
    history.replaceState(null, "", urlDaArea(AREA));
    let n = 0;
    const tentar = () => { if (!focarAguardandoLocal() && ++n < 20) setTimeout(tentar, 300); };
    tentar();
  }
  if (INFLADOS) {
    toast(`${INFLADOS} painéis com tamanho inflado voltaram ao padrão e foram arrumados`);
    arrumar();
  }
  // O codigo em disco pode mudar com a janela aberta (o daemon nao morre mais
  // com ela): o badge "codigo antigo" tem de aparecer sem recarregar a pagina.
  setInterval(mostrarServidor, 30000);
  // Atualizacao: o servidor so consulta o GitHub 1x por dia; de hora em hora a tela le a resposta guardada.
  setInterval(mostrarAtualizacao, 3600000);
  if (!(est.paineis || []).length) abrirPaleta();
}

// Porta de diagnostico para os testes. Com o renderer WebGL o texto do
// terminal NAO existe no DOM (vai para uma textura), entao "o painel voltou
// com conteudo?" nao se responde por innerText — so pelo buffer do xterm.
window.__ws = {
  cards, vista: () => vista, dados: () => dados,
  aplicarGeometria,
  textoDe(i) {
    const c = [...cards.values()][i];
    if (!c || !c.painel) return "";
    const b = c.painel.xterm.buffer.active;
    let s = "";
    for (let y = 0; y < b.length; y++) s += b.getLine(y)?.translateToString(true) || "";
    return s.trim();
  },
  padrao: () => padrao, arrumar, aplicarPreset, mudarFonte, redimensionarPasso, centralizar, aplicarVista,
  recentes: () => recentes, cliPara, filtrados: () => filtrados, abrirPainel, comandoSemWorktree,
  servidor: () => servidorInfo, encerrarTudo, comandos: () => COMANDOS, abrirAjuda, fecharAjuda,
  focarZoom, zoomPara, zoomReset, deslocar, visaoGeral, pintarMini, mini: () => MINI, MAX_W, MAX_H, inflados: () => INFLADOS, LIMIAR_AZULEJO, ZOOM_MIN, AZULEJO_LARG, AZULEJO_ALT,
  menuTamanhos, presetsPersonalizados, aplicarEmTodos,
  focar,
};

iniciar();
