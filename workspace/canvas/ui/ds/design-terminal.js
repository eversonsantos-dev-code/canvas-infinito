// Tema xterm.js do Canvas Infinito — casa com design.css (tokens --term-*).
// Uso: new Terminal({ theme: ORCHESTRA_TERMINAL.dark, ...ORCHESTRA_TERMINAL.options })
// Todas as cores normais passam 4.5:1 sobre o fundo (exceto black/brightBlack, que são "apagados" por natureza).
window.ORCHESTRA_TERMINAL = {
  options: {
    fontFamily: '"JetBrains Mono", "Cascadia Mono", "Cascadia Code", Consolas, monospace',
    fontSize: 14,
    lineHeight: 1.35,
    letterSpacing: 0,
    cursorStyle: 'bar',        // barra fina: o bloco cheio pesava ao lado de 15 terminais
    cursorWidth: 2,
    cursorBlink: false,        // só o terminal focado pisca: ligue no foco, desligue no blur
    minimumContrastRatio: 4.5, // xterm corrige cores de CLIs que passam abaixo de AA
    allowTransparency: false,
  },
  dark: {
    background: '#0d0e11',
    foreground: '#d5d8df',
    cursor: '#eceef2',
    cursorAccent: '#0d0e11',
    selectionBackground: 'rgba(128,131,255,0.30)',
    selectionInactiveBackground: 'rgba(128,131,255,0.16)',
    black: '#2a2d34',   brightBlack: '#6c717d',
    red: '#ff6b70',     brightRed: '#ff9599',
    green: '#4fd08f',   brightGreen: '#7ce3ad',
    yellow: '#f2c05a',  brightYellow: '#f8d687',
    blue: '#6aa8ff',    brightBlue: '#95c1ff',
    magenta: '#c79bff', brightMagenta: '#dbbcff',
    cyan: '#46cbd6',    brightCyan: '#7edde4',
    white: '#c3c7cf',   brightWhite: '#eceef2',
  },
  light: {
    background: '#fbfbfc',
    foreground: '#2a2d34',
    cursor: '#17191d',
    cursorAccent: '#fbfbfc',
    selectionBackground: 'rgba(79,82,214,0.18)',
    selectionInactiveBackground: 'rgba(79,82,214,0.10)',
    black: '#17191d',   brightBlack: '#646973',
    red: '#b42328',     brightRed: '#c9373c',
    green: '#157347',   brightGreen: '#0f6a3f',
    yellow: '#8f5600',  brightYellow: '#a46500',
    blue: '#0b62b3',    brightBlue: '#1f74c7',
    magenta: '#7a3cc2', brightMagenta: '#8c4fd4',
    cyan: '#0b7680',    brightCyan: '#096a73',
    white: '#545964',   brightWhite: '#2a2d34',
  },
};
