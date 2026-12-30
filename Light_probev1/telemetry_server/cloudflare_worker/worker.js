/**
 * Cloudflare Worker + D1 (battle list) + R2 (battle files) ingestion endpoint for Light AI opt-in replay telemetry.
 *
 * Privacy & safety:
 *   - No IP address or IP hash is stored in D1 or written to logs. The IP is the key of the rate limits, kept in
 *     memory by Cloudflare for a minute. The share of a day one source may use is counted under a scrambled key
 *     (random salt that never leaves this instance's memory), for that day at most.
 *   - No exact timestamps stored (date YYYY-MM-DD only).
 *   - Players online (POST /v1/online): a random number made by the app each time it opens, its version, playing or
 *     not, and a 5-minute mark. No IP address, no link with the battles, removed the night after.
 *   - Uploads are public, so nothing in them is trusted: size caps before and after decompression, a stored
 *     copy rebuilt from a fixed list of fields, an id worked out here, daily and total storage caps.
 *   - The R2 bucket stays private: a battle is only read through this Worker, with the token.
 *   - Read endpoints need the READ_TOKEN secret, in a header only. Without that secret they stay closed.
 *   - Public model allowlist served at GET /v1/public-models so new TowerBench models
 *     can be tracked without a client update (private models are never uploaded). It is the built-in list plus two
 *     public lists read online (see publicModels). They can only add models, and SF-Net is always left out.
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

// Built-in public TowerBench / Light AI model SHA-256 allowlist (extendable via env.PUBLIC_MODELS CSV and the online lists).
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
  ["8d2cb3658615f3edbee77e044957ae5ea7029a9363f58a1c6c3f6623f2b5f44a", "CRYPtonite-v0.5.onnx"],          // CRYPtonite v0.5
  ["7e237ef08dac2227ea7584c965257794314b90d7a912cd54c4a360ad7abfad08", "CRYPtonite-v0.6.onnx"],          // CRYPtonite v0.6
]);

// Never accepted, whatever a list says: SF-Net stays private (its author's condition), and TowerBench lists it.
const PRIVATE_MODELS = new Set(["517176ed7949297c798b8bb8fd4b786d5758f0609899f2a92ce978139b77b500"]);
const isPrivateName = (...names) =>
  names.some((n) => typeof n === "string" && n.toLowerCase().replace(/[^a-z0-9]/g, "").includes("sfnet"));

const LIST_MAX_BYTES = 512 * 1024;           // an online list (11 KB and 13 KB in December 2026)
const LIST_MAX_MODELS = 1000;
const LIST_TIMEOUT_MS = 3000;                // for one address, answer included
const LIST_TTL_MS = 15 * 60 * 1000;
const LIST_RETRY_MS = 60 * 1000;             // after a failure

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
    use = { bytes: 0, uploads: 0, online: 0 };
    _dayUse.by.set(key, use);
  }
  return use;
}

// ---------------------------------------------------------------- small helpers
/** TowerBench's public_models.json: {"sha256": {"<hash>": {"id": ..., "name": ...}}}. */
function towerBenchModels(text) {
  const out = new Map();
  const listed = JSON.parse(text)?.sha256;
  if (!listed || typeof listed !== "object" || Array.isArray(listed)) return out;
  for (const [key, v] of Object.entries(listed).slice(0, LIST_MAX_MODELS)) {
    const h = key.trim().toLowerCase();
    if (SHA64_RE.test(h) && !isPrivateName(v?.id, v?.name, v?.url)) out.set(h, strOrNull(v?.id) || strOrNull(v?.name));
  }
  return out;
}

/** Light AI's own model_catalog.py, read as plain text: only the hashes of its battle models are taken. */
function catalogModels(text) {
  const out = new Map();
  for (const part of text.replace(/^[ \t]*#.*$/gm, "").split("}")) {
    const entry = part.slice(part.lastIndexOf("{") + 1);
    const h = /"sha256": ?"([0-9a-f]{64})"/.exec(entry);
    if (h && entry.includes('"bridge_tag"') && !isPrivateName(entry) && out.size < LIST_MAX_MODELS) out.set(h[1], null);
  }
  return out;
}

/** The first of these addresses (from the settings, never from a request) that gives a usable list, or null. */
async function readList(urls, parse) {
  for (const url of urls.split(",").map((s) => s.trim())) {
    if (!url.startsWith("https://")) continue;
    try {
      const res = await fetch(url, {
        headers: { "User-Agent": "LightAI-Telemetry/1" },
        redirect: "manual",                  // a list that moved is a failure: nothing chooses another address for us
        signal: AbortSignal.timeout(LIST_TIMEOUT_MS),
      });
      if (res.status !== 200 || !res.body) {
        res.body?.cancel().catch(() => {});
        continue;
      }
      const found = parse(new TextDecoder().decode(await readCapped(res.body, LIST_MAX_BYTES)));
      if (found.size) return found;          // an empty list is a mistake, not "no model is public any more"
    } catch (_e) {
      // Down, slow, too big or not a list: next address.
    }
  }
  return null;
}

const _lists = new Map();                    // addresses -> { map, next }, in this instance's memory

/** Kept for LIST_TTL_MS. If it cannot be read again, the last good one stays. null: never read so far. */
async function onlineList(urls, parse) {
  let l = _lists.get(urls);
  if (!l) _lists.set(urls, l = { map: null, next: 0 });
  if (Date.now() < l.next) return l.map;
  // One request reads it again, the others go on with the list they have. (They cannot wait for that one: on
  // Cloudflare a request must not depend on another request's connection.)
  if (l.map) l.next = Date.now() + LIST_RETRY_MS;
  const fresh = await readList(urls, parse);
  if (fresh) l.map = fresh;
  l.next = Date.now() + (fresh ? LIST_TTL_MS : LIST_RETRY_MS);
  return l.map;
}

/** Every public model, hash -> name. `complete` is false when an online list could never be read. */
async function publicModels(env) {
  const map = new Map(DEFAULT_PUBLIC_MODELS);
  // Both are read, so that TowerBench and Light AI can each add a model, even when the other one is down.
  const lists = await Promise.all([[env.PUBLIC_MODELS_URL, towerBenchModels], [env.MODEL_CATALOG_URL, catalogModels]]
    .filter(([urls]) => typeof urls === "string" && urls.trim())
    .map(([urls, parse]) => onlineList(urls, parse)));
  for (const l of lists) for (const [h, name] of l || []) if (!map.get(h)) map.set(h, name);
  if (typeof env.PUBLIC_MODELS === "string") {
    for (const part of env.PUBLIC_MODELS.split(/[,\s]+/)) {
      const h = part.trim().toLowerCase();
      if (SHA64_RE.test(h) && !map.has(h)) map.set(h, null);
    }
  }
  for (const h of PRIVATE_MODELS) map.delete(h);
  return { map, complete: !lists.includes(null) };
}

/** The stored name of the model that played, or a refusal when it is not public. */
async function modelName(ck, env) {
  if (!SHA64_RE.test(ck) || PRIVATE_MODELS.has(ck)) throw new Refused(400, "private/unrecognized model rejected");
  if (DEFAULT_PUBLIC_MODELS.has(ck)) return DEFAULT_PUBLIC_MODELS.get(ck);    // no need to wait for the online lists
  const { map, complete } = await publicModels(env);
  // "Later", not "no": Light AI puts a refused battle aside for a month.
  if (!map.has(ck) && !complete) throw new Refused(503, "model list not available, try again later");
  // 409: tried again at the next start. A new model can be in Light AI before it is in the online lists.
  if (!map.has(ck)) throw new Refused(409, "private/unrecognized model rejected");
  return map.get(ck) || "model-" + ck.slice(0, 12);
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
 * READ_TOKEN holds one token per reader, comma separated, so each can be taken back alone. Under 16 characters: ignored. */
async function checkReadAuth(request, env) {
  const tokens = String(env.READ_TOKEN ?? "").split(",").map((s) => s.trim()).filter((s) => s.length >= 16);
  const auth = request.headers.get("Authorization") || "";
  const tok = request.headers.get("X-Read-Token") || (/^bearer /i.test(auth) ? auth.slice(7).trim() : "");
  const a = await sha256Bytes(tok);
  let ok = false;
  for (const t of tokens) {                                   // all of them, whichever is the right one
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
  if (PRIVATE_MODELS.has(ck) || isPrivateName(m.recorded_by, m.model_bridge)) throw new Refused(400, "private/unrecognized model rejected");
  if (out.recorded_by === "human") {
    out.checkpoint_sha256 = null;
  } else if (out.recorded_by && out.recorded_by.startsWith("ai:")) {
    out.recorded_by = "ai:" + await modelName(ck, env);
    out.checkpoint_sha256 = ck;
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
const ONLINE_STEP_MS = 5 * 60_000;           // the only time kept with a signal
const ONLINE_STEPS = 3;                      // the app sends one every 10 minutes: online = heard in the last 15 to 20
const ONLINE_TTL_MS = 60_000;
const ONLINE_LIMIT_MAX = 10;                 // signals per IP and per minute (keep wrangler.toml in step)
const ONLINE_SOURCE_DAY = 3000;              // one source, one day: about 20 PCs open day and night
const ONLINE_DAY = 40000;                    // one instance, one day: D1 takes 100,000 row writes, the battles need most
const onlineKept = new WeakMap();
const _onlineDay = { day: "", n: 0 };

/** One more Light AI is open. Anybody can send this, so the count is only a good guess. */
async function heartbeat(request, env) {
  const slow = (s) => jsonResp(429, { ok: false, error: "rate limit exceeded" }, { "Retry-After": s });
  if (!(await allowed(request, env.ONLINE_LIMIT, "online", ONLINE_LIMIT_MAX))) return slow("60");
  if (!/^application\/json\b/i.test(request.headers.get("Content-Type") || "")) throw new Refused(415, "JSON only");
  if (!request.body) throw new Refused(400, "empty body");
  let m;
  try {
    m = JSON.parse(new TextDecoder().decode(await readCapped(request.body, 300)));
  } catch (err) {
    throw err instanceof Refused ? err : new Refused(400, "bad signal");
  }
  if (!m || typeof m.id !== "string" || !/^[0-9a-f]{32}$/.test(m.id) || typeof m.playing !== "boolean" ||
      typeof m.version !== "string" || !/^\d{1,3}\.\d{1,3}\.\d{1,3}$/.test(m.version)) throw new Refused(400, "bad signal");
  const today = new Date().toISOString().slice(0, 10);
  const use = await sourceUse(request, today);
  if (_onlineDay.day !== today) Object.assign(_onlineDay, { day: today, n: 0 });
  if (use.online >= ONLINE_SOURCE_DAY || _onlineDay.n >= ONLINE_DAY) return slow("3600");
  use.online += 1;
  _onlineDay.n += 1;
  await env.DB.prepare(
    "INSERT INTO online (id, seen, version, playing) VALUES (?, ?, ?, ?) " +
    "ON CONFLICT(id) DO UPDATE SET seen = excluded.seen, version = excluded.version, playing = excluded.playing"
  ).bind(m.id, Math.floor(Date.now() / ONLINE_STEP_MS), m.version, m.playing ? 1 : 0).run();
  return jsonResp(200, { ok: true, online: Math.max(1, (await online(env)).online) });      // saves the app a second request
}

/** {online, playing, by_version}. Everybody may read `online` (Light AI shows it), the rest needs the token. */
async function online(env) {
  const kept = onlineKept.get(env.DB);
  if (kept && Date.now() - kept.at < ONLINE_TTL_MS) return kept.body;
  const rows = (await env.DB.prepare(
    "SELECT version, COUNT(*) AS n, SUM(playing) AS p FROM online WHERE seen >= ? GROUP BY version ORDER BY version"
  ).bind(Math.floor(Date.now() / ONLINE_STEP_MS) - ONLINE_STEPS).all()).results || [];
  const body = {
    ok: true,
    online: rows.reduce((a, r) => a + r.n, 0),
    playing: rows.reduce((a, r) => a + r.p, 0),
    by_version: Object.fromEntries(rows.map((r) => [r.version, r.n])),
  };
  onlineKept.set(env.DB, { at: Date.now(), body });
  return body;
}

const HISTORY_TTL_MS = 5 * 60_000;
const historyKept = new WeakMap();

/** Every hour: save aggregate {online, playing} totals to online_history (archived forever, no PII). */
async function recordOnlineSnapshot(env, now = Date.now()) {
  const row = await env.DB.prepare(
    "SELECT COUNT(*) AS n, COALESCE(SUM(playing), 0) AS p FROM online WHERE seen >= ?"
  ).bind(Math.floor(now / ONLINE_STEP_MS) - ONLINE_STEPS).first();
  const ts = Math.floor(now / 3600_000) * 3600;
  await env.DB.prepare(
    "INSERT INTO online_history (ts, online, playing) VALUES (?, ?, ?) " +
    "ON CONFLICT(ts) DO UPDATE SET online = MAX(online_history.online, excluded.online), playing = MAX(online_history.playing, excluded.playing)"
  ).bind(ts, row ? row.n : 0, row ? row.p : 0).run();
}

/** Private archived online history for Explorer charts (hourly + daily rollups). */
async function onlineHistory(url, env) {
  const rawHours = Math.floor(Number(url.searchParams.get("hours") || 48));
  const hours = Number.isFinite(rawHours) ? Math.min(720, Math.max(1, rawHours)) : 48;
  const daysParam = (url.searchParams.get("days") || "30").toLowerCase();
  const days = daysParam === "all" || daysParam === "0" ? 0
    : (Number.isFinite(Number(daysParam)) ? Math.min(3650, Math.max(1, Math.floor(Number(daysParam)))) : 30);
  const key = `${hours}:${days}`;
  let byKey = historyKept.get(env.DB);
  if (!byKey) historyKept.set(env.DB, byKey = new Map());
  const kept = byKey.get(key);
  if (kept && Date.now() - kept.at < HISTORY_TTL_MS) return jsonResp(200, kept.body);
  const nowSec = Math.floor(Date.now() / 1000);
  const hourly = (await env.DB.prepare(
    "SELECT ts, online, playing FROM online_history WHERE ts >= ? ORDER BY ts ASC"
  ).bind(nowSec - hours * 3600).all()).results || [];
  const dailySql = days > 0
    ? "SELECT date(ts, 'unixepoch') AS day, ROUND(AVG(online), 1) AS avg_online, MAX(online) AS peak_online, " +
      "ROUND(AVG(playing), 1) AS avg_playing, MAX(playing) AS peak_playing, COUNT(*) AS samples " +
      "FROM online_history WHERE ts >= ? GROUP BY day ORDER BY day ASC"
    : "SELECT date(ts, 'unixepoch') AS day, ROUND(AVG(online), 1) AS avg_online, MAX(online) AS peak_online, " +
      "ROUND(AVG(playing), 1) AS avg_playing, MAX(playing) AS peak_playing, COUNT(*) AS samples " +
      "FROM online_history GROUP BY day ORDER BY day ASC";
  const dailyStmt = env.DB.prepare(dailySql);
  const daily = (await (days > 0 ? dailyStmt.bind(nowSec - days * 86400) : dailyStmt).all()).results || [];
  const current = await online(env);
  const body = { ok: true, current: { online: current.online, playing: current.playing, by_version: current.by_version }, hourly, daily };
  if (byKey.size > 32) byKey.clear();
  byKey.set(key, { at: Date.now(), body });
  return jsonResp(200, body);
}

const STATS_TTL_MS = 5 * 60_000;             // counting reads the whole table
const statsKept = new WeakMap();

async function stats(env) {
  const kept = statsKept.get(env.DB);
  if (kept && Date.now() - kept.at < STATS_TTL_MS) return jsonResp(200, kept.body);
  const count = async (col) => {
    const rows = await env.DB.prepare(`SELECT ${col} AS k, COUNT(*) AS n FROM replays GROUP BY k`).all();
    return Object.fromEntries((rows.results || []).map((r) => [r.k, r.n]));
  };
  const modelSql = (where) =>
    "SELECT COALESCE(recorded_by, 'unknown') AS model, COUNT(*) AS games, " +
    "SUM(CASE WHEN winner IS NOT NULL AND winner >= 0 AND winner = recorded_side THEN 1 ELSE 0 END) AS wins, " +
    "SUM(CASE WHEN winner IS NOT NULL AND winner >= 0 AND winner != recorded_side THEN 1 ELSE 0 END) AS losses, " +
    "SUM(CASE WHEN winner = -1 THEN 1 ELSE 0 END) AS draws, " +
    "ROUND(AVG(CASE WHEN recorded_side = 0 THEN trophies0 ELSE trophies1 END)) AS avg_trophies, " +
    "ROUND(AVG(CASE WHEN recorded_side = 0 THEN medals0 ELSE medals1 END)) AS avg_medals " +
    `FROM replays ${where} GROUP BY model ORDER BY games DESC`;
  const since7d = new Date(Date.now() - 7 * 86400_000).toISOString().slice(0, 10);
  const total = await env.DB.prepare("SELECT COUNT(*) AS n FROM replays").first();
  const [byMode, byModel, modelAll, model7d] = await Promise.all([
    count("COALESCE(mode, game_mode, 'unknown')"),
    count("COALESCE(recorded_by, 'unknown')"),
    env.DB.prepare(modelSql("")).all(),
    env.DB.prepare(modelSql("WHERE COALESCE(recorded_on, received_on) >= ?")).bind(since7d).all(),
  ]);
  const body = {
    ok: true,
    total_replays: total ? total.n : 0,
    by_mode: byMode,
    by_model: byModel,
    model_stats: modelAll.results || [],
    model_stats_7d: model7d.results || [],
  };
  statsKept.set(env.DB, { at: Date.now(), body });
  return jsonResp(200, body);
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
  // The counter has its own address. The battles are not served there.
  if (url.hostname.startsWith("presence.") && path !== "/v1/online" && path !== "/health") {
    return jsonResp(404, { ok: false, error: "not found" });
  }
  if (request.method === "POST" && path === "/v1/replays") return receive(request, env);
  if (request.method === "POST" && path === "/v1/online") return heartbeat(request, env);
  if (request.method !== "GET") return jsonResp(404, { ok: false, error: "not found" });
  if (path === "/" || path === "/index.html") return explorer();
  if (path === "/health") return jsonResp(200, { ok: true });
  if (path === "/v1/public-models" || path === "/v1/stats" || path === "/v1/online" || path === "/v1/online/history" || path === "/v1/replays" || path.startsWith("/v1/replays/")) {
    if (!(await allowed(request, env.READ_LIMIT, "read", READ_LIMIT_MAX))) {
      return jsonResp(429, { ok: false, error: "rate limit exceeded" }, { "Retry-After": "60" });
    }
    if (path === "/v1/public-models") return jsonResp(200, { ok: true, sha256: [...(await publicModels(env)).map.keys()] });
    const reader = await checkReadAuth(request, env);
    if (path === "/v1/online") {
      const all = await online(env);
      return jsonResp(200, reader ? all : { ok: true, online: all.online });
    }
    if (!reader) return jsonResp(401, { ok: false, error: "unauthorized" });
    if (path === "/v1/online/history") return onlineHistory(url, env);
    if (path === "/v1/stats") return stats(env);
    if (path === "/v1/replays") return list(url, env);
    return one(path.slice("/v1/replays/".length), env);
  }
  return jsonResp(404, { ok: false, error: "not found" });
}

export default {
  async scheduled(event, env) {
    if (event && event.cron === "0 * * * *") {
      await recordOnlineSnapshot(env);
      return;
    }
    try {
      await cleanUp(env);
    } finally {                              // the signals of the day are forgotten whatever happens to the files
      await env.DB.prepare("DELETE FROM online WHERE seen < ?").bind(Math.floor(Date.now() / ONLINE_STEP_MS) - ONLINE_STEPS).run();
    }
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
