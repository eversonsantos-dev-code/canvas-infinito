/* explorer.js — a lateral de arquivos (SO navegar): os projetos locais e os servidores/projetos remotos que
 * estao abertos no canvas, na mesma arvore, carregada sob demanda por /api/fs/listar.
 *
 * Nao ha editor: clicar num arquivo copia o caminho; duplo clique tambem INSERE o caminho no terminal focado
 * (para usar num comando ou no claude). Pasta so expande. Botao direito: "Copiar caminho" e "Abrir terminal
 * aqui". O campo de cima busca na arvore inteira (/api/fs/buscar), por nome ou por conteudo.
 */

const $ = (s, r = document) => r.querySelector(s);

function humano(n) {
  n = +n || 0;
  for (const u of ["B", "KB", "MB", "GB"]) {
    if (n < 1024 || u === "GB") return (u === "B" ? n : n.toFixed(1)) + " " + u;
    n /= 1024;
  }
}
function data(ts) {
  if (!ts) return "";
  const d = new Date(ts * 1000);
  const p = (x) => String(x).padStart(2, "0");
  return `${p(d.getDate())}-${p(d.getMonth() + 1)}-${d.getFullYear()} ${p(d.getHours())}:${p(d.getMinutes())}`;
}
function esc(s) { return String(s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/"/g, "&quot;"); }

/* Caminho pronto para colar num shell: com espaco (ou outro caractere especial) vai entre aspas simples. */
export function citarCaminho(p) {
  // Caractere de controle (ESC, Ctrl+C, quebra de linha...) no nome do arquivo executaria comando no shell: vira "?".
  p = String(p || "").replace(/[\x00-\x1f\x7f]/g, "?");
  return /^[\w@%+=:,./~-]+$/.test(p) ? p : `'${p.replace(/'/g, "'\\''")}'`;
}

/* Pasta acima de um caminho absoluto do servidor ("/" para quem ja esta na raiz). */
export function paiDe(p) {
  const s = String(p || "").replace(/\/+$/, "");
  const i = s.lastIndexOf("/");
  return i <= 0 ? "/" : s.slice(0, i);
}

export class Explorer {
  /* opts: {token, aoArquivo(no, caminhoAbsoluto, duplo), aoTerminalAqui(no, pastaAbsoluta),
            aoCopiar(caminhoAbsoluto), aoErro(msg)}
     Raiz (definirRaizes): {chave, raiz, nome, sub, origem: "local"|"servidor", base, inicial}
       raiz    = id que vai para /api/fs ("p:<pasta>" ou "h:<host>")
       base    = pasta absoluta do projeto local (os caminhos locais voltam relativos a ela)
       inicial = pasta onde a arvore do servidor comeca ("" = remote_path ou home) */
  constructor(el, opts) {
    this.el = el;
    this.o = opts;
    this.raizes = [];
    this.filtro = "";
    this.porUid = new Map();        // uid -> no (a chave nao pode ser o caminho: tem espaco)
    this.uidSeq = 0;
    /* `seq`: a resposta de uma VPS pode chegar DEPOIS da seguinte; sem o numero de ordem o resultado velho
       pintava por cima do novo. */
    this.busca = { termo: "", modo: "nome", escopo: "", seq: 0, itens: null,
                   carregando: false, erro: "", truncado: false, segredos: 0 };
    this.el.innerHTML = `
      <div class="exp-topo">
        <input class="exp-busca" placeholder="buscar arquivos…" autocomplete="off"
               title="2 letras ou mais buscam na árvore inteira, não só no que está aberto. Esc limpa.">
        <button class="exp-fechar" title="Fechar (Ctrl+B)">×</button>
      </div>
      <div class="exp-modos">
        <select class="exp-escopo" title="onde buscar"></select>
        <button class="exp-modo ativo" data-m="nome" title="procura no NOME do arquivo e no caminho">nome</button>
        <button class="exp-modo" data-m="conteudo" title="procura DENTRO dos arquivos">conteúdo</button>
      </div>
      <div class="exp-dica">clique copia o caminho · duplo clique cola no terminal focado</div>
      <div class="exp-arvore"></div>
      <div class="exp-menu" hidden></div>`;
    this._ligar();
    this.pintar();
  }

  /* ---------------------------------------------------------- estrutura */

  _registrar(no) { no.uid = ++this.uidSeq; this.porUid.set(no.uid, no); return no; }

  /* As raizes seguem os cards abertos: quem ja estava na arvore mantem o que estava expandido. */
  definirRaizes(lista) {
    const antes = new Map(this.raizes.map((r) => [r.chave, r]));
    const novas = [];
    for (const x of lista) {
      const velho = antes.get(x.chave);
      if (velho) { antes.delete(x.chave); novas.push(velho); continue; }
      novas.push(this._registrar({
        chave: x.chave, raiz: x.raiz, tipo: "d", topo: true, origem: x.origem,
        nome: x.nome, sub: x.sub || "", base: x.base || "",
        caminho: x.inicial || "", aberto: false, carregado: false, filhos: [],
      }));
    }
    for (const r of antes.values()) this._esquecer(r);
    this.raizes = novas;
    this._escopos();
    this.pintar();
  }

  _esquecer(no) {
    this.porUid.delete(no.uid);
    for (const f of no.filhos) this._esquecer(f);
  }

  _escopos() {
    const s = $(".exp-escopo", this.el);
    const atual = this.busca.escopo;
    s.innerHTML = this.raizes.map((r) =>
      `<option value="${esc(r.chave)}">${r.origem === "servidor" ? "☁ " : ""}${esc(r.nome)}</option>`).join("");
    const vale = this.raizes.some((r) => r.chave === atual);
    this.busca.escopo = vale ? atual : ((this.raizes.find((r) => r.aberto) || this.raizes[0] || {}).chave || "");
    s.value = this.busca.escopo;
  }

  _url(rota, params) {
    return `${rota}?${new URLSearchParams({ ...params, t: this.o.token })}`;
  }

  _topoDe(no) {
    let n = no;
    while (n && !n.topo) n = n.pai;
    return n;
  }

  /* Caminho absoluto de um no (ou de um achado da busca, relativo a raiz local). */
  absoluto(topo, caminho) {
    if (topo.origem === "servidor") return caminho || topo.caminho || "";
    const base = (topo.base || "").replace(/\/+$/, "");
    return caminho ? `${base}/${String(caminho).replace(/^\/+/, "")}` : base;
  }

  async carregar(no) {
    no.carregando = true;
    no.erro = null;
    // Servidor demora (2-9s na primeira conexao): mostrar os segundos passando, nao so um icone.
    const t0 = Date.now();
    no.segundos = 0;
    const relogio = setInterval(() => { no.segundos = Math.round((Date.now() - t0) / 1000); this.pintar(); }, 1000);
    this.pintar();
    let r, d;
    try {
      r = await fetch(this._url("/api/fs/listar", { raiz: no.raiz, caminho: no.caminho }));
      d = await r.json();
    } catch (e) {
      r = { ok: false }; d = { detail: "sem resposta do app" };
    }
    clearInterval(relogio);
    no.carregando = false;
    if (!r.ok) {
      no.erro = d.detail || "erro";
      no.aberto = false;
      this.pintar();
      if (this.o.aoErro) this.o.aoErro(`${no.nome}: ${no.erro}`);
      return;
    }
    // O servidor normaliza a raiz ("" e "~" viram "/home/x"): os filhos nascem com caminho absoluto.
    if (no.topo && d.caminho && no.origem === "servidor") no.caminho = d.caminho;
    for (const f of no.filhos) this._esquecer(f);
    no.filhos = (d.itens || []).map((i) => this._registrar({
      raiz: no.raiz, origem: no.origem, tipo: i.tipo, nome: i.nome, pai: no,
      tam: i.tam, mod: i.mod, segredo: i.segredo,
      caminho: this._junta(no, i.nome), aberto: false, carregado: false, filhos: [],
    }));
    no.carregado = true;
    this.pintar();
  }

  _junta(pai, nome) {
    if (!pai.caminho) return nome;
    return pai.caminho.replace(/\/+$/, "") + "/" + nome;
  }

  async alternar(no) {
    no.aberto = !no.aberto;
    if (no.aberto && !no.carregado) await this.carregar(no);
    else this.pintar();
  }

  async recarregar(no) {
    no.carregado = false;
    if (no.aberto) await this.carregar(no); else this.pintar();
  }

  _acha(uid) { return this.porUid.get(+uid) || null; }

  /* -------------------------------------------------------------- busca */

  /* Menos de 2 letras volta a arvore; 2 ou mais, o SERVIDOR varre. Os 300ms evitam um `grep -r` na VPS
     por tecla. */
  _digitou(v) {
    this.filtro = v;
    clearTimeout(this._t);
    if (v.trim().length < 2) {
      Object.assign(this.busca, { termo: "", itens: null, erro: "" });
      this.pintar();
      return;
    }
    this._t = setTimeout(() => this.buscar(v), 300);
  }

  async buscar(termo = this.filtro, modo = this.busca.modo) {
    termo = (termo || "").trim();
    if (termo.length < 2) return;
    const b = this.busca;
    const topo = this.raizes.find((r) => r.chave === b.escopo) || this.raizes[0];
    if (!topo) { Object.assign(b, { termo, erro: "nenhum terminal aberto no canvas", itens: [] }); this.pintar(); return; }
    const seq = ++b.seq;
    Object.assign(b, { termo, modo, carregando: true, erro: "" });
    this.pintar();
    let r, d;
    try {
      r = await fetch(this._url("/api/fs/buscar",
        { raiz: topo.raiz, termo, caminho: topo.origem === "servidor" ? topo.caminho : "", conteudo: modo === "conteudo" ? 1 : 0 }));
      d = await r.json();
    } catch (e) {
      r = { ok: false }; d = { detail: "sem resposta do app" };
    }
    if (seq !== b.seq) return;                 // chegou atrasada: quem manda e a ultima
    b.carregando = false;
    if (!r.ok) {
      b.erro = d.detail || "erro na busca";
      b.itens = [];
    } else {
      Object.assign(b, { erro: "", itens: d.itens || [], truncado: !!d.truncado, segredos: d.segredos || 0, topoBusca: topo });
    }
    this.pintar();
  }

  /* ------------------------------------------------------------ visual */

  pintar() {
    if (this.busca.termo) { this._pintarBusca(); return; }
    if (!this.raizes.length) {
      $(".exp-arvore", this.el).innerHTML =
        `<div class="exp-cab">Nenhum terminal aberto. <b>Ctrl+P</b> abre um projeto ou servidor e ele aparece aqui.</div>`;
      return;
    }
    const linhas = [];
    const desce = (no, nivel) => {
      linhas.push(this._linha(no, nivel));
      if (no.aberto) for (const c of no.filhos) desce(c, nivel + 1);
    };
    for (const r of this.raizes) desce(r, 0);
    $(".exp-arvore", this.el).innerHTML = linhas.join("");
  }

  _pintarBusca() {
    const b = this.busca;
    const nome = (b.topoBusca || this.raizes.find((r) => r.chave === b.escopo) || {}).nome || "";
    let cab;
    if (b.carregando) cab = `procurando “${esc(b.termo)}” em ${esc(nome)}…`;
    else if (b.erro) cab = `<span class="ruim">${esc(b.erro)}</span>`;
    else if (!b.itens.length) cab = `nada com “${esc(b.termo)}” em ${esc(nome)}`;
    else {
      cab = `${b.itens.length}${b.truncado ? "+" : ""} em ${esc(nome)}` + (b.truncado ? " · <b>refine o termo</b>" : "");
      if (b.segredos) cab += ` · ${b.segredos} arquivo(s) de segredo não foram lidos`;
    }
    const linhas = b.itens ? b.itens.map((it, i) => this._resultado(it, i)) : [];
    $(".exp-arvore", this.el).innerHTML = `<div class="exp-cab">${cab}</div>` + linhas.join("");
  }

  _resultado(it, i) {
    const ic = it.tipo === "d" ? "▸" : it.segredo ? "🔒" : "·";
    const cam = String(it.caminho || "").replace(/\/[^/]*$/, "") || "·";
    const trecho = it.trecho !== undefined ? `<div class="exp-tr">${this._marcar(it.trecho)}</div>` : "";
    return `<div class="exp-res" data-i="${i}" title="${esc(it.caminho)}">
      <div class="exp-res-t"><span class="exp-ic">${ic}</span>
        <span class="exp-nome">${this._marcar(it.nome)}</span>
        ${it.linha ? `<span class="exp-ln">:${it.linha}</span>` : `<span class="exp-tam">${humano(it.tam)}</span>`}</div>
      <div class="exp-cam">${esc(cam)}</div>${trecho}</div>`;
  }

  _marcar(txt) {
    const t = String(txt || ""), alvo = this.busca.termo.toLowerCase();
    const i = t.toLowerCase().indexOf(alvo);
    if (!alvo || i < 0) return esc(t);
    return esc(t.slice(0, i)) + "<mark>" + esc(t.slice(i, i + alvo.length)) + "</mark>" + esc(t.slice(i + alvo.length));
  }

  _linha(no, nivel) {
    const ic = no.tipo === "d"
      ? (no.carregando ? "⟳" : no.aberto ? "▾" : "▸")
      : (no.segredo ? "🔒" : "·");
    const cls = ["exp-no", no.tipo === "d" ? "pasta" : "arq", no.topo ? "topo" : "",
                 no.origem === "servidor" ? "srv" : "", no.erro ? "erro" : ""].join(" ");
    let info = no.tipo === "f" ? `<span class="exp-tam">${humano(no.tam)}</span>` : "";
    if (no.carregando && no.segundos >= 1) info = `<span class="exp-tam">conectando… ${no.segundos}s</span>`;
    else if (no.topo) info = `<span class="exp-tag">${no.origem === "servidor" ? "SSH" : "LOCAL"}</span>`;
    const titulo = no.topo ? esc(no.sub || "") : esc(`${no.caminho}${no.mod ? " · " + data(no.mod) : ""}`);
    // O motivo do erro fica NO no: o toast some em 4s.
    const motivo = no.erro
      ? `<div class="exp-erro" data-k="${no.uid}" style="padding-left:${8 + nivel * 14 + 20}px" title="clique para tentar de novo">${esc(no.erro)}</div>`
      : "";
    const sobe = no.topo && no.origem === "servidor" && no.caminho && no.caminho !== "/"
      ? `<span class="exp-sobe" data-k="${no.uid}" title="Subir uma pasta (${esc(paiDe(no.caminho))})">↑</span>` : "";
    const rota = no.topo && no.origem === "servidor" && no.caminho
      ? `<div class="exp-rota" style="padding-left:${8 + nivel * 14 + 20}px" title="${esc(no.caminho)}">${esc(no.caminho)}</div>` : "";
    return `<div class="${cls}" data-k="${no.uid}" style="padding-left:${8 + nivel * 14}px" title="${titulo}">
      <span class="exp-ic">${ic}</span><span class="exp-nome">${esc(no.nome)}</span>${sobe}${info}
    </div>${rota}${motivo}`;
  }

  /* ----------------------------------------------------------- eventos */

  _arquivo(no, duplo) {
    const topo = this._topoDe(no);
    if (topo) this.o.aoArquivo?.(no, this.absoluto(topo, no.caminho), duplo);
  }

  _ligar() {
    const arv = $(".exp-arvore", this.el);
    arv.addEventListener("click", (e) => {
      const sobe = e.target.closest(".exp-sobe");
      if (sobe) {                                    // raiz do servidor: sobe uma pasta e recarrega
        const topo = this._acha(sobe.dataset.k);
        if (topo) {
          topo.caminho = paiDe(topo.caminho);
          for (const f of topo.filhos) this._esquecer(f);
          topo.filhos = [];
          topo.carregado = false;
          topo.aberto = true;
          this.carregar(topo);
        }
        return;
      }
      const res = e.target.closest(".exp-res");
      if (res) return this._abrirResultado(+res.dataset.i, false);
      const el = e.target.closest(".exp-no, .exp-erro");
      const no = el && this._acha(el.dataset.k);
      if (!no) return;
      if (no.tipo === "d") this.alternar(no);
      else this._arquivo(no, false);
    });
    arv.addEventListener("dblclick", (e) => {
      const res = e.target.closest(".exp-res");
      if (res) return this._abrirResultado(+res.dataset.i, true);
      const el = e.target.closest(".exp-no");
      const no = el && this._acha(el.dataset.k);
      if (no && no.tipo === "f") this._arquivo(no, true);
    });
    arv.addEventListener("contextmenu", (e) => {
      const el = e.target.closest(".exp-no");
      if (!el) return;
      e.preventDefault();
      const no = this._acha(el.dataset.k);
      if (no) this._menu(no, e.clientX, e.clientY);
    });
    const campo = $(".exp-busca", this.el);
    campo.addEventListener("input", (e) => this._digitou(e.target.value));
    campo.addEventListener("keydown", (e) => {
      if (e.key === "Enter") { clearTimeout(this._t); this.buscar(campo.value); }
      if (e.key === "Escape") { e.stopPropagation(); campo.value = ""; this._digitou(""); }
    });
    $(".exp-escopo", this.el).addEventListener("change", (e) => {
      this.busca.escopo = e.target.value;
      if (this.busca.termo) this.buscar();
    });
    for (const bt of this.el.querySelectorAll(".exp-modo")) {
      bt.addEventListener("click", () => {
        for (const o of this.el.querySelectorAll(".exp-modo")) o.classList.toggle("ativo", o === bt);
        this.busca.modo = bt.dataset.m;
        if (this.filtro.trim().length >= 2) this.buscar(this.filtro, bt.dataset.m);
      });
    }
    $(".exp-fechar", this.el).addEventListener("click", () => this.esconder());
    document.addEventListener("mousedown", (e) => {
      if (!e.target.closest(".exp-menu")) $(".exp-menu", this.el).hidden = true;
    });
  }

  /* Achado da busca: arquivo copia (duplo: cola no terminal); pasta abre a raiz na arvore. */
  _abrirResultado(i, duplo) {
    const it = (this.busca.itens || [])[i];
    const topo = this.busca.topoBusca;
    if (!it || !topo) return;
    if (it.tipo === "d") {
      if (duplo) return;
      $(".exp-busca", this.el).value = "";
      this._digitou("");
      this.revelar(topo.chave);
      return;
    }
    this.o.aoArquivo?.(it, this.absoluto(topo, it.caminho), duplo);
  }

  _menu(no, x, y) {
    const m = $(".exp-menu", this.el);
    const itens = [["copiar", "Copiar caminho"], ["terminal", "Abrir terminal aqui"]];
    m.innerHTML = itens.map(([a, t]) => `<div class="exp-mi" data-a="${a}">${t}</div>`).join("");
    m.hidden = false;
    m.style.left = Math.min(x, innerWidth - 180) + "px";
    m.style.top = Math.min(y, innerHeight - itens.length * 30 - 10) + "px";
    m.onclick = (e) => {
      const it = e.target.closest(".exp-mi");
      m.hidden = true;
      if (!it) return;
      const topo = this._topoDe(no);
      if (!topo) return;
      const abs = this.absoluto(topo, no.caminho);
      if (it.dataset.a === "copiar") this.o.aoCopiar?.(abs);
      else {
        // Arquivo: o terminal abre na pasta dele.
        const pasta = no.tipo === "d" ? abs : abs.replace(/\/[^/]*$/, "") || "/";
        this.o.aoTerminalAqui?.(topo, pasta);
      }
    };
  }

  /* --------------------------------------------------------- mostrar */

  mostrar() {
    this.el.classList.add("aberto");
    document.body.classList.add("com-arquivos");
    $(".exp-busca", this.el).focus();
    this.o.aoMudarVisivel?.(true);
  }
  esconder() {
    this.el.classList.remove("aberto");
    document.body.classList.remove("com-arquivos");
    this.o.aoMudarVisivel?.(false);
  }
  alternarVisivel() { this.visivel() ? this.esconder() : this.mostrar(); }
  visivel() { return this.el.classList.contains("aberto"); }

  /* Abre a arvore ate uma raiz e a expande. */
  async revelar(chave) {
    const no = this.raizes.find((r) => r.chave === chave);
    if (!no) return;
    this.mostrar();
    if (!no.aberto) await this.alternar(no);
    $(`.exp-no[data-k="${no.uid}"]`, this.el)?.scrollIntoView({ block: "center" });
  }
}
