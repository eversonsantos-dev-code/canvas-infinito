/* term.js — um terminal dentro de um card do canvas.
 *
 * Cuida de tres coisas que o canvas nao deve nem saber que existem:
 *   1. medir quantas colunas/linhas cabem SEM o zoom do canvas atrapalhar;
 *   2. dividir os poucos contextos WebGL disponiveis entre muitos paineis;
 *   3. traduzir "o que esta acontecendo no PTY" para um status de cabecalho.
 */

/* ---------------------------------------------------------------- medicao */

// O FitAddon mede o container com getBoundingClientRect, e o card vive dentro
// de um `transform: scale(z)`. Com zoom 0.5 ele enxergaria metade da largura e
// pediria metade das colunas — a TUI redesenharia quebrada a cada zoom.
// Por isso a celula e medida UMA vez, fora do transform, e as colunas saem de
// conta: tamanho logico do card / tamanho da celula.
// Fonte e tema do terminal: design system (ui/ds/design-terminal.js, carregado antes deste modulo).
const TEMA = window.ORCHESTRA_TERMINAL;
const FONTE = TEMA.options.fontFamily;
const ALTURA_LINHA = TEMA.options.lineHeight;
const CORPO = 14;   // padrao; o Windows Terminal usa 12pt = 16px, 13 era pequeno demais

// Uma medicao por tamanho de fonte (a fonte e ajustavel por painel, Ctrl+= / Ctrl+-).
const CELULAS = new Map();
function celula(tam) {
  if (!CELULAS.has(tam)) {
    const s = document.createElement("span");
    s.style.cssText = `position:absolute;visibility:hidden;white-space:pre;
                       font:${tam}px ${FONTE};line-height:normal`;
    s.textContent = "W".repeat(100);
    document.body.appendChild(s);
    const r = s.getBoundingClientRect();
    CELULAS.set(tam, { w: r.width / 100, h: r.height * ALTURA_LINHA });
    s.remove();
  }
  return CELULAS.get(tam);
}

export const FONTE_MIN = 8, FONTE_MAX = 28;

export function gradeDe(larguraLogica, alturaLogica, tam = CORPO) {
  const c = celula(tam);
  return {
    cols: Math.max(20, Math.floor((larguraLogica - 14) / c.w)),
    rows: Math.max(5, Math.floor((alturaLogica - 10) / c.h)),
  };
}

/* ------------------------------------------------------------------ webgl */

// O navegador limita quantos contextos WebGL existem ao mesmo tempo (na pratica
// ~16). Um canvas com 20 paineis estouraria e derrubaria os primeiros. Entao os
// contextos sao emprestados por foco: quem foi usado por ultimo fica com o
// renderer rapido, o resto cai no DOM — mais lento, mas ninguem perde a tela.
const LIMITE_WEBGL = 8;
const comWebgl = [];   // ids, do menos ao mais recentemente focado

function pedirWebgl(term) {
  if (comWebgl.length >= LIMITE_WEBGL) {
    const vitima = comWebgl.shift();
    vitima.soltarWebgl();
  }
  try {
    const addon = new WebglAddon.WebglAddon();
    addon.onContextLoss(() => term.soltarWebgl());
    term.xterm.loadAddon(addon);
    term.webgl = addon;
    comWebgl.push(term);
    return true;
  } catch (e) {
    return false;
  }
}

/* ---------------------------------------------------------------- atalhos */

// Teclas que pertencem ao WORKSPACE, nao ao terminal. Sem isto, o xterm engole
// Ctrl+P (manda 0x10 para o shell e chama preventDefault) e o atalho de
// localizar projeto so funciona enquanto nenhum painel tem o foco — ou seja,
// quase nunca. `attachCustomKeyEventHandler` devolvendo false faz o xterm
// ignorar a tecla e deixar o evento seguir para o handler global.
export function ehAtalhoDoWorkspace(ev) {
  if (ev.type !== "keydown" || !ev.ctrlKey) return false;
  const k = (ev.key || "").toLowerCase();
  // Ctrl+Alt+setas redimensiona o painel; Ctrl+= / Ctrl+- muda a fonte dele.
  if (ev.altKey) return (ev.key || "").startsWith("Arrow");
  if (["=", "+", "-", "_"].includes(ev.key)) return true;
  if (ev.shiftKey) return k === "t" || k === "p";
  // Ctrl+. vai ao proximo terminal que espera voce (canvas.js).
  return k === "p" || k === "0" || k === ".";
}

/* --------------------------------------------------------------- terminal */

// Qual CLI roda no painel, para escolher o atalho de colar IMAGEM: o OpenCode le
// o clipboard do sistema no Ctrl+V; o Claude Code no Windows usa Alt+V. Vem do
// def (harness/cli/cmd) e, num painel de shell puro, do titulo OSC do proprio
// CLI ("OpenCode"/"Claude Code") quando ele arranca depois.
function cliDoPainel(opts) {
  // O executavel do comando (1o token) e a verdade; os campos harness/cli sao o
  // rotulo escolhido na paleta. Assim um card com cmd "opencode" e cli velha
  // "claude" nao se passa por Claude (e vice-versa).
  const exe = ((opts.cmd || "").trim().split(/\s+/)[0] || "").toLowerCase();
  if (/\bopencode\b/.test(exe)) return "opencode";
  if (/\bclaude\b/.test(exe)) return "claude";
  const dito = `${opts.harness || ""} ${opts.cli || ""}`.toLowerCase();
  if (/\bopencode\b/.test(dito)) return "opencode";
  if (/\bclaude\b/.test(dito)) return "claude";
  return "";
}

function cliPeloTitulo(titulo) {
  const t = (titulo || "").trim().toLowerCase();
  if (t === "opencode") return "opencode";
  if (t === "claude" || t === "claude code" || t.startsWith("✳ claude code")) return "claude";
  return "";
}

export class Painel {
  /* opts: {id, nome, caminho, shell, cli, cmd, host, token, aoStatus} */
  constructor(elemento, opts) {
    this.el = elemento;
    this.o = opts;
    this.webgl = null;
    this.status = "conectando";
    this.ultimaSaida = 0;
    this.saidaCode = null;
    this.cli = cliDoPainel(opts);
    // Def antigo/abertura com CLI diferente do comando (ex.: cli "claude" e
    // cmd "opencode"): normaliza ja na criacao, para o reinicio nao voltar o outro.
    if (this.cli && this.cli !== String(opts.cli || "").toLowerCase() && this.o.aoCli) {
      this.o.aoCli(this.cli);
    }
    this.fonte = Math.min(FONTE_MAX, Math.max(FONTE_MIN, opts.fonte || CORPO));

    this.xterm = new Terminal({
      ...TEMA.options,
      fontSize: this.fonte,
      allowProposedApi: true,
      // Sem a marca de colagem protegida (ESC[200~): um programa que nao a trata
      // (shell antigo, sessao ssh/tmux) imprimia `^[[200~` no texto colado.
      ignoreBracketedPasteMode: true,
      scrollback: 10000,
      theme: TEMA.dark,
    });
    this.xterm.open(this.el);
    // Cursor piscando so no terminal focado (com 15 terminais, 15 cursores piscando cansam).
    this.el.addEventListener("focusin", () => { this.xterm.options.cursorBlink = true; });
    this.el.addEventListener("focusout", () => { this.xterm.options.cursorBlink = false; });
    pedirWebgl(this);

    // Copiar/colar padrao:
    //  - selecionar com o mouse ja copia;
    //  - Ctrl+C com selecao (ou Ctrl+Shift+C) copia; SEM selecao continua sendo ^C;
    //  - colar e o paste nativo do navegador (Ctrl+V, Ctrl+Shift+V, Shift+Insert,
    //    botao direito): o handler devolve false para o xterm nao mandar ^V ao PTY.
    this.xterm.onSelectionChange(() => {
      if (!this.xterm.getSelection()) return;
      clearTimeout(this._copiaPendente);
      // Uma copia quando a mao PARA, nao uma por movimento do arrasto.
      this._copiaPendente = setTimeout(() => this.copiar(this.xterm.getSelection()), 120);
    });
    this.xterm.attachCustomKeyEventHandler((ev) => {
      if (ehAtalhoDoWorkspace(ev)) return false;
      if (ev.type !== "keydown") return true;
      const k = (ev.key || "").toLowerCase();
      if (ev.ctrlKey && !ev.altKey && k === "c" && (ev.shiftKey || this.xterm.hasSelection())) {
        this.copiar(this.xterm.getSelection());
        this.xterm.clearSelection();
        ev.preventDefault();
        return false;
      }
      if ((ev.ctrlKey && !ev.altKey && k === "v") || (ev.shiftKey && !ev.ctrlKey && ev.key === "Insert")) {
        return false;
      }
      if (ev.altKey && !ev.ctrlKey && !ev.shiftKey && !ev.metaKey
          && (ev.key === "ArrowLeft" || ev.key === "ArrowRight")) {
        // Fora do Mac o xterm troca Alt+seta por Ctrl+seta (ESC[1;5D): o tmux
        // recebia C-Left e o `bind -n M-Left` nunca disparava. Manda o que um
        // terminal nativo manda (ESC[1;3D / ESC[1;3C); o preventDefault ainda
        // barra o Alt+seta do navegador (voltar/avancar pagina).
        ev.preventDefault();
        if (!this.mudo) this.enviar({ t: "in", d: "\x1b[1;3" + (ev.key === "ArrowLeft" ? "D" : "C") });
        return false;
      }
      return true;
    });
    // `mudo`: durante o repaint de um processo REATADO (daemon vivo, janela
    // reaberta) o xterm responde as consultas gravadas no historico (ESC[c,
    // ESC[6n) pelo onData — e a resposta iria para o shell/TUI vivo como texto
    // digitado ("[?1;2c" no prompt). Enquanto o bloco e escrito, nada sai.
    this.mudo = false;
    this.xterm.onData((d) => { if (!this.mudo) this.enviar({ t: "in", d }); });
    // Titulo do terminal (OSC 0/2): sem hook/plugin, e por ele que o servidor
    // infere o estado (✳ ocioso, spinner trabalhando, ✋ esperando).
    this.xterm.onTitleChange((titulo) => {
      const detectado = cliPeloTitulo(titulo);
      if (detectado) {
        const anterior = this.cli;
        this.cli = detectado;
        // O card passa a lembrar o CLI que esta rodando de verdade (se o usuario
        // saiu do Claude e abriu o OpenCode, o reinicio nao pode voltar o Claude).
        if (detectado !== anterior && this.o.aoCli) this.o.aoCli(detectado);
      }
      this.enviar({ t: "titulo", d: titulo });
    });
    // O banner de "sessao anterior" some na primeira TECLA de verdade. Nao no
    // onData: o xterm tambem emite por la as respostas as consultas do shell
    // novo (ESC[c do PowerShell), e o banner sumia antes de ele ler.
    this.xterm.textarea.addEventListener("keydown", () => { if (this._aviso) this.esconderAviso(); });
    // Print no clipboard: o paste do navegador so leva texto, entao imagem sumia.
    // Manda o atalho do CLI que esta no painel: Alt+V (Claude Code no Windows,
    // que le o clipboard do sistema sozinho) ou Ctrl+V (OpenCode, idem). O PTY
    // roda na mesma maquina, entao o CLI enxerga o clipboard.
    // Copiar no ShareX/print do Windows pode trazer o CAMINHO do arquivo junto
    // (text/plain): havendo imagem no clipboard, o atalho de imagem vale mesmo
    // assim; sem imagem, o paste normal do xterm leva o texto.
    this.xterm.textarea.addEventListener("paste", (ev) => {
      const cd = ev.clipboardData;
      if (!cd) return;
      if (![...cd.items].some((it) => it.type.startsWith("image/"))) return;
      // Terminal comum (sem CLI de agente): o paste normal leva o texto/caminho
      // que o monitor de prints deixa junto da imagem. So um CLI que sabe colar
      // imagem (OpenCode/Claude) recebe o atalho; senao o caminho se perderia.
      if (!this.cli) return;
      ev.preventDefault();
      ev.stopImmediatePropagation();
      const tecla = this.cli === "opencode" ? "\x16" : "\x1bv";
      if (!this.mudo) this.enviar({ t: "in", d: tecla });
    }, true);
    this.conectar();
    this.relogio = setInterval(() => this.recalcularStatus(), 500);
  }

  get renderer() { return this.webgl ? "WEBGL" : "DOM"; }

  /* ------------------------------------------------------------ clipboard */

  copiar(texto) {
    if (!texto) return;
    clearTimeout(this._copiaPendente);
    const porExecCommand = () => {
      // Sem permissao de clipboard na pagina: textarea + execCommand (com gesto).
      const ta = document.createElement("textarea");
      ta.value = texto;
      ta.style.cssText = "position:fixed;top:-1000px;left:-1000px;opacity:0";
      document.body.appendChild(ta);
      ta.select();
      let ok = false;
      try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
      ta.remove();
      this.xterm.focus();
      return ok ? Promise.resolve() : Promise.reject(new Error("execCommand"));
    };
    const viaApi = navigator.clipboard && navigator.clipboard.writeText
      ? navigator.clipboard.writeText(texto) : Promise.reject(new Error("sem API"));
    viaApi.catch(porExecCommand).catch(() => {
      if (this.o.aoAviso) this.o.aoAviso("nao consegui copiar");
    });
  }

  soltarWebgl() {
    if (!this.webgl) return;
    try { this.webgl.dispose(); } catch (e) { /* ja foi */ }
    this.webgl = null;
    const i = comWebgl.indexOf(this);
    if (i >= 0) comWebgl.splice(i, 1);
  }

  aoFocar() {
    // Quem volta ao foco recupera o renderer rapido, tirando de quem esta
    // parado ha mais tempo.
    if (!this.webgl) pedirWebgl(this);
    else {
      const i = comWebgl.indexOf(this);
      if (i >= 0) { comWebgl.splice(i, 1); comWebgl.push(this); }
    }
    this.xterm.focus();
  }

  /* ------------------------------------------------------------- conexao */

  conectar() {
    const o = this.o;
    const p = new URLSearchParams({
      t: o.token, id: o.id, cwd: o.caminho || "", shell: o.shell || "powershell",
      cmd: o.cmd || "", host: o.host || "", cd: o.cd || "", tmux: o.tmux || "",
      restaurar: o.restaurar ? 1 : 0, harness: o.harness || "",
      cols: this.xterm.cols, rows: this.xterm.rows,
      area: new URLSearchParams(location.search).get("area") || "principal",
    });
    this.ws = new WebSocket(`ws://${location.host}/ws/pty?${p}`);

    this.ws.onopen = () => {
      this.mudarStatus("rodando");
      // O primeiro ajustar() roda ANTES de o socket abrir e o resize dele se
      // perdia: o PTY ficava em 80x24 com o xterm em 73x21 ate o primeiro zoom
      // ou redimensionamento — o shell quebrava linha em 80 colunas dentro de
      // um terminal de 73. A grade atual vai assim que o socket abre.
      this.enviar({ t: "resize", cols: this.xterm.cols, rows: this.xterm.rows });
    };
    this.ws.onerror = () => this.mudarStatus("erro");
    this.ws.onclose = () => {
      if (this.status !== "offline" && this.status !== "erro") {
        this.mudarStatus("offline");
      }
    };
    this.ws.onmessage = (ev) => {
      const m = JSON.parse(ev.data);
      if (m.t === "out") {
        this.ultimaSaida = performance.now();
        this.xterm.write(m.d);
        if (this.status !== "processando" && !this.agenteAtivo()) this.mudarStatus("processando");
      } else if (m.t === "agente") {
        this.receberAgente(m.d);
      } else if (m.t === "repintar") {
        this.repintar(m.d);
      } else if (m.t === "anterior") {
        this.mostrarAnterior(m);
      } else if (m.t === "pronto") {
        this.reatou = m.reatou;
        this.mudarStatus("rodando");
      } else if (m.t === "fim") {
        this.saidaCode = m.d;
        this.agente = null;
        this.mudarStatus(m.d ? "erro" : "offline");
      } else if (m.t === "erro") {
        this.xterm.write(`\r\n\x1b[31m${m.d}\x1b[0m\r\n`);
        this.mudarStatus("erro");
      }
    };
  }

  enviar(msg) {
    if (this.ws && this.ws.readyState === WebSocket.OPEN) {
      this.ws.send(JSON.stringify(msg));
    }
  }

  /* Reatou num processo VIVO (o daemon sobreviveu a janela): zera o xterm e
     repinta o que passou (modos privados em vigor + historico) com a entrada
     MUDA — o callback do write dispara depois de o parser consumir o bloco, e
     e durante o parse que o xterm responderia as consultas gravadas. */
  repintar(bruto) {
    this.xterm.reset();
    if (!bruto) return;
    this.mudo = true;
    this.xterm.write(bruto, () => { this.mudo = false; });
  }

  /* Houve uma sessao anterior (queda/fechamento do app): UMA linha em cinza,
     e so. A tela gravada vem em `m.d` mas NAO e despejada aqui: despejada crua
     o xterm respondia a consulta ESC[c dela para o shell novo ("[?1;2c" no
     prompt) e a TUI deixava blocos e cursor espalhado; convertida em texto
     limpo, ainda era uma tela inteira do claude "morto" em cima do prompt —
     para ele, a mesma bagunca ("toda vez que entro, bagunca tudo",
     02-09-2026). O que traz a sessao de volta e o `claude --continue`, que o
     servidor ja poe no comando quando a tela gravada mostrava o claude. */
  mostrarAnterior(m) {
    // "--resume 1ae17f4c…": o id inteiro (36 chars) nao cabe num card estreito.
    const flags = (m.retomando || "").replace(/^claude\s+/, "").replace(/([0-9a-f]{8})[0-9a-f-]{20,}/i, "$1…");
    const retomando = m.retomando ? ` · o claude volta com ${flags}` : "";
    // BANNER no card, NUNCA uma linha escrita no buffer do xterm: qualquer
    // linha que o ConPTY nao produziu desloca a tela do xterm em relacao a
    // dele, e o PSReadLine/as TUIs posicionam por coordenada ABSOLUTA — o que
    // ele digitava aparecia uma linha ACIMA do prompt (02-09-2026 17:00).
    this.esconderAviso();
    const av = document.createElement("div");
    av.className = "aviso-anterior";
    av.textContent = `sessão anterior encerrada · gravada em ${m.quando}${retomando}`;
    av.title = "Esta é uma sessão nova: o processo anterior morreu com a queda ou o encerramento. Clique para fechar.";
    av.addEventListener("mousedown", (e) => { e.stopPropagation(); this.esconderAviso(); });
    this.el.appendChild(av);
    this._aviso = av;
    this._avisoTimer = setTimeout(() => this.esconderAviso(), 60000);
  }

  esconderAviso() {
    if (this._aviso) { this._aviso.remove(); this._aviso = null; }
    clearTimeout(this._avisoTimer);
  }

  /* -------------------------------------------------------------- status */

  // Dois modos de status. Sem hook: nao ha como perguntar ao shell "voce esta
  // ocupado?", o que da pra medir e ATIVIDADE DE SAIDA — "processando" = cuspiu
  // texto agora ha pouco. Com o claude rodando dentro, os HOOKS do Claude Code
  // (hook_status.py -> daemon -> mensagem `agente`) dizem a verdade:
  // trabalhando (e em que ferramenta), aguardando VOCE, pronto (resposta
  // entregue). Enquanto ha estado de agente valido, a heuristica fica calada.
  recalcularStatus() {
    if (this.status === "offline" || this.status === "erro") return;
    if (this.agente && !this.agenteAtivo()) {
      // Ficou velho (o claude morreu sem SessionEnd): volta para a heuristica.
      this.agente = null;
      this.mudarStatus("rodando", true);
      return;
    }
    if (this.agenteAtivo()) return;
    if (this.status === "processando" &&
        performance.now() - this.ultimaSaida > 1200) {
      this.mudarStatus("rodando");
    }
  }

  /* Estado de agente que ainda vale: "trabalhando"/"aguardando" envelhecem em 15
     min sem hook novo (claude morto na marra); "pronto" vale ate o SessionEnd. */
  agenteAtivo() {
    const a = this.agente;
    if (!a || a.estado === "encerrado") return false;
    if (a.estado === "ocioso") return true;
    return performance.now() - this.agenteEm < 15 * 60 * 1000;
  }

  receberAgente(a) {
    if (!a || a.estado === "encerrado") {
      this.agente = null;
      this.mudarStatus(performance.now() - this.ultimaSaida < 1200 ? "processando" : "rodando", true);
      return;
    }
    this.agente = a;
    this.agenteEm = performance.now();
    const mapa = { trabalhando: "trabalhando", aguardando: "aguardando", ocioso: "pronto" };
    // `forcar`: a ferramenta muda com o status parado em "trabalhando".
    this.mudarStatus(mapa[a.estado] || "rodando", true);
  }

  mudarStatus(s, forcar = false) {
    if (this.status === s && !forcar) return;
    this.status = s;
    if (this.o.aoStatus) this.o.aoStatus(s, this);
  }

  /* ------------------------------------------------------------ tamanho */

  /* `larguraReal`/`alturaReal` em PIXELS DE TELA do corpo do terminal e `z` o
     zoom do canvas. A fonte na tela e `fonte` px DE VERDADE e nunca encolhe ao
     afastar o zoom (so cresce acima de 100%): afastar da menos colunas e
     linhas, nao letra menor. Era o contrario — e ele lutava contra o modelo,
     subindo a fonte para 27 para ler 14px a 51%. A grade sai da celula REAL
     dessa fonte; o PTY so recebe resize se cols/rows mudarem. */
  ajustar(larguraReal, alturaReal, z = 1) {
    this.ultimoTam = [larguraReal, alturaReal, z];
    const fontePx = Math.round(this.fonte * Math.max(z, 1));
    if (this.xterm.options.fontSize !== fontePx) {
      this.xterm.options.fontSize = fontePx;
      // A celula real da fonte nova so existe depois do proximo quadro: recalcula com ela.
      requestAnimationFrame(() => this.ultimoTam && this.ajustar(...this.ultimoTam));
    }
    const g = gradeDe(larguraReal, alturaReal, fontePx);
    // A celula que o xterm DESENHA (arredondada para o pixel da tela: Cascadia, escala 125%...) pode
    // ser maior que a medida no <span>; com a medida menor a ultima linha saia cortada no rodape.
    const real = this.xterm._core && this.xterm._core._renderService
      && this.xterm._core._renderService.dimensions.css.cell;
    if (real && real.height) {
      g.rows = Math.max(5, Math.min(g.rows, Math.floor((alturaReal - 10) / real.height)));
      g.cols = Math.max(20, Math.min(g.cols, Math.floor((larguraReal - 14) / real.width)));
    }
    if (g.cols === this.xterm.cols && g.rows === this.xterm.rows) return g;
    this.xterm.resize(g.cols, g.rows);
    this.enviar({ t: "resize", cols: g.cols, rows: g.rows });
    return g;
  }

  /* Fonte do painel (Ctrl+= / Ctrl+-), em px DE TELA (zoom acima de 100% amplia).
     Recalcula a grade: fonte maior = menos colunas no mesmo card, e o PTY precisa saber. */
  mudarFonte(delta) {
    this.fonte = Math.min(FONTE_MAX, Math.max(FONTE_MIN, this.fonte + delta));
    if (this.ultimoTam) this.ajustar(...this.ultimoTam);
    return this.fonte;
  }

  /* Fonte que esta de fato na tela agora (para o menu de tamanhos). */
  get fonteNaTela() { return this.xterm.options.fontSize; }

  destruir() {
    clearInterval(this.relogio);
    this.soltarWebgl();
    try { this.ws.close(); } catch (e) { /* ja fechou */ }
    try { this.xterm.dispose(); } catch (e) { /* ja foi */ }
  }
}
