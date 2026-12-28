/**
 * Cloudflare Worker + D1 (battle list) + R2 (battle files) ingestion endpoint for Light AI opt-in replay telemetry.
 *
 * Privacy & safety:
 *   - No IP address or IP hash is stored in D1 or written to logs. The IP is the key of the rate limits, kept in
 *     memory by Cloudflare for a minute. The share of a day one source may use is counted under a scrambled key
 *     (random salt that never leaves this instance's memory), for that day at most.
 *   - No exact timestamps stored (date YYYY-MM-DD only).
 *   - Uploads are public, so nothing in them is trusted: size caps before and after decompression, a stored
 *     copy rebuilt from a fixed list of fields, an id worked out here, daily and total storage caps.
 *   - The R2 bucket stays private: a battle is only read through this Worker, with the token.
 *   - Read endpoints need the READ_TOKEN secret, in a header only. Without that secret they stay closed.
 *   - Public model allowlist served at GET /v1/public-models so new TowerBench models
 *     can be tracked without a client update (private models are never uploaded).
 *
 * What this cannot do: prove that an uploaded battle was really played. Every frame's tick and shape are looked at,
 * one frame in FRAME_CHECK is fully read. Treat the data as unverified, and skip a frame that does not parse.
 */

import EXPLORER_HTML from "./explorer.html";

const MAX_BYTES = 1_900_000;                 // compressed upload (the longest real one seen is 0.9 MB)
const MAX_JSON = 3 * 1024 * 1024;            // the upload once decompressed
const MAX_FRAMES_JSON = 96 * 1024 * 1024;    // frames once decompressed (read as a stream, never kept whole)
const MAX_LINE = 256 * 1024;                 // one frame (the longest real one seen is 56 KB)
const MAX_LINES = 20000;
const MAX_PLAYS = 2000;
const MAX_BRACKETS = 5000;                   // objects and lists in one upload: tiny ones by the million would eat the memory
const MAX_COMMAS = 60000;
const FRAME_CHECK = 50;                      // one frame in 50 is fully read
const RATE_LIMIT_MAX = 30;                   // uploads per IP and per minute (keep wrangler.toml in step)
const READ_LIMIT_MAX = 120;                  // reads per IP and per minute, wrong passwords included
const RATE_LIMIT_WINDOW_MS = 60 * 1000;
// Storage caps when wrangler.toml sets none. Anybody can upload, so they are what keeps the R2 bill bounded.
const DEFAULT_MAX_DAY_BYTES = 5_000_000_000;     // env.MAX_DAY_BYTES: filling the total takes 20 days at least
const DEFAULT_MAX_TOTAL_BYTES = 100_000_000_000; // env.MAX_TOTAL_BYTES: 100 GB of battles
const DEFAULT_MAX_DB_BYTES = 450_000_000;        // env.MAX_DB_BYTES: the list of battles, in a D1 database of 500 MB
const DEFAULT_MAX_DAY_UPLOADS = 8000;            // env.MAX_DAY_UPLOADS: D1 takes 100,000 row writes a day, about 10 per battle
const ROW_BYTES = 2000;                      // names, numbers and indexes of one battle, on top of its file and decks
const SOURCE_SHARE = 0.2;                    // one source never gets more than this part of a day (kept in memory only)
const SHA64_RE = /^[0-9a-f]{64}$/;
// Every character real frames use. No backslash, so a field name cannot be hidden behind \u escapes; no HTML either.
const ODD_CHAR_RE = /[^\w\s{}[\]:,."+-]/;
const PERSONAL_RE = /"(?:accountId|localAccountId|attestation|pid"|playerName|playerTag|clanName|clanTag)/;

// Built-in public TowerBench / Light AI model SHA-256 allowlist (extendable via env.PUBLIC_MODELS CSV).
// The name is the one stored: the sender's own name for its model is never kept.
const DEFAULT_PUBLIC_MODELS = new Map([
  ["8c1da4ec171a65178de97de8ede12ed700844dafec3ca6af14d22dc60c38e3ba", "v7_upd_300.pt"],                 // Light Probe v7
  ["67ed18a6e3f9451a1085952b5b9c02341ef2b76dcf6d301b76cd8bf91777eb1c", "v3_upd_300.pt"],                 // Light Probe v3
  ["36f75c62d2ff4cbf57b8fb54e49582d0c135916ccdc56264004c8431056f6da6", "golemsmash_s90.onnx"],           // GolemSmash v3
  ["c18d6988a061694575f7752b5d85b02efb68a508649cd44c5929c9bf5526d95c", "golemsmash_v2.onnx"],            // GolemSmash v2
  ["8553771c3d9bf231cba6f3b5c396ee3f4988f56d858e7ad414d32f3da4031514", "model.onnx"],                    // GolemSmash v1
  ["eb93bd3b44cefc18a059682aff80e82b435087bab05e46120e83e60eed90fef5", "ppo_step724051358.pt"],          // cr-rl PPO
  ["fd47990ac1b7620fdaa033c85b44c00013dc872886dafeb0ca46471e59847683", "bc_v2_ft3.pt"],                  // cr-rl BC
  ["a0d98905dcdb51c50def569b33c96351b5f7ce6d17078ef439e19d7ac75ac0b3", "PlanC-EntityV2-106780410.pt"],   // Plan C
  ["bae7ce0d1844835ef3d23a3d1c50fb1904f0fe83687a3a8293a01549ec49d676", "Kylmaro-PlanC-u280.pt"],         // Kylmaro Plan C
  ["59d9221f90a27f2e9ba860c8e954569c8e239b1f844aafd80478416a292de770", "buttercup-e8.pt"],               // Buttercup
  ["b6cdfdbeb722ad5202749f63187d874ef12c1113d7c7d38af689fc4946186514", "mastermind_v1.pt"],              // Mastermind v1
]);

const COMMON_HEADERS = {
  "X-Content-Type-Options": "nosniff",
  "Referrer-Policy": "no-referrer",
  "Cache-Control": "no-store",
  "Strict-Transport-Security": "max-age=31536000",
};

class Refused extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

// ---------------------------------------------------------------- rate limit
const _rlBuckets = new Map();

/** One IPv6 customer owns a whole /64 (4 groups), often a /48 (3 groups): count it as one source. */
function sourceKey(request, groups = 4) {
  const ip = request.headers.get("CF-Connecting-IP") || "anon";
  if (!ip.includes(":")) return ip;
  const [head, tail] = ip.toLowerCase().split("::");
  const a = head ? head.split(":") : [];
  if (tail !== undefined) {
    const b = tail ? tail.split(":") : [];
    while (a.length + b.length < 8) a.push("0");
    a.push(...b);
  }
  return a.slice(0, groups).map((g) => g.replace(/^0+(?=.)/, "")).join(":");
}

async function allowed(request, binding, name, max) {
  if (binding) return (await binding.limit({ key: sourceKey(request) })).success;
  const key = name + " " + sourceKey(request);
  // No binding: per-instance counter, weaker (each Worker instance counts on its own).
  const now = Date.now();
  if (_rlBuckets.size > 5000) {
    for (const [k, v] of _rlBuckets) if (now - v[v.length - 1] > RATE_LIMIT_WINDOW_MS) _rlBuckets.delete(k);
    if (_rlBuckets.size > 5000) _rlBuckets.clear();      // never lock new players out because of many addresses
  }
  const arr = (_rlBuckets.get(key) || []).filter((t) => now - t < RATE_LIMIT_WINDOW_MS);
  if (arr.length >= max) return false;
  arr.push(now);
  _rlBuckets.set(key, arr);
  return true;
}

/** Bytes and battles one source sent today, in this instance's memory: one PC cannot use up everybody's day. */
const _dayUse = { day: "", salt: "", by: new Map() };

async function sourceUse(request, today) {
  if (_dayUse.day !== today) {
    _dayUse.day = today;
    _dayUse.salt = hex(crypto.getRandomValues(new Uint8Array(16)));
    _dayUse.by.clear();
  }
  const key = await sha256Hex(_dayUse.salt + sourceKey(request, 3));
  let use = _dayUse.by.get(key);
  if (!use) {
    if (_dayUse.by.size >= 20000) _dayUse.by.clear();
    use = { bytes: 0, uploads: 0 };
    _dayUse.by.set(key, use);
  }
  return use;
}

// ---------------------------------------------------------------- small helpers
const _remoteModels = { url: "", at: 0, map: new Map() };
const REMOTE_MODELS_TTL_MS = 15 * 60 * 1000;

async function publicModelMap(env) {
  const map = new Map(DEFAULT_PUBLIC_MODELS);
  const rawUrls = typeof env.PUBLIC_MODELS_URL === "string" ? env.PUBLIC_MODELS_URL.trim() : "";
  const urls = rawUrls.split(",").map((s) => s.trim()).filter((s) => s.startsWith("https://"));
  if (urls.length) {
    const now = Date.now();
    if (_remoteModels.url !== rawUrls || now - _remoteModels.at > REMOTE_MODELS_TTL_MS) {
      let loaded = false;
      for (const url of urls) {
        try {
          const res = await fetch(url, {
            headers: { "User-Agent": "LightAI-Telemetry/1", Accept: "application/json" },
            cf: { cacheTtl: 900, cacheEverything: true },
          });
          if (!res.ok) continue;
          const data = await res.json();
          const fresh = new Map();
          if (data && typeof data.sha256 === "object" && !Array.isArray(data.sha256)) {
            for (const [k, v] of Object.entries(data.sha256)) {
              const h = k.trim().toLowerCase();
              if (SHA64_RE.test(h)) {
                const label = v && typeof v === "object" ? strOrNull(v.id || v.name) : null;
                fresh.set(h, label);
              }
            }
          }
          if (fresh.size) {
            _remoteModels.url = rawUrls;
            _remoteModels.at = now;
            _remoteModels.map = fresh;
            loaded = true;
            break;
          }
        } catch (_e) {
          // Try next fallback URL.
        }
      }
      if (!loaded) {
        _remoteModels.url = rawUrls;
        _remoteModels.at = now - REMOTE_MODELS_TTL_MS + 60_000;
      }
    }
    for (const [h, label] of _remoteModels.map) if (!map.has(h)) map.set(h, label);
  }
  if (typeof env.PUBLIC_MODELS === "string") {
    for (const part of env.PUBLIC_MODELS.split(/[,\s]+/)) {
      const h = part.trim().toLowerCase();
      if (SHA64_RE.test(h) && !map.has(h)) map.set(h, null);
    }
  }
  return map;
}

function jsonResp(status, body, extra = {}) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { ...COMMON_HEADERS, "Content-Type": "application/json", ...extra },
  });
}

async function sha256Bytes(text) {
  return new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(text)));
}

function hex(bytes) {
  return [...bytes].map((b) => b.toString(16).padStart(2, "0")).join("");
}

async function sha256Hex(text) {
  return hex(await sha256Bytes(text));
}

/** True when `bytes` holds more than `max` of these characters. */
function moreThan(bytes, chars, max) {
  let n = 0;
  for (const c of chars) {
    const code = c.charCodeAt(0);
    for (let at = bytes.indexOf(code); at !== -1; at = bytes.indexOf(code, at + 1)) if (++n > max) return true;
  }
  return false;
}

/** Header only (never the address: it ends up in histories and logs), closed when no secret is set.
 * Supports comma-separated tokens (each >= 16 chars) so each reader can be revoked independently. */
async function checkReadAuth(request, env) {
  if (typeof env.READ_TOKEN !== "string") return false;
  const tokens = env.READ_TOKEN.split(",").map((s) => s.trim()).filter((s) => s.length >= 16);
  if (!tokens.length) return false;
  const auth = request.headers.get("Authorization") || "";
  const tok = request.headers.get("X-Read-Token") || (/^bearer /i.test(auth) ? auth.slice(7).trim() : "");
  if (!tok) return false;
  const a = await sha256Bytes(tok);
  let ok = false;
  for (const t of tokens) {
    const b = await sha256Bytes(t);
    let diff = 0;
    for (let i = 0; i < a.length; i++) diff |= a[i] ^ b[i];   // same time whatever the first wrong letter
    if (diff === 0) ok = true;
  }
  return ok;
}

/** Read a stream, stopping as soon as it goes over `max` bytes. */
async function readCapped(stream, max) {
  const chunks = [];
  let size = 0;
  const reader = stream.getReader();
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    size += value.byteLength;
    if (size > max) {
      reader.cancel().catch(() => {});
      throw new Refused(413, "payload too large");
    }
    chunks.push(value);
  }
  const out = new Uint8Array(size);
  let at = 0;
  for (const c of chunks) {
    out.set(c, at);
    at += c.byteLength;
  }
  return out;
}

function decompress(bytes, format) {
  return new Blob([bytes]).stream().pipeThrough(new DecompressionStream(format));
}

async function gzipText(text) {
  const stream = new Blob([text]).stream().pipeThrough(new CompressionStream("gzip"));
  return new Uint8Array(await new Response(stream).arrayBuffer());
}

function numOrNull(v) {
  return typeof v === "number" && Math.abs(v) <= 1e12 ? v : typeof v === "boolean" ? Number(v) : null;
}

// Everything else (ids, ticks, crowns, yes/no...) is a whole number.
const DECIMALS = new Set(["avg_elixir", "inference_ms_median", "obs_ms_median", "x", "y"]);

/** Names of cards, modes, models...: plain characters, 80 at most. */
function strOrNull(v) {
  if (typeof v !== "string" && typeof v !== "number") return null;
  const s = String(v).replace(/[^\w .:+()\-/]/g, "").slice(0, 80);
  return s.length > 0 ? s : null;
}

// ---------------------------------------------------------------- the stored copy, field by field
const MATCH_NUMBERS = [
  "arena_gid", "game_mode_gid", "mode_template_gid", "recorded_side", "deck0_complete", "deck1_complete",
  "winner", "crowns0", "crowns1", "terminated", "trophies0", "trophies1", "medals0", "medals1",
  "confirmed_plays", "failed_plays", "avg_elixir", "inference_ms_median", "obs_ms_median", "humanized_touch",
  "first_tick", "last_tick", "frames", "missing_ticks", "plays", "checkpoint_inferred",
];
const MATCH_STRINGS = [
  "format", "game", "arena", "mode", "game_mode", "mode_template", "recorded_by", "model_bridge",
  "game_version", "abi", "reader", "app_version", "sampling_mode",
];
const PLAY_NUMBERS = [
  "side", "tap_tick", "land_tick", "card_id", "deck_card_id", "deck_slot", "card_parameter", "x", "y",
  "play_number", "source_object_id",
];
const PLAY_STRINGS = ["kind", "card_name", "source"];
const CARD_NUMBERS = ["cardId", "cardParameter", "commandCardId", "cost", "deckSlot", "form", "observed"];
const CARD_STRINGS = ["name"];

function pick(o, numbers, strings) {
  const out = {};
  if (!o || typeof o !== "object") return out;
  for (const k of numbers) {
    if (!Object.hasOwn(o, k)) continue;
    const n = numOrNull(o[k]);
    out[k] = n === null || Number.isInteger(n) || DECIMALS.has(k) ? n : null;
  }
  for (const k of strings) if (Object.hasOwn(o, k)) out[k] = strOrNull(o[k]);
  return out;
}

function cleanDeck(d) {
  return Array.isArray(d) ? d.slice(0, 16).map((c) => pick(c, CARD_NUMBERS, CARD_STRINGS)) : null;
}

async function cleanMatch(m, env) {
  const out = { ...pick(m, MATCH_NUMBERS, MATCH_STRINGS), deck0: cleanDeck(m.deck0), deck1: cleanDeck(m.deck1) };
  const day = typeof m.recorded_on === "string" ? m.recorded_on : "";
  const at = /^\d{4}-\d\d-\d\d$/.test(day) ? Date.parse(day + "T00:00:00Z") : NaN;
  if (Number.isNaN(at) || new Date(at).toISOString().slice(0, 10) !== day) throw new Refused(400, "invalid recorded_on");
  // A PC whose clock is wrong still sends good battles: keep them, without a day that cannot be true.
  out.recorded_on = at >= Date.UTC(2025, 0, 1) && at <= Date.now() + 86_400_000 ? day : null;
  if (out.recorded_side !== 0 && out.recorded_side !== 1) throw new Refused(400, "invalid recorded_side");
  if (out.game && out.game !== "cr" && out.game !== "nulls") throw new Refused(400, "invalid game");
  const ranges = { trophies0: 1e6, trophies1: 1e6, medals0: 1e6, medals1: 1e6, crowns0: 3, crowns1: 3, winner: 1 };
  for (const [k, max] of Object.entries(ranges)) {
    if (m[k] != null && (out[k] === null || out[k] < (k === "winner" ? -1 : 0) || out[k] > max)) throw new Refused(400, `out-of-range ${k}`);
  }
  const ck = typeof m.checkpoint_sha256 === "string" ? m.checkpoint_sha256.toLowerCase() : "";
  if (out.recorded_by === "human") {
    out.checkpoint_sha256 = null;
  } else if (out.recorded_by && out.recorded_by.startsWith("ai:")) {
    const models = await publicModelMap(env);
    if (!SHA64_RE.test(ck) || !models.has(ck)) throw new Refused(400, "private/unrecognized model rejected");
    out.checkpoint_sha256 = ck;
    out.recorded_by = "ai:" + (models.get(ck) || "model-" + ck.slice(0, 12));
  } else {
    throw new Refused(400, "invalid recorded_by");
  }
  return out;
}

const TICK_RE = /^\{"(?:[^{}[\]]*,")?tick":(\d{1,9})[,}]/;   // the frame's own tick, near its start

function checkFrame(line, tick) {
  let f;
  try {
    f = JSON.parse(line);
  } catch (_e) {
    throw new Refused(400, "invalid frame JSON");
  }
  if (!f || typeof f !== "object" || !Number.isFinite(f.tick) || !Array.isArray(f.objects)) {
    throw new Refused(400, "malformed frame structure");
  }
  if (f.tick !== tick) throw new Refused(400, "malformed frame structure");
}

/** Decompress the frames as a stream: count them, look at each of them, refuse personal fields.
 * The id is the hash of the decompressed frames: the same battle compressed another way is still the same battle. */
async function checkFrames(b64) {
  let bytes;
  try {
    const bin = atob(b64);
    bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
  } catch (_e) {
    throw new Refused(400, "corrupt frames_b64");
  }
  if (Math.ceil(bytes.length / 3) * 4 !== b64.length) throw new Refused(400, "corrupt frames_b64");   // padding tricks
  const reader = decompress(bytes, "deflate").getReader();
  const dec = new TextDecoder();
  const digest = new crypto.DigestStream("SHA-256");
  digest.digest.catch(() => {});
  const hash = digest.getWriter();
  hash.closed.catch(() => {});
  let tail = "", carry = "", last = "", lines = 0, seen = 0, size = 0, tick = -Infinity;
  try {
    for (;;) {
      let step;
      try {
        step = await reader.read();
      } catch (_e) {
        throw new Refused(400, "corrupt frames_b64 zlib stream");
      }
      if (!step.done) {
        size += step.value.byteLength;
        if (size > MAX_FRAMES_JSON) throw new Refused(413, "frames too large");
        await hash.write(step.value);
      }
      // Only what just arrived is searched (with the end of the piece before, for a name cut in two): a very long
      // line is not read again for each piece.
      const fresh = step.done ? dec.decode() : dec.decode(step.value, { stream: true });
      if (ODD_CHAR_RE.test(fresh)) throw new Refused(400, "unexpected character in frames");
      if (PERSONAL_RE.test(tail + fresh)) throw new Refused(400, "personal field in frames");
      tail = (tail + fresh).slice(-24);
      if (!step.done && !fresh.includes("\n")) {
        carry += fresh;
        if (carry.length > MAX_LINE) throw new Refused(413, "frame too large");
        continue;
      }
      const parts = (carry + fresh).split("\n");
      carry = step.done ? "" : parts.pop();
      if (carry.length > MAX_LINE) throw new Refused(413, "frame too large");
      for (const line of parts) {
        if (++seen > MAX_LINES + 1) throw new Refused(413, "too many frames");     // empty lines count too
        if (!line) continue;
        const t = TICK_RE.exec(line.slice(0, 200));
        if (!t || !line.endsWith("}") || !line.includes('"objects":[')) throw new Refused(400, "malformed frame structure");
        if (Number(t[1]) < tick) throw new Refused(400, "non-monotonic frame ticks");
        tick = Number(t[1]);
        if (lines % FRAME_CHECK === 0) checkFrame(line, tick);
        last = line;
        lines++;
      }
      if (step.done) break;
    }
    if (lines < 20) throw new Refused(400, "too few frames (< 20)");
    checkFrame(last, tick);
    await hash.close();
    return { lines, sha: hex(new Uint8Array(await digest.digest)) };
  } catch (err) {
    hash.abort().catch(() => {});
    throw err;
  } finally {
    reader.cancel().catch(() => {});
  }
}

// ---------------------------------------------------------------- upload
function capOf(value, normal) {
  const n = value === undefined || value === null || String(value).trim() === "" ? NaN : Number(value);
  return n >= 0 ? n : normal;             // "0" closes the uploads
}

function caps(env) {
  return {
    day: capOf(env.MAX_DAY_BYTES, DEFAULT_MAX_DAY_BYTES),
    total: capOf(env.MAX_TOTAL_BYTES, DEFAULT_MAX_TOTAL_BYTES),
    uploads: capOf(env.MAX_DAY_UPLOADS, DEFAULT_MAX_DAY_UPLOADS),
    db: capOf(env.MAX_DB_BYTES, DEFAULT_MAX_DB_BYTES),
  };
}

const fileKey = (sha) => `battles/${sha}.json.gz`;

async function storageLeft(env, cap, today) {
  const rows = (await env.DB.prepare("SELECT day, uploads, bytes FROM usage WHERE day IN (?, 'total', 'db')").bind(today).all()).results || [];
  const used = Object.fromEntries(rows.map((r) => [r.day, r]));
  if ((used[today]?.uploads || 0) >= cap.uploads || (used.db?.bytes || 0) >= cap.db) return 0;
  return Math.min(cap.day - (used[today]?.bytes || 0), cap.total - (used.total?.bytes || 0));
}

const COLUMNS = [
  "recorded_on", "game", "arena", "arena_gid", "mode", "game_mode", "game_mode_gid", "mode_template",
  "mode_template_gid", "recorded_side", "recorded_by", "model_bridge", "checkpoint_sha256", "game_version", "abi",
  "reader", "app_version", "deck0", "deck1", "deck0_complete", "deck1_complete", "winner", "crowns0", "crowns1",
  "terminated", "trophies0", "trophies1", "medals0", "medals1", "sampling_mode", "confirmed_plays", "failed_plays",
  "avg_elixir", "inference_ms_median", "obs_ms_median", "humanized_touch", "first_tick", "last_tick", "frames",
  "missing_ticks",
];

async function receive(request, env) {
  if (!(await allowed(request, env.UPLOAD_LIMIT, "upload", RATE_LIMIT_MAX))) {
    return jsonResp(429, { ok: false, error: "rate limit exceeded" }, { "Retry-After": "60" });
  }
  // A web page of another site cannot send this type without asking first (no CORS answer here).
  if (!/^application\/json\b/i.test(request.headers.get("Content-Type") || "")) throw new Refused(415, "JSON only");
  if (Number(request.headers.get("Content-Length") || 0) > MAX_BYTES) throw new Refused(413, "payload too large");
  if (!request.body) throw new Refused(400, "empty body");
  if (!env.BUCKET) return jsonResp(503, { ok: false, error: "file storage not set up" });
  const today = new Date().toISOString().slice(0, 10);
  const cap = caps(env);
  if (Math.min(cap.day, cap.total, cap.uploads, cap.db) <= 0) return jsonResp(507, { ok: false, error: "storage full" });
  const use = await sourceUse(request, today);
  if (use.bytes >= cap.day * SOURCE_SHARE || use.uploads >= cap.uploads * SOURCE_SHARE) {
    return jsonResp(429, { ok: false, error: "enough for today" }, { "Retry-After": "600" });
  }
  // Counted now, so that many uploads at once cannot all pass; refused uploads count too, they cost work.
  const asked = Number(request.headers.get("Content-Length")) || MAX_BYTES;
  const kept = { bytes: 0 };
  use.uploads += 1;
  use.bytes += asked;
  try {
    return await store(request, env, today, cap, kept);
  } finally {
    use.bytes += kept.bytes - asked;
  }
}

async function store(request, env, today, cap, kept) {
  const left = await storageLeft(env, cap, today);
  if (left <= 0) return jsonResp(507, { ok: false, error: "storage full" });

  let raw = await readCapped(request.body, MAX_BYTES);
  let payload;
  try {
    if ((request.headers.get("Content-Encoding") || "").toLowerCase() === "gzip") {
      raw = await readCapped(decompress(raw, "gzip"), MAX_JSON);
    }
    if (moreThan(raw, "{[", MAX_BRACKETS) || moreThan(raw, ",", MAX_COMMAS)) throw new Refused(413, "payload too large");
    payload = JSON.parse(new TextDecoder().decode(raw));
  } catch (err) {
    if (err instanceof Refused) throw err;
    throw new Refused(400, "invalid JSON");
  }
  const m = payload && payload.match;
  if (!m || typeof m !== "object") throw new Refused(400, "missing 'match' object");
  if (typeof payload.frames_b64 !== "string" || !payload.frames_b64) throw new Refused(400, "missing frames_b64");
  if (payload.frames_encoding !== "jsonl+zlib") throw new Refused(400, "unknown frames_encoding");
  if (payload.plays != null && (!Array.isArray(payload.plays) || payload.plays.length > MAX_PLAYS)) {
    throw new Refused(400, "invalid plays");
  }
  const match = await cleanMatch(m, env);

  // The id is worked out here: a sender cannot choose it to block or replace someone else's battle.
  const { lines, sha } = await checkFrames(payload.frames_b64);
  if (await env.DB.prepare("SELECT 1 FROM replays WHERE replay_sha256 = ?").bind(sha).first()) {
    return jsonResp(200, { ok: true, id: sha, duplicate: true });
  }
  match.frames = lines;
  const plays = (payload.plays || []).map((p) => pick(p, PLAY_NUMBERS, PLAY_STRINGS));
  const blob = await gzipText(JSON.stringify({
    schema: "light-replay-telemetry.v1", match, plays,
    frames_encoding: "jsonl+zlib", frames_b64: payload.frames_b64, replay_sha256: sha,
  }));
  if (blob.byteLength > MAX_BYTES) throw new Refused(413, "payload too large");
  const values = COLUMNS.map((k) => {
    const v = match[k];
    return v === undefined || v === null ? null : typeof v === "object" ? JSON.stringify(v) : v;
  });
  // What the battle takes in the database, then with its file (recount.sql uses the same sums).
  const row = JSON.stringify(match.deck0).length + JSON.stringify(match.deck1).length + ROW_BYTES;
  const size = blob.byteLength + row;
  if (size > left) return jsonResp(507, { ok: false, error: "storage full" });
  // Written down before the file is saved: if anything stops half-way, or a battle is deleted by hand, the nightly
  // clean-up finds a file without its battle and removes it.
  await env.DB.prepare(
    "INSERT INTO replay_files (replay_sha256, saved_on, bytes) VALUES (?, ?, ?)" +
    " ON CONFLICT(replay_sha256) DO UPDATE SET saved_on = excluded.saved_on, bytes = excluded.bytes"
  ).bind(sha, today, blob.byteLength).run();
  await env.BUCKET.put(fileKey(sha), blob);
  const addUsage = (day, bytes) => env.DB.prepare(
    "INSERT INTO usage (day, uploads, bytes) VALUES (?, 1, ?)" +
    " ON CONFLICT(day) DO UPDATE SET uploads = uploads + 1, bytes = bytes + excluded.bytes"
  ).bind(day, bytes);
  try {
    await env.DB.batch([
      env.DB.prepare(
        `INSERT INTO replays (replay_sha256, received_on, ${COLUMNS.join(", ")}, plays_count, has_frames)` +
        ` VALUES (${Array(COLUMNS.length + 4).fill("?").join(",")})`
      ).bind(sha, today, ...values, plays.length, 1),
      addUsage(today, size),
      addUsage("total", size),
      addUsage("db", row),
      // Many uploads at the same moment all saw room: this line fails (uploads cannot be NULL) once a cap is
      // passed, and a failed batch stores nothing.
      env.DB.prepare(
        "INSERT INTO usage (day, uploads, bytes) SELECT 'over', NULL, 0 FROM usage" +
        " WHERE (day = ? AND (bytes > ? OR uploads > ?)) OR (day = 'total' AND bytes > ?)" +
        " OR (day = 'db' AND bytes > ?)"
      ).bind(today, cap.day, cap.uploads, cap.total, cap.db),
    ]);
  } catch (err) {
    if (/NOT NULL constraint.*usage\.uploads/i.test(String(err && err.message))) {
      return jsonResp(507, { ok: false, error: "storage full" });
    }
    if (/UNIQUE constraint/i.test(String(err && err.message))) {      // the same battle sent twice at once
      return jsonResp(200, { ok: true, id: sha, duplicate: true });
    }
    throw err;
  }
  kept.bytes = size;
  return jsonResp(200, { ok: true, id: sha, duplicate: false });
}

// ---------------------------------------------------------------- read (token)
async function stats(env) {
  const count = async (col) => {
    const rows = await env.DB.prepare(`SELECT ${col} AS k, COUNT(*) AS n FROM replays GROUP BY k`).all();
    return Object.fromEntries((rows.results || []).map((r) => [r.k, r.n]));
  };
  const total = await env.DB.prepare("SELECT COUNT(*) AS n FROM replays").first();
  return jsonResp(200, {
    ok: true,
    total_replays: total ? total.n : 0,
    by_mode: await count("COALESCE(mode, game_mode, 'unknown')"),
    by_model: await count("COALESCE(recorded_by, 'unknown')"),
  });
}

async function list(url, env) {
  const asked = Math.floor(Number(url.searchParams.get("limit") || 100));
  const limit = Number.isFinite(asked) ? Math.min(500, Math.max(1, asked)) : 100;
  const from = Math.floor(Number(url.searchParams.get("before") || 0));
  const before = Number.isFinite(from) && from > 0 ? from : 2 ** 50;
  const rows = (await env.DB.prepare("SELECT rowid AS seq, * FROM replays WHERE rowid < ? ORDER BY rowid DESC LIMIT ?")
    .bind(before, limit).all()).results || [];
  // Older battles: the same address with &before=<next>.
  return jsonResp(200, { ok: true, count: rows.length, next: rows.length === limit ? rows.at(-1).seq : null, replays: rows });
}

async function one(sha, env) {
  if (!/^[\w-]{1,64}$/.test(sha)) return jsonResp(404, { ok: false, error: "not found" });
  let file = null;
  const known = await env.DB.prepare("SELECT 1 FROM replays WHERE replay_sha256 = ?").bind(sha).first();
  if (known && env.BUCKET) file = (await env.BUCKET.get(fileKey(sha)))?.body;
  if (known && !file) {                      // battles received before R2 are still in the database
    const old = await env.DB.prepare("SELECT payload_gz FROM replay_blobs WHERE replay_sha256 = ?").bind(sha).first();
    if (old && old.payload_gz) file = new Uint8Array(old.payload_gz);
  }
  if (!file) return jsonResp(404, { ok: false, error: "not found" });
  return new Response(file, {
    status: 200,
    encodeBody: "manual",                    // already gzipped: without this Cloudflare compresses it again
    headers: { ...COMMON_HEADERS, "Content-Type": "application/json", "Content-Encoding": "gzip" },
  });
}

/** Once a night: remove the files whose battle is not in the list (deleted by hand, or an upload cut half-way).
 * Today's are left alone, one may be arriving right now. */
async function cleanUp(env) {
  const today = new Date().toISOString().slice(0, 10);
  const lost = "saved_on < ? AND NOT EXISTS (SELECT 1 FROM replays r WHERE r.replay_sha256 = replay_files.replay_sha256)";
  for (let round = 0; round < 10; round++) {
    const rows = (await env.DB.prepare(
      `SELECT replay_sha256 AS sha FROM replay_files WHERE ${lost} ORDER BY replay_sha256 LIMIT 1000`
    ).bind(today).all()).results || [];
    if (!rows.length) return;
    await env.BUCKET.delete(rows.map((r) => fileKey(r.sha)));       // 1000 at most in one call
    await env.DB.prepare(`DELETE FROM replay_files WHERE ${lost} AND replay_sha256 <= ?`).bind(today, rows.at(-1).sha).run();
  }
}

function explorer() {
  const nonce = btoa(String.fromCharCode(...crypto.getRandomValues(new Uint8Array(18))));
  return new Response(EXPLORER_HTML.replace("<script>", `<script nonce="${nonce}">`), {
    status: 200,
    headers: {
      ...COMMON_HEADERS,
      "Content-Type": "text/html; charset=utf-8",
      "Content-Security-Policy":
        `default-src 'none'; script-src 'nonce-${nonce}'; style-src 'unsafe-inline'; connect-src 'self';` +
        " base-uri 'none'; form-action 'none'; frame-ancestors 'none'",
    },
  });
}

async function route(request, env) {
  const url = new URL(request.url);
  const path = url.pathname;
  if (url.protocol === "http:" && !["localhost", "127.0.0.1"].includes(url.hostname)) {
    return jsonResp(403, { ok: false, error: "https only" });
  }
  if (request.method === "POST" && path === "/v1/replays") return receive(request, env);
  if (request.method !== "GET") return jsonResp(404, { ok: false, error: "not found" });
  if (path === "/" || path === "/index.html") return explorer();
  if (path === "/health") return jsonResp(200, { ok: true });
  if (path === "/v1/public-models") return jsonResp(200, { ok: true, sha256: [...(await publicModelMap(env)).keys()] });
  if (path === "/v1/stats" || path === "/v1/replays" || path.startsWith("/v1/replays/")) {
    if (!(await allowed(request, env.READ_LIMIT, "read", READ_LIMIT_MAX))) {
      return jsonResp(429, { ok: false, error: "rate limit exceeded" }, { "Retry-After": "60" });
    }
    if (!(await checkReadAuth(request, env))) return jsonResp(401, { ok: false, error: "unauthorized" });
    if (path === "/v1/stats") return stats(env);
    if (path === "/v1/replays") return list(url, env);
    return one(path.slice("/v1/replays/".length), env);
  }
  return jsonResp(404, { ok: false, error: "not found" });
}

export default {
  async scheduled(_event, env) {
    await cleanUp(env);
  },
  async fetch(request, env) {
    try {
      return await route(request, env);
    } catch (err) {
      if (err instanceof Refused) return jsonResp(err.status, { ok: false, error: err.message });
      console.error("internal error:", err && err.message);   // details stay on the server
      return jsonResp(500, { ok: false, error: "internal error" });
    }
  },
};
