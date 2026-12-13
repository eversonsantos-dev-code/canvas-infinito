// cw-status — plugin do OpenCode que conta ao Claude Workspace o que o agente faz.
//
// Mesmo contrato do hook_status.py do Claude Code: le CW_TERMINAL_ID e
// CW_PASTA_ESTADO do ambiente, descobre porta/token em daemon.json a cada
// disparo e faz POST em /api/hook. Fora de um painel do canvas (sem
// CW_TERMINAL_ID) nao faz nada. Nunca lanca erro para o OpenCode.
//
// Instalado pelo daemon em ~/.config/opencode/plugins/cw-status.js (com
// backup do que houver la). Ver PROTOCOLO-HARNESS.md.

import fs from "node:fs";
import path from "node:path";
import os from "node:os";

const TID = process.env.CW_TERMINAL_ID;
const PASTA = process.env.CW_PASTA_ESTADO || path.join(process.env.APPDATA || os.homedir(), "ClaudeWorkspace");

function endpoint() {
  try { return JSON.parse(fs.readFileSync(path.join(PASTA, "daemon.json"), "utf8")); } catch (e) { return null; }
}

async function post(evento, extra) {
  if (!TID) return null;
  const ep = endpoint();
  if (!ep || !ep.porta || !ep.token) return null;
  const corpo = { terminal_id: TID, evento, fonte: "plugin", harness: "opencode", ...(extra || {}) };
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), 1500);
  try {
    const r = await fetch(`http://127.0.0.1:${ep.porta}/api/hook?t=${encodeURIComponent(ep.token)}`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(corpo), signal: ctrl.signal,
    });
    return await r.json();
  } catch (e) { return null; /* daemon fora do ar: silencio, e a ferramenta passa */ } finally { clearTimeout(timer); }
}

function resumo(args) {
  // So o que o cabecalho usa (Bash: comando; Edit: arquivo) — nunca o payload inteiro.
  const a = args && typeof args === "object" ? args : {};
  const out = {};
  for (const k of ["command", "filePath", "file_path", "path", "pattern", "description", "url"]) {
    if (typeof a[k] === "string") out[k === "filePath" ? "file_path" : k] = a[k].slice(0, 200);
  }
  return out;
}

function nomeFerramenta(t) {
  // OpenCode usa minusculas (bash, edit, read…); o cabecalho mostra como o claude.
  if (!t) return "?";
  const mapa = { bash: "Bash", edit: "Edit", write: "Write", read: "Read", grep: "Grep", glob: "Glob", webfetch: "WebFetch", task: "Task", todowrite: "TodoWrite" };
  return mapa[t.toLowerCase()] || t;
}

export const CwStatus = async ({ directory }) => {
  if (!TID) return {};
  return {
    event: async ({ event }) => {
      const p = (event && event.properties) || {};
      switch (event && event.type) {
        case "session.created":
          await post("SessionStart", { session_id: p.info && p.info.id, cwd: directory, source: "startup" });
          break;
        case "session.idle":
          await post("Stop", { session_id: p.sessionID });
          break;
        case "session.error":
          await post("StopFailure", { session_id: p.sessionID });
          break;
        case "permission.updated":
          await post("PermissionRequest", { session_id: p.sessionID, tool_name: nomeFerramenta(p.type), tool_input: { description: p.title } });
          break;
        case "permission.replied":
          await post("PostToolUse", { session_id: p.sessionID, tool_name: "permissao" });
          break;
        case "session.deleted":
          await post("SessionEnd", { session_id: p.info && p.info.id, reason: "other" });
          break;
        default:
          break;
      }
    },
    "chat.message": async (input) => {
      await post("UserPromptSubmit", { session_id: input && input.sessionID });
    },
    // Guardrails (fatia 6): o OpenCode nao tem "permissionDecision" como o Claude Code —
    // aqui quem para a ferramenta e o THROW. A mensagem do erro e o que o modelo le, entao
    // ela carrega o motivo em portugues, e nao um codigo.
    "tool.execute.before": async (input, output) => {
      const r = await post("PreToolUse", { session_id: input.sessionID, tool_name: nomeFerramenta(input.tool), tool_input: resumo(output && output.args) });
      const d = r && r.decisao;
      if (d === "deny" || d === "ask") {
        throw new Error(`[canvas] ${d === "deny" ? "RECUSADO" : "PRECISA DO HUMANO"}: ${r.motivo || "regra desta area"}`);
      }
    },
    "tool.execute.after": async (input) => {
      await post("PostToolUse", { session_id: input.sessionID, tool_name: nomeFerramenta(input.tool) });
    },
    "permission.ask": async (input) => {
      await post("PermissionRequest", { session_id: input.sessionID, tool_name: nomeFerramenta(input.type), tool_input: { description: input.title } });
    },
  };
};

export default CwStatus;
