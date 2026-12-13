"""
hook_status.py — o hook do Claude Code que conta ao canvas o que o agente esta fazendo.

Instalado em `~/.claude/settings.json` por `hooks.py` (o daemon faz isso ao subir).
O Claude Code roda este script a cada evento (prompt enviado, ferramenta antes e
depois, permissao pedida, resposta pronta, sessao aberta/fechada), com o JSON do
evento em stdin. Ele:

  1. sai na hora se nao esta dentro de um terminal do canvas (sem CW_TERMINAL_ID
     no ambiente — o claude foi aberto num terminal comum): custo zero fora do app;
  2. le porta e token do daemon.json A CADA disparo (o ambiente do claude congela
     no fork; se o daemon reiniciou, so o arquivo sabe a porta nova);
  3. manda um POST curto para /api/hook e sai. So imprime no **PreToolUse**, e
     so quando o daemon manda parar (guardrails): ai o stdout e a decisao, no
     formato que o Claude Code espera. Em qualquer outro evento o silencio e
     obrigatorio — no UserPromptSubmit e no SessionStart o stdout do hook vira
     CONTEXTO DO MODELO. E NUNCA falha (codigo != 0 bloquearia o claude).

Guardrails (Demanda 4, fatia 6): o daemon responde ao PreToolUse com
`{"decisao": "deny"|"ask", "motivo": "..."}` quando uma regra da area bate.
Se o daemon nao responder a tempo, nao sai nada e a ferramenta PASSA — fail-open
de proposito (ver guardrails.py): guardrail que falha fechado congela todo agente
sempre que o daemon engasga.

Roda com `python -I -S` para subir em ~30ms: so stdlib, sem site-packages.
"""

import json
import os
import sys


def _log(texto):
    """Diagnostico opcional (CW_HOOK_LOG=arquivo): uma linha por evento, ANTES do
    POST — para saber quais eventos o Claude Code disparou mesmo sem daemon."""
    log = os.environ.get("CW_HOOK_LOG")
    if not log:
        return
    try:
        import time
        with open(log, "a", encoding="utf-8") as f:
            f.write("%s pid=%d %s\n" % (time.strftime("%H:%M:%S"), os.getpid(), texto))
    except OSError:
        pass


def main():
    terminal_id = os.environ.get("CW_TERMINAL_ID")
    if not terminal_id:
        return
    pasta = os.environ.get("CW_PASTA_ESTADO") or os.path.join(
        os.environ.get("APPDATA") or os.path.expanduser("~"), "ClaudeWorkspace")
    try:
        bruto = sys.stdin.read()
        dados = json.loads(bruto) if bruto.strip() else {}
    except (OSError, ValueError):
        dados = {}
    try:
        with open(os.path.join(pasta, "daemon.json"), encoding="utf-8") as f:
            ep = json.load(f)
    except (OSError, ValueError):
        _log("sem daemon.json em %s (evento %s)" % (pasta, (dados or {}).get("hook_event_name") if isinstance(dados, dict) else "?"))
        return
    if not isinstance(dados, dict):
        dados = {}
    evento = dados.get("hook_event_name") or (sys.argv[1] if len(sys.argv) > 1 else "")
    _log("evento=%s tool=%s sess=%s modo=%s" % (evento, dados.get("tool_name"), str(dados.get("session_id"))[:8],
                                                dados.get("permission_mode")))
    entrada = dados.get("tool_input")
    if not isinstance(entrada, dict):
        entrada = {}
    # So o que o canvas usa — o payload inteiro (prompt, resposta da ferramenta)
    # pode ser grande e nao interessa ao status.
    corpo = {
        "terminal_id": terminal_id,
        "evento": evento,
        "session_id": dados.get("session_id"),
        "transcript_path": dados.get("transcript_path"),
        "cwd": dados.get("cwd"),
        "source": dados.get("source"),
        "reason": dados.get("reason"),
        # O guardrail PERGUNTAR cede ao bypassPermissions (guardrails.avaliar).
        "permission_mode": dados.get("permission_mode"),
        "tool_name": dados.get("tool_name"),
        "tool_input": {k: (v if isinstance(v, (str, int, float, bool)) else None)
                       for k, v in entrada.items()
                       if k in ("command", "file_path", "notebook_path", "path", "pattern",
                                "description", "prompt", "url", "skill")},
        "notification_type": dados.get("notification_type"),
        "message": (dados.get("message") or "")[:200] if isinstance(dados.get("message"), str) else None,
    }
    import http.client
    c = http.client.HTTPConnection("127.0.0.1", int(ep["porta"]), timeout=1.5)
    try:
        c.request("POST", "/api/hook?t=" + str(ep["token"]),
                  body=json.dumps(corpo).encode("utf-8"),
                  headers={"Content-Type": "application/json"})
        resp = c.getresponse()
        bruto_resp = resp.read()
        _log("POST %s -> %s" % (evento, resp.status))
    finally:
        c.close()
    # Guardrails: SO no PreToolUse, e so quando o daemon manda parar. Em qualquer
    # outro evento imprimir seria injetar texto no contexto do modelo.
    if evento != "PreToolUse":
        return
    try:
        r = json.loads(bruto_resp.decode("utf-8"))
    except (ValueError, AttributeError, UnicodeDecodeError):
        return
    decisao = (r or {}).get("decisao") if isinstance(r, dict) else None
    if decisao not in ("deny", "ask"):
        return
    motivo = str((r or {}).get("motivo") or "regra do canvas")
    _log("guardrail %s: %s" % (decisao, motivo[:80]))
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse",
        "permissionDecision": decisao,
        "permissionDecisionReason": motivo,
    }}, ensure_ascii=False))


if __name__ == "__main__":
    try:
        main()
    except BaseException:                                   # noqa: BLE001
        pass
    sys.exit(0)
