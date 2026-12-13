# Canvas Infinito

Uma área de trabalho infinita para abrir quantos terminais quiser, locais ou por SSH, organizados em workspaces (abas).
Fechar a janela não derruba nada: um daemon segura os terminais e o canvas reabre onde parou.

## Instalar

**Windows** (PowerShell):

```powershell
irm https://github.com/eversonsantos-dev-code/canvas-infinito/releases/latest/download/install.ps1 | iex
```

**macOS e Linux** (terminal, em beta):

```sh
curl -fsSL https://github.com/eversonsantos-dev-code/canvas-infinito/releases/latest/download/install.sh | sh
```

Baixou o `CanvasInfinito-Setup.exe` direto pelo navegador e o Windows mostrou "O Windows protegeu o computador"? O instalador
não tem assinatura digital: clique em **Mais informações** e depois em **Executar assim mesmo**.

Depois abra pelo atalho **Canvas Infinito** (Windows) ou com `canvas-infinito` (macOS e Linux).

## Atualizar

Rode o mesmo comando de instalação de novo. Os seus workspaces ficam em `~/ClaudeWorkspace` e a atualização não mexe neles;
só os terminais abertos são encerrados durante a troca.

## Desinstalar

- Windows: Configurações > Aplicativos > Canvas Infinito.
- macOS e Linux: `rm -rf ~/.local/share/canvas-infinito ~/.local/bin/canvas-infinito ~/.local/share/applications/canvas-infinito.desktop`

Para apagar também os workspaces, remova `~/ClaudeWorkspace`.

## Requisitos

- Windows 10 ou 11 (o Git for Windows é instalado junto, se faltar).
- macOS e Linux: Python 3.10+, `curl` e `bash`.

## Licença

[MIT](LICENSE)
