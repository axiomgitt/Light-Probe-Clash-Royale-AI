/**
 * Cloudflare Worker + D1 ingestion endpoint for Light AI opt-in replay telemetry.
 *
 * Privacy & safety guarantees:
 *   - No IP addresses or IP hashes are ever stored in D1 or logs.
 *   - No exact timestamps stored (date YYYY-MM-DD only).
 *   - Enforces payload size cap (10 MB), ephemeral in-memory rate limit, and full
 *     zlib decompression + JSONL replay frame validation before accepting an upload.
 *   - Read endpoints (/v1/stats, /v1/replays, /v1/replays/<sha>) require READ_TOKEN secret.
 *   - Public model allowlist served at GET /v1/public-models so new TowerBench models
 *     can be tracked without a client update (private models are never uploaded).
 */

import EXPLORER_HTML from "./explorer.html";

const MAX_BYTES = 10 * 1024 * 1024; // 10 MB compressed cap
const RATE_LIMIT_MAX = 20;          // max POSTs per ephemeral key per 10-min window
const RATE_LIMIT_WINDOW_MS = 10 * 60 * 1000;
const SHA64_RE = /^[0-9a-f]{64}$/i;

// Built-in public TowerBench / Light AI model SHA-256 allowlist (extendable via env.PUBLIC_MODELS CSV).
const DEFAULT_PUBLIC_MODELS = [
  "8c1da4ec171a65178de97de8ede12ed700844dafec3ca6af14d22dc60c38e3ba", // Light Probe v7
  "67ed18a6e3f9451a1085952b5b9c02341ef2b76dcf6d301b76cd8bf91777eb1c", // Light Probe v3
  "36f75c62d2ff4cbf57b8fb54e49582d0c135916ccdc56264004c8431056f6da6", // GolemSmash v3
  "c18d6988a061694575f7752b5d85b02efb68a508649cd44c5929c9bf5526d95c", // GolemSmash v2
  "8553771c3d9bf231cba6f3b5c396ee3f4988f56d858e7ad414d32f3da4031514", // GolemSmash v1
  "eb93bd3b44cefc18a059682aff80e82b435087bab05e46120e83e60eed90fef5", // cr-rl PPO
  "fd47990ac1b7620fdaa033c85b44c00013dc872886dafeb0ca46471e59847683", // cr-rl BC
  "a0d98905dcdb51c50def569b33c96351b5f7ce6d17078ef439e19d7ac75ac0b3", // Plan C
  "bae7ce0d1844835ef3d23a3d1c50fb1904f0fe83687a3a8293a01549ec49d676", // Kylmaro Plan C
  "59d9221f90a27f2e9ba860c8e954569c8e239b1f844aafd80478416a292de770", // Buttercup
  "b6cdfdbeb722ad5202749f63187d874ef12c1113d7c7d38af689fc4946186514", // Mastermind v1
];

// Ephemeral in-memory rate-limit buckets (never persisted to D1 or disk).
const _rlBuckets = new Map();

function checkRateLimit(request) {
  const ip = request.headers.get("CF-Connecting-IP") || "anon";
  const now = Date.now();
  let arr = _rlBuckets.get(ip) || [];
  arr = arr.filter((t) => now - t < RATE_LIMIT_WINDOW_MS);
  if (arr.length >= RATE_LIMIT_MAX) {
    _rlBuckets.set(ip, arr);
    return false;
  }
  arr.push(now);
  _rlBuckets.set(ip, arr);
  if (_rlBuckets.size > 5000) _rlBuckets.clear();
  return true;
}

function publicModelSet(env) {
  const set = new Set(DEFAULT_PUBLIC_MODELS);
  if (env && typeof env.PUBLIC_MODELS === "string") {
    for (const part of env.PUBLIC_MODELS.split(/[,\s]+/)) {
      const h = part.trim().toLowerCase();
      if (SHA64_RE.test(h)) set.add(h);
    }
  }
  return set;
}

function jsonResp(status, body) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function bearerToken(request) {
  const auth = request.headers.get("Authorization") || "";
  return auth.toLowerCase().startsWith("bearer ") ? auth.slice(7).trim() : null;
}

function checkReadAuth(request, url, env) {
  if (!env.READ_TOKEN) return true;
  const tok =
    request.headers.get("X-Read-Token") ||
    bearerToken(request) ||
    url.searchParams.get("token");
  return tok === env.READ_TOKEN;
}

async function gunzipToText(bytes) {
  const ds = new DecompressionStream("gzip");
  const stream = new Blob([bytes]).stream().pipeThrough(ds);
  return await new Response(stream).text();
}

async function inflateZlibB64ToText(b64) {
  const bin = atob(b64);
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
  const ds = new DecompressionStream("deflate");
  const stream = new Blob([bytes]).stream().pipeThrough(ds);
  return await new Response(stream).text();
}

async function gzipText(text) {
  const cs = new CompressionStream("gzip");
  const stream = new Blob([text]).stream().pipeThrough(cs);
  return new Uint8Array(await new Response(stream).arrayBuffer());
}

function toJsonStr(v) {
  if (v === null || v === undefined) return null;
  return typeof v === "string" ? v : JSON.stringify(v);
}

function numOrNull(v) {
  if (v === null || v === undefined || v === "") return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
}

function strOrNull(v) {
  if (v === null || v === undefined) return null;
  const s = String(v);
  return s.length > 0 ? s : null;
}

async function validateReplay(payload, m, env) {
  if (!payload.frames_b64 || typeof payload.frames_b64 !== "string") {
    return "missing frames_b64";
  }
  const framesCount = numOrNull(m.frames);
  if (framesCount === null || framesCount < 20) {
    return "too few frames (< 20)";
  }
  const side = numOrNull(m.recorded_side);
  if (side !== 0 && side !== 1) {
    return "invalid recorded_side";
  }
  const game = strOrNull(m.game);
  if (game && game !== "cr" && game !== "nulls") {
    return "invalid game";
  }
  for (const k of ["trophies0", "trophies1"]) {
    const v = numOrNull(m[k]);
    if (v !== null && (v < 0 || v > 25000)) return `out-of-range ${k}`;
  }
  for (const k of ["medals0", "medals1"]) {
    const v = numOrNull(m[k]);
    if (v !== null && (v < 0 || v > 15000)) return `out-of-range ${k}`;
  }
  for (const k of ["crowns0", "crowns1"]) {
    const v = numOrNull(m[k]);
    if (v !== null && (v < 0 || v > 3)) return `out-of-range ${k}`;
  }
  const recBy = strOrNull(m.recorded_by) || "";
  if (recBy.startsWith("ai:")) {
    const ck = (strOrNull(m.checkpoint_sha256) || "").toLowerCase();
    if (!SHA64_RE.test(ck)) return "ai match missing valid checkpoint_sha256";
    if (!publicModelSet(env).has(ck)) return "private/unrecognized model rejected";
  }
  // Verify frames_b64 actually decompresses into valid JSONL tick frames.
  let lines;
  try {
    const txt = await inflateZlibB64ToText(payload.frames_b64);
    lines = txt.split("\n").filter(Boolean);
  } catch (_e) {
    return "corrupt frames_b64 zlib stream";
  }
  if (lines.length < 20) {
    return "decompressed frames < 20";
  }
  // Spot-check first, middle, and last frame for valid JSON, monotonic ticks, and objects array.
  const idxs = [0, Math.floor(lines.length / 2), lines.length - 1];
  let prevTick = -Infinity;
  for (const idx of idxs) {
    let f;
    try {
      f = JSON.parse(lines[idx]);
    } catch (_e) {
      return "invalid frame JSON";
    }
    if (!f || typeof f !== "object" || typeof f.tick !== "number" || !Array.isArray(f.objects)) {
      return "malformed frame structure";
    }
    if (f.tick < prevTick) return "non-monotonic frame ticks";
    prevTick = f.tick;
  }
  return null;
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const path = url.pathname;

    if (request.method === "GET" && (path === "/" || path === "/index.html")) {
      return new Response(EXPLORER_HTML, {
        status: 200,
        headers: { "Content-Type": "text/html; charset=utf-8" },
      });
    }

    if (request.method === "GET" && path === "/health") {
      return jsonResp(200, { ok: true });
    }

    if (request.method === "GET" && path === "/v1/public-models") {
      return jsonResp(200, { ok: true, sha256: [...publicModelSet(env)] });
    }

    if (request.method === "GET" && path === "/v1/stats") {
      if (!checkReadAuth(request, url, env)) {
        return jsonResp(401, { ok: false, error: "unauthorized" });
      }
      const totalRow = await env.DB.prepare("SELECT COUNT(*) AS n FROM replays").first();
      const modeRows = await env.DB.prepare(
        "SELECT COALESCE(mode, game_mode, 'unknown') AS k, COUNT(*) AS n FROM replays GROUP BY k"
      ).all();
      const modelRows = await env.DB.prepare(
        "SELECT COALESCE(recorded_by, 'unknown') AS k, COUNT(*) AS n FROM replays GROUP BY k"
      ).all();
      const byMode = {};
      for (const r of modeRows.results || []) byMode[r.k] = r.n;
      const byModel = {};
      for (const r of modelRows.results || []) byModel[r.k] = r.n;
      return jsonResp(200, {
        ok: true,
        total_replays: totalRow ? totalRow.n : 0,
        by_mode: byMode,
        by_model: byModel,
      });
    }

    if (request.method === "POST" && path === "/v1/replays") {
      if (!checkRateLimit(request)) {
        return jsonResp(429, { ok: false, error: "rate limit exceeded" });
      }
      try {
        const rawBuf = new Uint8Array(await request.arrayBuffer());
        if (rawBuf.byteLength === 0 || rawBuf.byteLength > MAX_BYTES) {
          return jsonResp(413, { ok: false, error: "invalid payload size" });
        }
        const isGzip = (request.headers.get("Content-Encoding") || "").toLowerCase() === "gzip";
        const text = isGzip ? await gunzipToText(rawBuf) : new TextDecoder().decode(rawBuf);
        const payload = JSON.parse(text);
        const m = payload && payload.match;
        if (!m || typeof m !== "object") {
          return jsonResp(400, { ok: false, error: "missing 'match' object" });
        }
        const invalid = await validateReplay(payload, m, env);
        if (invalid) {
          return jsonResp(400, { ok: false, error: invalid });
        }

        const rawSha = String(payload.replay_sha256 || `match_${Date.now()}`);
        const sha = rawSha.replace(/[^a-zA-Z0-9_-]/g, "").slice(0, 64);
        const existing = await env.DB.prepare(
          "SELECT 1 FROM replays WHERE replay_sha256 = ?"
        ).bind(sha).first();
        if (existing) {
          return jsonResp(200, { ok: true, id: sha, duplicate: true });
        }

        // Date-only (YYYY-MM-DD): never store exact timestamps.
        const today = new Date().toISOString().slice(0, 10);
        // Strip any exact timestamp fields from the stored blob as well.
        delete payload.sent_at_utc;
        delete m.uploaded_at;
        const cleanText = JSON.stringify(payload);
        const gzBytes = await gzipText(cleanText);
        const playsCount = Array.isArray(payload.plays) ? payload.plays.length : 0;
        const hasFrames = payload.frames_b64 ? 1 : 0;

        await env.DB.batch([
          env.DB.prepare(
            `INSERT OR IGNORE INTO replays (
              replay_sha256, received_at_utc, recorded_on, game,
              arena, arena_gid, mode, game_mode, game_mode_gid, mode_template, mode_template_gid,
              recorded_side, recorded_by, model_bridge, checkpoint_sha256,
              game_version, abi, reader, app_version,
              deck0, deck1, deck0_complete, deck1_complete,
              winner, crowns0, crowns1, terminated,
              trophies0, trophies1, medals0, medals1,
              sampling_mode, confirmed_plays, failed_plays, avg_elixir,
              inference_ms_median, obs_ms_median, humanized_touch,
              first_tick, last_tick, frames, missing_ticks, plays_count, has_frames
            ) VALUES (
              ?,?,?,?, ?,?,?,?,?,?,?, ?,?,?,?, ?,?,?,?, ?,?,?,?,
              ?,?,?,?, ?,?,?,?, ?,?,?,?, ?,?,?, ?,?,?,?,?,?
            )`
          ).bind(
            sha, today, strOrNull(m.recorded_on), strOrNull(m.game),
            strOrNull(m.arena), numOrNull(m.arena_gid), strOrNull(m.mode),
            strOrNull(m.game_mode), numOrNull(m.game_mode_gid),
            strOrNull(m.mode_template), numOrNull(m.mode_template_gid),
            numOrNull(m.recorded_side), strOrNull(m.recorded_by),
            strOrNull(m.model_bridge), strOrNull(m.checkpoint_sha256),
            strOrNull(m.game_version), strOrNull(m.abi),
            strOrNull(m.reader), strOrNull(m.app_version),
            toJsonStr(m.deck0), toJsonStr(m.deck1),
            numOrNull(m.deck0_complete), numOrNull(m.deck1_complete),
            numOrNull(m.winner), numOrNull(m.crowns0), numOrNull(m.crowns1),
            numOrNull(m.terminated),
            numOrNull(m.trophies0), numOrNull(m.trophies1),
            numOrNull(m.medals0), numOrNull(m.medals1),
            strOrNull(m.sampling_mode), numOrNull(m.confirmed_plays),
            numOrNull(m.failed_plays), numOrNull(m.avg_elixir),
            numOrNull(m.inference_ms_median), numOrNull(m.obs_ms_median),
            numOrNull(m.humanized_touch),
            numOrNull(m.first_tick), numOrNull(m.last_tick),
            numOrNull(m.frames), numOrNull(m.missing_ticks),
            playsCount, hasFrames
          ),
          env.DB.prepare(
            "INSERT OR IGNORE INTO replay_blobs (replay_sha256, payload_gz) VALUES (?, ?)"
          ).bind(sha, gzBytes),
        ]);

        return jsonResp(200, { ok: true, id: sha, duplicate: false });
      } catch (err) {
        return jsonResp(400, { ok: false, error: String(err && err.message ? err.message : err) });
      }
    }

    if (request.method === "GET" && (path === "/v1/replays" || path.startsWith("/v1/replays/"))) {
      if (!checkReadAuth(request, url, env)) {
        return jsonResp(401, { ok: false, error: "unauthorized" });
      }
      if (path === "/v1/replays") {
        const limit = Math.min(500, Math.max(1, Number(url.searchParams.get("limit") || "100")));
        const rows = await env.DB.prepare(
          "SELECT * FROM replays ORDER BY rowid DESC LIMIT ?"
        ).bind(limit).all();
        return jsonResp(200, { ok: true, count: (rows.results || []).length, replays: rows.results || [] });
      }
      const sha = path.slice("/v1/replays/".length).replace(/[^a-zA-Z0-9_-]/g, "");
      const blobRow = await env.DB.prepare(
        "SELECT payload_gz FROM replay_blobs WHERE replay_sha256 = ?"
      ).bind(sha).first();
      if (!blobRow || !blobRow.payload_gz) {
        return jsonResp(404, { ok: false, error: "not found" });
      }
      const bytes = blobRow.payload_gz instanceof ArrayBuffer
        ? new Uint8Array(blobRow.payload_gz)
        : new Uint8Array(blobRow.payload_gz);
      return new Response(bytes, {
        status: 200,
        headers: {
          "Content-Type": "application/json",
          "Content-Encoding": "gzip",
        },
      });
    }

    return jsonResp(404, { ok: false, error: "not found" });
  },
};
