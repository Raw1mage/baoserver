/* Shell tokenizer & curl credential parser extracted from app.js (A63). */
function tokenizeShellCommand(cmd) {
  const normalized = String(cmd || "").replace(/\\\r?\n/g, " ");
  const tokens = [];
  let cur = "", inToken = false, quote = "", i = 0;
  while (i < normalized.length) {
    const ch = normalized[i];
    if (quote === "'") {
      if (ch === "'") quote = "";
      else { cur += ch; inToken = true; }
      i += 1;
      continue;
    }
    if (quote === '"') {
      if (ch === '"') {
        quote = "";
      } else if (ch === "\\" && i + 1 < normalized.length) {
        const nxt = normalized[i + 1];
        if (nxt !== "\n" && nxt !== "\r") {
          cur += ['"', "\\", "$", "`"].includes(nxt) ? nxt : ch + nxt;
        }
        inToken = true;
        i += 2;
        continue;
      } else {
        cur += ch;
        inToken = true;
      }
      i += 1;
      continue;
    }
    if (/\s/.test(ch)) {
      if (inToken) { tokens.push(cur); cur = ""; inToken = false; }
      i += 1;
      continue;
    }
    if (ch === "$" && normalized[i + 1] === "'") {
      quote = "'"; inToken = true; i += 2; continue;
    }
    if (ch === "'" || ch === '"') {
      quote = ch; inToken = true; i += 1; continue;
    }
    if (ch === "\\" && i + 1 < normalized.length) {
      cur += normalized[i + 1]; inToken = true; i += 2; continue;
    }
    cur += ch; inToken = true; i += 1;
  }
  if (quote) throw new Error("curl 指令引號未閉合，請檢查後重試。");
  if (inToken) tokens.push(cur);
  return tokens;
}

function parseCurlCommand(rawCmd) {
  const tokens = tokenizeShellCommand(rawCmd);
  if (tokens.length === 0) throw new Error("請先貼上 curl 指令。");
  let rawUrl = "", apiKey = "", keyHeaderKind = "", model = "";
  const takeValueFlags = new Set(["-X", "--request", "-u", "--user", "--connect-timeout", "-m", "--max-time", "-A", "--user-agent", "-o", "--output", "-e", "--referer"]);
  const headerFlags = new Set(["-H", "--header"]);
  const dataFlags = new Set(["-d", "--data", "--data-raw", "--data-binary", "--data-ascii"]);
  const urlFlags = new Set(["--url", "--location"]);

  function inspectHeader(hdrStr) {
    const idx = hdrStr.indexOf(":");
    if (idx <= 0) return;
    const hName = hdrStr.slice(0, idx).trim().toLowerCase();
    const hVal = hdrStr.slice(idx + 1).trim();
    if (!hVal) return;
    if (hName === "authorization") {
      const m = /^Bearer\s+(.+)$/i.exec(hVal);
      if (m && m[1].trim()) { apiKey = m[1].trim(); keyHeaderKind = "bearer"; }
    } else if (hName === "x-goog-api-key") {
      apiKey = hVal; keyHeaderKind = "x-goog-api-key";
    } else if ((hName === "api-key" || hName === "x-api-key") && !apiKey) {
      apiKey = hVal; keyHeaderKind = "api-key";
    }
  }

  function inspectData(bodyStr) {
    const trimmed = String(bodyStr || "").trim();
    if (!trimmed.startsWith("{")) return;
    try {
      const obj = JSON.parse(trimmed);
      if (obj && typeof obj.model === "string" && obj.model.trim()) model = obj.model.trim();
    } catch { /* ignore non-JSON payloads */ }
  }

  for (let i = 0; i < tokens.length; i += 1) {
    const tok = tokens[i];
    if (i === 0 && tok.toLowerCase() === "curl") continue;
    if (headerFlags.has(tok) && i + 1 < tokens.length) { inspectHeader(tokens[++i]); continue; }
    if (tok.startsWith("--header=")) { inspectHeader(tok.slice("--header=".length)); continue; }
    if (dataFlags.has(tok) && i + 1 < tokens.length) { inspectData(tokens[++i]); continue; }
    if (tok.startsWith("--data=") || tok.startsWith("--data-raw=") || tok.startsWith("--data-binary=")) {
      inspectData(tok.slice(tok.indexOf("=") + 1)); continue;
    }
    if (urlFlags.has(tok) && i + 1 < tokens.length) {
      const cand = tokens[++i];
      if (/^https?:\/\//i.test(cand)) rawUrl = cand;
      continue;
    }
    if (tok.startsWith("--url=")) {
      const cand = tok.slice("--url=".length);
      if (/^https?:\/\//i.test(cand)) rawUrl = cand;
      continue;
    }
    if (takeValueFlags.has(tok) && i + 1 < tokens.length) { i += 1; continue; }
    if (!tok.startsWith("-") && /^https?:\/\//i.test(tok) && !rawUrl) rawUrl = tok;
  }

  if (!rawUrl && !apiKey && !model) {
    throw new Error("無法從指令中辨識 API URL、Authorization/API Key 或 model。");
  }

  let baseUrl = "", host = "", rawPath = "";
  if (rawUrl) {
    let parsed;
    try { parsed = new URL(rawUrl); } catch { throw new Error("解析到無效的 URL 格式。"); }
    if (parsed.protocol !== "http:" && parsed.protocol !== "https:") {
      throw new Error("僅支援 http:// 或 https:// 端點。");
    }
    host = parsed.hostname.toLowerCase();
    rawPath = parsed.pathname || "";
    const qKey = parsed.searchParams.get("key");
    if (qKey && !apiKey) apiKey = qKey.trim();
    parsed.searchParams.delete("key");
    let cleanPath = rawPath.replace(/\/+$/, "");
    const geminiMatch = /\/v1(?:beta)?\/models\/([^/:]+)(?::[A-Za-z]+)?$/i.exec(cleanPath);
    if (geminiMatch) {
      if (!model && geminiMatch[1]) model = decodeURIComponent(geminiMatch[1]);
      cleanPath = cleanPath.replace(/\/v1(?:beta)?\/models.*$/i, "");
    } else if (/\/chat\/completions$/i.test(cleanPath)) {
      cleanPath = cleanPath.replace(/\/chat\/completions$/i, "");
    } else if (/\/responses$/i.test(cleanPath)) {
      cleanPath = cleanPath.replace(/\/responses$/i, "");
    } else if (/\/models$/i.test(cleanPath)) {
      cleanPath = cleanPath.replace(/\/models$/i, "");
    }
    baseUrl = `${parsed.origin}${cleanPath.replace(/\/+$/, "")}`;
  }

  let providerId = "openai_compat";
  if (host === "generativelanguage.googleapis.com" || keyHeaderKind === "x-goog-api-key" || /\/v1beta\/models/i.test(rawPath)) {
    providerId = "gemini_ai_studio";
  } else if (host === "api.openai.com") {
    providerId = "openai";
  }
  return { providerId, baseUrl, apiKey, model };
}

function maskKeyNotice(key) {
  const s = String(key || "").trim();
  if (!s) return "未含金鑰";
  if (s.length >= 8) return `${s.slice(0, 4)}...${s.slice(-4)}`;
  return "****";
}

globalThis.tokenizeShellCommand = tokenizeShellCommand;
globalThis.parseCurlCommand = parseCurlCommand;
globalThis.maskKeyNotice = maskKeyNotice;
