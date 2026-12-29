// Security and storage tests of worker.js, without Cloudflare: node --test worker.test.mjs   (Node 22.15 or newer)
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { existsSync, readFileSync } from "node:fs";
import { registerHooks } from "node:module";
import { DatabaseSync } from "node:sqlite";
import { test } from "node:test";
import { deflateSync, gunzipSync, gzipSync, inflateSync } from "node:zlib";

registerHooks({
  load(url, ctx, next) {
    if (!url.endsWith(".html")) return next(url, ctx);
    return { format: "module", shortCircuit: true, source: "export default " + JSON.stringify(readFileSync(new URL(url), "utf8")) };
  },
});
// Cloudflare's own way to hash a stream; Node has none.
crypto.DigestStream = class extends WritableStream {
  constructor() {
    const h = createHash("sha256");
    let ok;
    const digest = new Promise((r) => { ok = r; });
    super({ write(c) { h.update(c); }, close() { ok(new Uint8Array(h.digest()).buffer); } });
    this.digest = digest;
  }
};
const worker = (await import("./worker.js")).default;
const here = (f) => readFileSync(new URL(f, import.meta.url), "utf8");
const PUBLIC = "a0d98905dcdb51c50def569b33c96351b5f7ce6d17078ef439e19d7ac75ac0b3";
const TOKEN = "a-long-test-token-123";

export class FakeD1 {
  constructor(schema = here("./schema.sql")) { this.db = new DatabaseSync(":memory:"); this.db.exec(schema); }
  prepare(sql) {
    const db = this.db;
    let args = [];
    return {
      bind(...a) { args = a; return this; },
      run() { return db.prepare(sql).run(...args); },
      async first() { return db.prepare(sql).get(...args) ?? null; },
      async all() { return { results: db.prepare(sql).all(...args) }; },
    };
  }
  async batch(list) {
    this.db.exec("BEGIN");
    try { const r = list.map((s) => s.run()); this.db.exec("COMMIT"); return r; } catch (e) { this.db.exec("ROLLBACK"); throw e; }
  }
}

export class FakeR2 {
  files = new Map();
  async put(k, v) { this.files.set(k, new Uint8Array(v)); }
  async get(k) { const v = this.files.get(k); return v ? { body: new Blob([v]).stream() } : null; }
  async delete(keys) { assert.ok(keys.length <= 1000); for (const k of keys) this.files.delete(k); }
}

let ipNo = 0;
const env = (more = {}) => ({ DB: new FakeD1(), BUCKET: new FakeR2(), READ_TOKEN: TOKEN, ...more });
const usage = (e, day) => ({ ...e.DB.db.prepare("SELECT uploads, bytes FROM usage WHERE day = ?").get(day) });
const count = (e, table) => e.DB.db.prepare(`SELECT COUNT(*) n FROM ${table}`).get().n;
const frames = (n = 30, extra = {}) => deflateSync(Array.from({ length: n }, (_, i) => JSON.stringify({ tick: i, objects: [], ...extra })).join("\n") + "\n").toString("base64");
const battle = (match = {}, more = {}) => ({
  match: { recorded_on: "2026-12-27", game: "cr", recorded_side: 0, recorded_by: "ai:planc.pt", checkpoint_sha256: PUBLIC,
    trophies0: 9123, trophies1: 9087, frames: 30, winner: 0, ...match },
  plays: [{ side: 0, kind: "play", tap_tick: 3, card_name: "Knight", x: 9000, y: 8000 }],
  frames_encoding: "jsonl+zlib", frames_b64: frames(), ...more,
});
const send = (e, body, headers = {}) => worker.fetch(new Request("https://t.example/v1/replays", {
  method: "POST", body: Buffer.isBuffer(body) ? body : gzipSync(JSON.stringify(body)),
  headers: { "Content-Type": "application/json", "Content-Encoding": "gzip", "CF-Connecting-IP": `10.0.${ipNo >> 8}.${ipNo++ & 255}`, ...headers },
}), e);
const get = (e, path, headers = {}) => worker.fetch(new Request("https://t.example" + path, { headers }), e);
const auth = { "X-Read-Token": TOKEN };

test("a battle is stored with exact trophies and read back", async () => {
  const e = env();
  const r = await send(e, battle());
  assert.equal(r.status, 200);
  const { id } = await r.json();
  const row = (await (await get(e, "/v1/replays", auth)).json()).replays[0];
  assert.deepEqual([row.trophies0, row.trophies1, row.received_on.length], [9123, 9087, 10]);
  const back = JSON.parse(gunzipSync(Buffer.from(await (await get(e, "/v1/replays/" + id, auth)).arrayBuffer())));
  assert.equal(back.plays[0].card_name, "Knight");
  assert.equal(back.frames_b64, frames());
  assert.equal((await (await send(e, battle())).json()).duplicate, true);
  assert.equal((await (await get(e, "/v1/stats", auth)).json()).total_replays, 1);
  assert.equal((await send(e, battle({ recorded_by: "human", checkpoint_sha256: null }, { frames_b64: frames(40) }))).status, 200);
});

test("reading needs the token, in a header, and stays closed without the secret", async () => {
  for (const p of ["/v1/stats", "/v1/replays", "/v1/replays/abc"]) {
    assert.equal((await get(env(), p)).status, 401);
    assert.equal((await get(env(), p + "?token=" + TOKEN)).status, 401);
    assert.equal((await get(env(), p, { "X-Read-Token": TOKEN + "x" })).status, 401);
    assert.equal((await get(env({ READ_TOKEN: undefined }), p)).status, 401);
    assert.equal((await get(env({ READ_TOKEN: "" }), p, { "X-Read-Token": "" })).status, 401);
  }
  assert.equal((await get(env(), "/v1/stats", { Authorization: "Bearer " + TOKEN })).status, 200);
  assert.equal((await get(env(), "/v1/replays?limit=abc", auth)).status, 200);
  assert.equal((await get(env(), "/v1/replays?limit=-5", auth)).status, 200);
});

test("decompression bombs and big bodies are cut", async () => {
  const mb200 = Buffer.alloc(200 * 1024 * 1024, 97);
  assert.equal((await send(env(), gzipSync(mb200))).status, 413);
  assert.equal((await send(env(), battle({}, { frames_b64: deflateSync(Buffer.alloc(200 * 1024 * 1024, 10)).toString("base64") }))).status, 413);
  assert.equal((await send(env(), battle({}, { frames_b64: deflateSync(mb200).toString("base64") }))).status, 413);
  assert.equal((await send(env(), Buffer.alloc(3_000_000, 1))).status, 413);
});

test("scripts, unknown fields and a chosen id are not stored", async () => {
  const e = env();
  const evil = "<img src=x onerror=alert(1)>";
  const b = battle({ arena: evil, mode: evil, accountId: 5, note: evil, deck0: [{ cardId: evil, name: evil, owner: "me" }] },
    { replay_sha256: "chosen", secret: evil, plays: [{ side: evil, tap_tick: evil, x: evil, y: evil, card_name: evil, extra: evil }] });
  const { id } = await (await send(e, b)).json();
  assert.match(id, /^[0-9a-f]{64}$/);
  const row = e.DB.db.prepare("SELECT * FROM replays").get();
  const text = gunzipSync(e.BUCKET.files.get(`battles/${id}.json.gz`)).toString();
  for (const bad of ["<", "accountId", "note", "secret", "extra", "chosen"]) {
    assert.ok(!text.includes(bad), bad);
    assert.ok(!JSON.stringify(row).includes(bad), bad);
  }
});

test("private models and disguised names are refused", async () => {
  assert.equal((await send(env(), battle({ checkpoint_sha256: "0".repeat(64) }))).status, 409);      // unknown today, maybe public tomorrow
  for (const m of [{ checkpoint_sha256: null }, { recorded_by: "human", model_bridge: "SF-Net" }, { recorded_by: "human", checkpoint_sha256: SFNET }, { recorded_by: "AI:secret.pt" },
    { recorded_by: " ai:secret.pt" }, { recorded_by: null }, { recorded_side: 7 }, { trophies0: 1e9 }, { crowns1: 9 },
    { winner: 0.5 }, { crowns0: 1.7 }, { trophies0: 12.25 }, { trophies0: -1 },
    { recorded_on: "2026-12-27T10:00:00" }, { game: "x" }]) assert.equal((await send(env(), battle(m))).status, 400, JSON.stringify(m));
});

test("personal fields and broken frames are refused", async () => {
  for (const f of [frames(3000, { players: [{ accountId: 1 }] }), frames(30, { localAccountId: 1 }), frames(30, { pid: 4 }), frames(5),
    "%%%", Buffer.from("nope").toString("base64"), deflateSync("x\n".repeat(30)).toString("base64")]) {
    assert.equal((await send(env(), battle({}, { frames_b64: f }))).status, 400);
  }
  for (const b of [{}, { match: 1 }, [], null, battle({}, { plays: "x" }), battle({}, { plays: Array(2001).fill({}) })]) {
    assert.equal((await send(env(), b)).status, 400);
  }
  assert.equal((await send(env(), Buffer.from("not gzip"))).status, 400);
  assert.equal((await send(env(), battle(), { "Content-Type": "text/plain" })).status, 415);
});

test("rate limit: per source, IPv6 by /64, and Cloudflare's counter when bound", async () => {
  const e = env();
  const codes = [];
  for (let i = 0; i < 31; i++) codes.push((await send(e, {}, { "CF-Connecting-IP": `2001:db8:1:2::${i + 1}` })).status);
  assert.equal(codes.filter((c) => c === 429).length, 1);
  assert.equal((await send(e, {}, { "CF-Connecting-IP": "2001:db8:1:3::1" })).status, 400);
  const r = await send(env({ UPLOAD_LIMIT: { limit: async () => ({ success: false }) } }), battle());
  assert.deepEqual([r.status, r.headers.get("Retry-After")], [429, "60"]);
});

test("storage caps", async () => {
  const e = env({ MAX_DAY_BYTES: "45000", MAX_TOTAL_BYTES: "7000" });
  assert.equal((await send(e, battle())).status, 200);
  assert.equal((await send(e, battle({}, { frames_b64: frames(50) }))).status, 200);
  assert.equal((await send(e, battle({}, { frames_b64: frames(60) }))).status, 507);
  assert.equal((await send(env({ MAX_TOTAL_BYTES: "10" }), battle())).status, 507);
  for (const k of ["MAX_TOTAL_BYTES", "MAX_DAY_BYTES", "MAX_DAY_UPLOADS", "MAX_DB_BYTES"]) {
    for (const v of ["0", 0]) assert.equal((await send(env({ [k]: v }), battle())).status, 507, k);
    for (const v of ["", "abc", undefined]) assert.equal((await send(env({ [k]: v }), battle())).status, 200, k);
  }
});

test("the space counted is the space taken, decks included", async () => {
  const e = env(), text = "a".repeat(80), m = {};
  for (const k of ["format", "arena", "mode", "game_mode", "mode_template", "model_bridge", "game_version", "abi", "reader", "app_version", "sampling_mode"]) m[k] = text;
  const card = { name: text };
  for (const k of ["cardId", "cardParameter", "commandCardId", "cost", "deckSlot", "form", "observed"]) card[k] = 1.234567890123456e11;
  const deck = Array(16).fill(card);
  const pages = () => e.DB.db.prepare("PRAGMA page_count").get().page_count * 4096;
  const before = pages();
  for (let i = 0; i < 200; i++) assert.equal((await send(e, battle({ ...m, deck0: deck, deck1: deck }, { plays: [], frames_b64: frames(20, { i }) }))).status, 200);
  const counted = () => e.DB.db.prepare("SELECT bytes FROM usage WHERE day='total'").get().bytes;
  const inDb = usage(e, "db").bytes, files = [...e.BUCKET.files.values()].reduce((n, f) => n + f.length, 0);
  assert.ok((pages() - before) / inDb < 1.6, `${pages() - before} taken, ${inDb} counted`);
  assert.equal(counted(), inDb + files);
  const total = counted();
  e.DB.db.exec(here("./recount.sql"));
  assert.equal(counted(), total);
  assert.equal(usage(e, "db").bytes, inDb);
  const day = () => e.DB.db.prepare("SELECT uploads, bytes FROM usage WHERE day NOT IN ('total', 'db')").get();
  assert.deepEqual({ ...day() }, { uploads: 200, bytes: total });
  e.DB.db.exec("DELETE FROM replays");
  e.DB.db.exec(here("./recount.sql"));
  assert.equal(counted(), 0);
  assert.equal(day(), undefined);                          // today's room is free again at once
});

test("caps hold when many uploads arrive at once, and one source cannot take the whole day", async () => {
  const e = env({ MAX_TOTAL_BYTES: "10000" });
  const codes = (await Promise.all(Array.from({ length: 40 }, (_, i) => send(e, battle({}, { frames_b64: frames(20 + i) }))))).map((r) => r.status);
  assert.deepEqual([...new Set(codes)].sort(), [200, 507]);
  assert.ok(e.DB.db.prepare("SELECT bytes FROM usage WHERE day='total'").get().bytes <= 10000);
  assert.equal(e.DB.db.prepare("SELECT COUNT(*) n FROM usage WHERE day='over'").get().n, 0);
  assert.equal(e.DB.db.prepare("SELECT COUNT(*) n FROM replays").get().n, codes.filter((c) => c === 200).length);
  const f = env({ MAX_DAY_UPLOADS: "15" }), ip = { "CF-Connecting-IP": "9.9.9.9" };
  const got = (await Promise.all(Array.from({ length: 12 }, (_, i) => send(f, battle({}, { frames_b64: frames(20 + i) }), ip)))).map((r) => r.status);
  assert.deepEqual([got.filter((c) => c === 200).length, got.filter((c) => c === 429).length], [3, 9]);
  assert.equal((await send(f, battle({}, { frames_b64: frames(50) }))).status, 200);
  const g = env({ MAX_DAY_UPLOADS: "15" }), v6 = [];         // a /48 is one source for the day; refused uploads count
  for (let i = 0; i < 5; i++) v6.push((await send(g, i < 2 ? {} : battle({}, { frames_b64: frames(20 + i) }), { "CF-Connecting-IP": `2001:db8:77:${i}::1` })).status);
  assert.deepEqual(v6, [400, 400, 200, 429, 429]);
});

test("hidden fields, junk lines, impossible days and invented names", async () => {
  const z = (s) => deflateSync(s).toString("base64"), ok = '{"tick":1,"objects":[]}\n';
  for (const f of [z('{"tick":1,"objects":[],"\\u0061ccountId":5}\n'.repeat(30)), z(ok + "GARBAGE\n".repeat(150) + ok),
    z('{"tick":1,"objects":[],"a":"<b>"}\n'.repeat(30)), frames().slice(0, 8) + "  " + frames().slice(8)]) {
    assert.equal((await send(env(), battle({}, { frames_b64: f }))).status, 400);
  }
  for (const d of ["2026-00-00", "2026-02-31", "27/12/2026"]) assert.equal((await send(env(), battle({ recorded_on: d }))).status, 400, d);
  const e = env();
  await send(e, battle({ recorded_by: "ai:C-Users-someone-secret.pt" }));
  assert.equal(e.DB.db.prepare("SELECT recorded_by r FROM replays").get().r, "ai:PlanC-EntityV2-106780410.pt");
  for (const d of ["2099-12-31", "2019-01-01"]) {            // wrong PC clock: the battle is kept, the day is not
    const c = env();
    assert.equal((await send(c, battle({ recorded_on: d }))).status, 200);
    assert.equal(c.DB.db.prepare("SELECT recorded_on d FROM replays").get().d, null);
  }
});

test("the same battle twice at once is stored once", async () => {
  const e = env();
  const r = await Promise.all([send(e, battle()), send(e, battle()), send(e, battle())]);
  assert.deepEqual(r.map((x) => x.status), [200, 200, 200]);
  assert.deepEqual({ ...e.DB.db.prepare("SELECT uploads FROM usage WHERE day='total'").get() }, { uploads: 1 });
});

test("internal errors say nothing, http is refused, the page has a strict policy", async () => {
  const e = env();
  e.DB.db.exec("DROP TABLE replays");
  const log = console.error; console.error = () => {};
  const r = await send(e, battle()); console.error = log;
  assert.deepEqual([r.status, (await r.json()).error], [500, "internal error"]);
  assert.equal((await worker.fetch(new Request("http://t.example/health"), e)).status, 403);
  const p = await get(e, "/");
  const nonce = /script-src 'nonce-([^']+)'/.exec(p.headers.get("Content-Security-Policy"))[1];
  const html = await p.text();
  assert.ok(html.includes(`<script nonce="${nonce}">`));
  assert.ok(!/\son\w+="/.test(html), "inline handler");
});

test("every frame is looked at", async () => {
  const z = (a) => deflateSync(a.map((x) => (typeof x === "string" ? x : JSON.stringify(x))).join("\n")).toString("base64");
  const good = Array.from({ length: 60 }, (_, i) => ({ ok: true, generation: 1, tick: i, objects: [] }));
  assert.equal((await send(env(), battle({}, { frames_b64: z(good) }))).status, 200);
  for (const bad of ['{"tick":7}', '{"objects":[]}', '{"tick":"a","objects":[]}', '{"tick":3,"objects":[]}', '{"a":{"tick":7},"objects":[]}', "[]"]) {
    const list = [...good]; list[7] = bad;
    assert.equal((await send(env(), battle({}, { frames_b64: z(list) }))).status, 400, bad);
  }
  const twice = [...good]; twice[50] = '{"tick":50,"tick":1,"objects":[]}';
  assert.equal((await send(env(), battle({}, { frames_b64: z(twice) }))).status, 400);
});

test("a name cut between two pieces is still found, and one very long line stays cheap", async () => {
  const Real = globalThis.DecompressionStream;
  globalThis.DecompressionStream = class {               // hand the data over a few letters at a time
    constructor(f) {
      const d = new Real(f), n = f === "deflate" ? cut : 65536;
      const t = new TransformStream({ transform(c, k) { for (let i = 0; i < c.length; i += n) k.enqueue(c.slice(i, i + n)); } });
      d.readable.pipeTo(t.writable).catch(() => {});
      this.writable = d.writable; this.readable = t.readable;
    }
  };
  let cut = 7;
  try {
    assert.equal((await send(env(), battle())).status, 200);
    for (const k of ["accountId", "localAccountId", "attestation", "playerTag"]) {
      assert.equal((await send(env(), battle({}, { frames_b64: frames(30, { [k]: 1 }) }))).status, 400, k);
    }
    cut = 4096;
    const line = '{"tick":1,"objects":[],"a":"' + "a".repeat(250000) + '"}\n';
    const t = process.cpuUsage();
    assert.equal((await send(env(), battle({}, { frames_b64: deflateSync(line.repeat(380)).toString("base64") }))).status, 200);
    const used = process.cpuUsage(t);
    assert.ok(used.user + used.system < 6e6, `${(used.user + used.system) / 1000} ms`);
  } finally { globalThis.DecompressionStream = Real; }
});

test("millions of tiny objects are refused before they are read", async () => {
  const parse = JSON.parse;
  let read = 0;
  JSON.parse = (...a) => { read++; return parse(...a); };
  try {
    for (const junk of ["{},".repeat(900000) + "{}", "[],".repeat(900000) + "[]", "1,".repeat(1400000) + "1"]) {
      assert.equal((await send(env(), gzipSync(`{"match":{},"plays":[${junk}]}`))).status, 413);
    }
    assert.equal(read, 0);
  } finally { JSON.parse = parse; }
});

test("the same battle compressed another way is stored once", async () => {
  const e = env(), raw = Buffer.from(frames(200), "base64"), text = inflateSync(raw);
  for (const level of [0, 1, 6, 9]) assert.equal((await send(e, battle({}, { frames_b64: deflateSync(text, { level }).toString("base64") }))).status, 200);
  assert.equal(e.DB.db.prepare("SELECT COUNT(*) n FROM replays").get().n, 1);
});

test("wrong passwords are slowed down, and older battles can be listed", async () => {
  const e = env(), ip = { "CF-Connecting-IP": "8.8.4.4", "X-Read-Token": "wrong" };
  const codes = [];
  for (let i = 0; i < 121; i++) codes.push((await get(e, "/v1/stats", ip)).status);
  assert.deepEqual([codes[119], codes[120]], [401, 429]);
  assert.equal((await get(e, "/v1/stats", auth)).status, 200);
  assert.equal((await get(env({ READ_LIMIT: { limit: async () => ({ success: false }) } }), "/v1/replays", auth)).status, 429);
  for (let i = 0; i < 5; i++) await send(e, battle({}, { frames_b64: frames(20 + i) }));
  const seen = [];
  for (let next = "", n = 0; next !== null && n < 9; n++) {
    const page = await (await get(e, "/v1/replays?limit=2" + (next && "&before=" + next), auth)).json();
    seen.push(...page.replays.map((r) => r.frames)); next = page.next;
  }
  assert.deepEqual(seen, [24, 23, 22, 21, 20]);
  assert.equal((await get(e, "/v1/replays?before=abc", auth)).status, 200);
});

test("many addresses never lock a new player out when Cloudflare's counter is missing", async () => {
  const e = env();
  for (let i = 0; i < 5100; i++) await send(e, {}, { "Content-Type": "text/plain", "CF-Connecting-IP": `11.${i >> 16}.${(i >> 8) & 255}.${i & 255}` });
  assert.equal((await send(e, battle(), { "CF-Connecting-IP": "12.0.0.1" })).status, 200);
});

test("schema.sql also brings an older database up to date, as often as you like", async () => {
  const old = here("./schema.sql").replace(/-- Bytes stored per day[\s\S]*$/, "");
  assert.ok(!old.includes("usage"));
  const e = env({ DB: new FakeD1(old) });
  e.DB.db.exec("INSERT INTO replays (replay_sha256, received_on) VALUES ('a','2026-12-27'); INSERT INTO replay_blobs VALUES ('a', x'010203')");
  e.DB.db.exec(here("./schema.sql"));
  assert.equal((await send(e, battle())).status, 200);
  const total = () => ({ ...e.DB.db.prepare("SELECT uploads, bytes FROM usage WHERE day='total'").get() });
  const before = total();
  assert.equal(before.uploads, 2);
  const db = usage(e, "db");
  assert.equal(db.uploads, 2);
  assert.ok(db.bytes < before.bytes);                      // the new file is in R2, not in the database
  e.DB.db.exec(here("./schema.sql"));
  assert.deepEqual(total(), before);
  e.DB.db.exec(here("./recount.sql"));
  assert.deepEqual(total(), before);
  assert.deepEqual(usage(e, "db"), db);
  const back = await get(e, "/v1/replays/a", auth);        // received before R2: still read from the database
  assert.deepEqual([back.status, [...new Uint8Array(await back.arrayBuffer())]], [200, [1, 2, 3]]);
});

test("the file goes to R2 and nothing is stored when R2 is missing or fails", async () => {
  const e = env();
  const { id } = await (await send(e, battle())).json();
  assert.deepEqual([[...e.BUCKET.files.keys()], count(e, "replay_blobs"), count(e, "replay_files")], [[`battles/${id}.json.gz`], 0, 1]);
  assert.equal((await get(e, "/v1/replays/" + id)).status, 401);
  assert.equal((await send(env({ BUCKET: undefined }), battle())).status, 503);
  const f = env(), log = console.error;
  const put = f.BUCKET.put;
  f.BUCKET.put = async () => { throw new Error("R2 down"); };
  console.error = () => {};
  assert.equal((await send(f, battle())).status, 500);
  console.error = log;
  assert.deepEqual([count(f, "replays"), usage(f, "total").bytes], [0, 0]);
  f.BUCKET.put = put;                                       // the player's PC sends it again later
  assert.equal((await (await send(f, battle())).json()).duplicate, false);
  assert.equal((await get(f, "/v1/replays/" + id, auth)).status, 200);
});

test("the nightly clean-up removes lost files only, and a deleted battle can come back", async () => {
  const e = env(), ids = [];
  for (let i = 0; i < 4; i++) ids.push((await (await send(e, battle({}, { frames_b64: frames(20 + i) }))).json()).id);
  const past = () => e.DB.db.exec("UPDATE replay_files SET saved_on = '2026-01-01'");
  e.DB.db.prepare("DELETE FROM replays WHERE replay_sha256 IN (?, ?)").run(ids[0], ids[1]);
  assert.equal((await get(e, "/v1/replays/" + ids[0], auth)).status, 404);
  await worker.scheduled({}, e);
  assert.equal(e.BUCKET.files.size, 4);                     // today's may still be arriving
  past();
  assert.equal((await (await send(e, battle({}, { frames_b64: frames(20) }))).json()).duplicate, false);
  await worker.scheduled({}, e);
  assert.deepEqual([...e.BUCKET.files.keys()].sort(), [ids[0], ids[2], ids[3]].map((s) => `battles/${s}.json.gz`).sort());
  assert.equal(count(e, "replay_files"), 3);
  const add = e.DB.db.prepare("INSERT INTO replay_files VALUES (?, '2026-01-01', 1)");
  for (let i = 0; i < 2500; i++) { const s = createHash("sha256").update("x" + i).digest("hex"); add.run(s); e.BUCKET.files.set(`battles/${s}.json.gz`, new Uint8Array(1)); }
  await worker.scheduled({}, e);
  assert.deepEqual([e.BUCKET.files.size, count(e, "replay_files")], [3, 3]);
  for (const s of [ids[0], ids[2], ids[3]]) assert.equal((await get(e, "/v1/replays/" + s, auth)).status, 200);
});

test("one player's old battles all fit in a day, and the database cap is its own", async () => {
  const e = env({ UPLOAD_LIMIT: { limit: async () => ({ success: true }) } }), ip = { "CF-Connecting-IP": "9.8.7.6" };
  for (let i = 0; i < 600; i++) assert.equal((await send(e, battle({}, { frames_b64: frames(20, { i }) }), ip)).status, 200);
  const f = env({ MAX_DB_BYTES: "5000" }), codes = [];
  for (let i = 0; i < 5; i++) codes.push((await send(f, battle({}, { frames_b64: frames(20 + i) }))).status);
  assert.deepEqual(codes, [200, 200, 507, 507, 507]);
  assert.ok(usage(f, "db").bytes <= 5000);
});

// ---------------------------------------------------------------- readers and online model lists
const SFNET = "517176ed7949297c798b8bb8fd4b786d5758f0609899f2a92ce978139b77b500";
const NEW = "c545d0c6fb5d08e10051ecbdcfb325e9b84e9ea7c7058e7e5e791c48c453010b";
const NEW2 = "fd756235ec2583f67672efd299091392713fbac4d506c6f3c8d5be6f55af781c";
const towerBench = (more = {}) => JSON.stringify({ schema_version: 1, sha256: {
  [NEW]: { id: "cr-general-model", name: "Ss-babaaini", url: "https://example.org/a" },
  [SFNET]: { id: "sfnet", name: "SF-Net", url: "https://example.org/b" }, ...more } });
const catalog = (hash, more = "") => `CATALOG = [\n    {"id": "x", "file": "x.pt", "bridge_tag": "cr-rl", "deck": "Any deck",\n     "size": 5, "sha256": "${hash}"},\n${more}]\n`;

/** Runs `go` with a pretend internet: {address: text, Response, or function(options)}. Gives the addresses asked. */
async function online(pages, go) {
  const real = globalThis.fetch, asked = [];
  globalThis.fetch = async (url, opts = {}) => {
    asked.push(url);
    const p = typeof pages[url] === "function" ? await pages[url](opts) : pages[url];
    if (p === undefined) throw new TypeError("no such host");
    return typeof p === "string" ? new Response(p) : p;
  };
  try { await go(asked); } finally { globalThis.fetch = real; }
  return asked;
}
let listNo = 0;                                             // the Worker remembers lists by address: a new one each time
const addresses = () => { const n = ++listNo; return { tb: `https://tb${n}.example/m.json`, copy: `https://copy${n}.example/m.json`, cat: `https://cat${n}.example/c.py` }; };
const lists = (a) => env({ PUBLIC_MODELS_URL: `${a.tb}, ${a.copy}`, MODEL_CATALOG_URL: a.cat });
const known = async (e) => (await (await get(e, "/v1/public-models")).json()).sha256;
const sendModel = async (e, sha, more = {}) => (await send(e, battle({ recorded_by: "ai:renamed.pt", checkpoint_sha256: sha, ...more }))).status;
const BUILT_IN = 12;

test("comma-separated READ_TOKEN supports multiple independent readers", async () => {
  const t1 = "first-reader-token-123456", t2 = "second-reader-token-789012";
  const e = env({ READ_TOKEN: `${t1}, ${t2}, short,` });
  assert.equal((await get(e, "/v1/stats", { "X-Read-Token": t1 })).status, 200);
  assert.equal((await get(e, "/v1/stats", { Authorization: "Bearer " + t2 })).status, 200);
  for (const bad of ["short", "", `${t1}, ${t2}`, t1 + ","]) assert.equal((await get(e, "/v1/stats", { "X-Read-Token": bad })).status, 401, bad);
  assert.equal((await get(env({ READ_TOKEN: t2 }), "/v1/stats", { "X-Read-Token": t1 })).status, 401);   // t1 taken back
  assert.equal((await get(env({ READ_TOKEN: ",short, ," }), "/v1/stats", { "X-Read-Token": "" })).status, 401);
});

test("TowerBench and Light AI's catalog each add models, with TowerBench's names", async () => {
  const a = addresses(), e = lists(a);
  const asked = await online({ [a.tb]: towerBench(), [a.cat]: catalog(NEW2) }, async () => {
    const got = await known(e);
    assert.equal(got.length, BUILT_IN + 2);
    assert.ok(got.includes(NEW) && got.includes(NEW2));
    assert.deepEqual([await sendModel(e, NEW), (await send(e, battle({ recorded_by: "ai:mine.pt", checkpoint_sha256: NEW2 }, { frames_b64: frames(40) }))).status], [200, 200]);
    assert.deepEqual(e.DB.db.prepare("SELECT recorded_by r FROM replays ORDER BY rowid").all().map((x) => x.r), ["ai:cr-general-model", "ai:model-" + NEW2.slice(0, 12)]);
    assert.equal(await sendModel(e, "0".repeat(64)), 409);
  });
  assert.deepEqual(asked.sort(), [a.cat, a.tb].sort());      // read once, then remembered
});

test("SF-Net is never accepted or listed, even when the lists and the settings name it", async () => {
  const a = addresses(), other = "ab".repeat(32), e = { ...lists(a), PUBLIC_MODELS: SFNET };
  const cat = catalog(NEW2, `    {"id": "sf-net", "file": "z.pt", "bridge_tag": "SF-Net", "sha256": "${other}"},\n    {"id": "z", "file": "z.pt", "bridge_tag": "z", "sha256": "${SFNET}"},\n`);
  await online({ [a.tb]: towerBench({ [SFNET.toUpperCase()]: { id: "innocent" }, [other]: { id: "SF Net v2" } }), [a.cat]: cat }, async () => {
    const got = await known(e);
    assert.ok(!got.includes(SFNET) && !got.includes(other));
    for (const [sha, code] of [[SFNET, 400], [SFNET.toUpperCase(), 400], [other, 409]]) assert.equal(await sendModel(e, sha), code);
    for (const m of [{ recorded_by: "ai:sfnet-standard-free.pt" }, { recorded_by: "ai:SF_Net.pt" }, { model_bridge: "SF-Net" }]) assert.equal(await sendModel(e, NEW, m), 400);
    assert.equal(count(e, "replays"), 0);
  });
});

test("TowerBench unusable: its copy, then Light AI's catalog, and the built-in models never go away", async () => {
  const big = "[" + " ".repeat(600 * 1024) + "]";
  const bad = { down: undefined, "500": () => new Response("oops", { status: 500 }), html: "<html>hello</html>", empty: '{"sha256":{}}', "no list": "{}",
    null: "null", array: `{"sha256":["${NEW}"]}`, "not hashes": '{"sha256":{"abc":{},"__proto__":{},"<img>":{}}}', big, moved: () => new Response(towerBench(), { status: 302, headers: { Location: "https://evil.example/" } }) };
  for (const [name, page] of Object.entries(bad)) {
    const a = addresses(), b = addresses(), c = addresses();
    await online({ [a.tb]: page, [a.copy]: towerBench(), [a.cat]: catalog(NEW2) }, async () => assert.equal((await known(lists(a))).length, BUILT_IN + 2, name));
    const asked = await online({ [b.tb]: page, [b.copy]: page, [b.cat]: catalog(NEW2) }, async () => {
      const e = lists(b);
      assert.deepEqual((await known(e)).slice(BUILT_IN), [NEW2], name);
      assert.equal(await sendModel(e, NEW2), 200, name);
      assert.equal(await sendModel(e, NEW), 503, name);      // cannot tell: the player's PC tries again later
    });
    assert.ok(!asked.includes("https://evil.example/"));
    await online({ [c.tb]: page, [c.copy]: page, [c.cat]: page }, async () => {
      const e = lists(c);
      assert.equal((await known(e)).length, BUILT_IN, name);
      assert.deepEqual([await sendModel(e, PUBLIC), await sendModel(e, SFNET)], [200, 400], name);
    });
  }
});

test("a silent or endless list is dropped in time, and built-in models never wait for it", async () => {
  const real = AbortSignal.timeout;
  AbortSignal.timeout = (ms) => { assert.ok(ms <= 5000); return real.call(AbortSignal, 60); };
  const silent = (o) => new Promise((_, no) => o.signal.addEventListener("abort", () => no(o.signal.reason)));
  const stuck = (o) => new Response(new ReadableStream({ start(c) { c.enqueue(new Uint8Array(10)); o.signal.addEventListener("abort", () => c.error(o.signal.reason)); } }));
  const endless = () => new Response(new ReadableStream({ pull(c) { c.enqueue(new Uint8Array(65536).fill(32)); } }));
  try {
    for (const page of [silent, stuck, endless]) {
      const a = addresses(), t = Date.now();
      await online({ [a.tb]: page, [a.copy]: page, [a.cat]: page }, async (asked) => {
        assert.equal(await sendModel(lists(a), PUBLIC), 200);
        assert.equal(asked.length, 0);
        assert.equal((await known(lists(a))).length, BUILT_IN);
      });
      assert.ok(Date.now() - t < 2000);
    }
  } finally { AbortSignal.timeout = real; }
});

test("lists: 15 minutes, one reader at a time, the last good one stays, and a model can be taken off", async () => {
  const a = addresses(), e = lists(a), realNow = Date.now;
  let ahead = 0;
  Date.now = () => realNow() + ahead;
  const pages = { [a.tb]: towerBench(), [a.cat]: catalog(NEW2) };
  try {
    await online(pages, async (asked) => {
      const many = () => Promise.all(Array.from({ length: 25 }, () => known(e)));
      await known(e);
      await many();
      assert.equal(asked.length, 2);
      ahead += 16 * 60_000;
      await many();
      assert.equal(asked.length, 4);
      delete pages[a.tb];
      ahead += 16 * 60_000;
      await known(e);
      assert.ok((await known(e)).includes(NEW));             // TowerBench is down: nothing is forgotten
      const n = asked.length;
      await many();
      assert.equal(asked.length, n);                         // and it is left alone for a minute
      pages[a.tb] = JSON.stringify({ sha256: { ["12".repeat(32)]: { id: "other" } } });
      ahead += 61_000;
      const got = await known(e);
      assert.ok(!got.includes(NEW) && got.includes("12".repeat(32)) && got.includes(PUBLIC));
    });
  } finally { Date.now = realNow; }
});

const CATALOG = existsSync(new URL("../../agent/model_catalog.py", import.meta.url));      // not in the server-only zip
test("the catalog file: battle models only, not comments, other hashes or broken lines", { skip: !CATALOG }, async () => {
  const a = addresses(), h = (c) => c.repeat(64);
  const more = `    # {"id": "old", "bridge_tag": "x", "sha256": "${h("1")}"},\n    {"id": "tool", "file": "tool.exe", "sha256": "${h("2")}"},\n` +
    `    {"id": "long", "bridge_tag": "x", "sha256": "${h("3")}4"},\n    {"id": "caps", "bridge_tag": "x", "sha256": "${h("A")}"},\n`;
  await online({ [a.cat]: catalog(NEW2, more) + `OTHER = "${h("5")}"\n` }, async () => {
    assert.deepEqual((await known(env({ MODEL_CATALOG_URL: a.cat }))).slice(BUILT_IN), [NEW2]);
  });
  const b = addresses();                                     // the real file of this repo gives the built-in list, no more
  await online({ [b.cat]: here("../../agent/model_catalog.py") }, async (asked) => {
    assert.deepEqual((await known(env({ MODEL_CATALOG_URL: b.cat, PUBLIC_MODELS_URL: "http://plain.example/x, ,file:///x" }))).length, BUILT_IN);
    assert.deepEqual(asked, [b.cat]);                        // https only
  });
  const text = here("../../agent/model_catalog.py");
  assert.equal(new Set(text.match(/"sha256": "[0-9a-f]{64}"/g)).size, BUILT_IN);
});

test("the address of a list never comes from a request, and the list is rate limited", async () => {
  const a = addresses();
  const asked = await online({ [a.tb]: towerBench() }, async () => {
    const e = env({ PUBLIC_MODELS_URL: a.tb });
    await get(e, "/v1/public-models?PUBLIC_MODELS_URL=https://evil.example/", { "X-List": "https://evil.example/" });
    await send(e, { ...battle({ recorded_by: "ai:x.pt", checkpoint_sha256: NEW, PUBLIC_MODELS_URL: "https://evil.example/" }), PUBLIC_MODELS_URL: "https://evil.example/" });
  });
  assert.deepEqual(asked, [a.tb]);
  assert.equal((await get(env({ READ_LIMIT: { limit: async () => ({ success: false }) } }), "/v1/public-models")).status, 429);
});

test("wrangler.toml and cloudflare.config.ts name the same lists", () => {
  const toml = here("./wrangler.toml"), ts = here("./cloudflare.config.ts");
  for (const k of ["PUBLIC_MODELS_URL", "MODEL_CATALOG_URL"]) {
    const v = new RegExp(`^${k} = "([^"]+)"$`, "m").exec(toml)[1];
    assert.ok(v.split(",").every((u) => u.startsWith("https://")) && ts.includes(`${k}: bindings.text("${v}")`), k);
  }
});

// ---------------------------------------------------------------- players online
const ID = (n) => n.toString(16).padStart(32, "0");
const ping = (e, body, headers = {}) => worker.fetch(new Request("https://t.example/v1/online", {
  method: "POST", body: typeof body === "string" ? body : JSON.stringify(body),
  headers: { "Content-Type": "application/json", "CF-Connecting-IP": `10.9.${ipNo >> 8}.${ipNo++ & 255}`, ...headers },
}), e);
const later = (e) => ({ ...e, DB: Object.create(e.DB) });          // the same database once the kept count is out of date
const beat = (n, more = {}) => ({ id: ID(n), version: "1.6.0", playing: false, ...more });

test("players online are counted once each, the details need the token", async () => {
  const e = env();
  for (const b of [beat(1), beat(1, { playing: true }), beat(2), beat(3, { version: "1.7.0", playing: true })]) assert.equal((await ping(e, b)).status, 200);
  assert.equal((await (await get(e, "/v1/online")).json()).online, 1);       // counted at most once a minute
  assert.deepEqual(await (await get(later(e), "/v1/online", auth)).json(), { ok: true, online: 3, playing: 2, by_version: { "1.6.0": 2, "1.7.0": 1 } });
  assert.deepEqual(await (await get(later(e), "/v1/online")).json(), { ok: true, online: 3 });
  assert.deepEqual(await (await get(later(e), "/v1/online", { "X-Read-Token": "wrong-token-1234567" })).json(), { ok: true, online: 3 });
  assert.deepEqual(await (await ping(env(), beat(1))).json(), { ok: true, online: 1 });
  assert.deepEqual(await (await get(env(), "/v1/online", auth)).json(), { ok: true, online: 0, playing: 0, by_version: {} });
});

test("a player who left is not counted, and is forgotten at night", async () => {
  const e = env();
  await ping(e, beat(1));
  await ping(e, beat(2));
  assert.equal((await (await get(later(e), "/v1/online")).json()).online, 2);
  e.DB.db.prepare("UPDATE online SET seen = seen - 4 WHERE id = ?").run(ID(1));
  assert.equal((await (await get(later(e), "/v1/online", auth)).json()).online, 1);
  await worker.scheduled({}, e);
  assert.equal(count(e, "online"), 1);
  await assert.rejects(worker.scheduled({}, { ...e, BUCKET: undefined, DB: { prepare: (q) => (q.includes("replay_files") ? { bind() { throw new Error("x"); } } : e.DB.prepare(q)) } }));
  assert.deepEqual(Object.keys(e.DB.db.prepare("SELECT * FROM online").get()), ["id", "seen", "version", "playing"]);
});

test("bad signals are refused and one source cannot flood", async () => {
  const e = env();
  for (const b of ["", "x", "null", "[]", "{}", beat(1, { id: "me" }), beat(1, { id: ID(1).toUpperCase().replace("0", "A") }), beat(1, { version: "<b>" }), beat(1, { playing: 1 })]) {
    assert.equal((await ping(e, b)).status, 400, JSON.stringify(b));
  }
  assert.equal((await ping(e, beat(1, { note: "x".repeat(400) }))).status, 413);
  assert.equal((await ping(e, beat(1), { "Content-Type": "text/plain" })).status, 415);
  assert.equal(count(e, "online"), 0);
  const codes = [];
  for (let i = 0; i < 12; i++) codes.push((await ping(e, beat(i), { "CF-Connecting-IP": "10.8.0.1" })).status);
  assert.equal(codes.filter((c) => c === 429).length, 2);
  assert.equal((await ping(env({ ONLINE_LIMIT: { limit: async () => ({ success: false }) } }), beat(1))).status, 429);
});

test("the presence address answers the counter and nothing else", async () => {
  const e = env();
  const at = (path, more = {}) => worker.fetch(new Request("https://presence.t.example" + path, { headers: auth, ...more }), e);
  assert.equal((await at("/v1/online")).status, 200);
  assert.equal((await at("/health")).status, 200);
  for (const p of ["/", "/v1/replays", "/v1/stats", "/v1/public-models", "/v1/online/history", "/v1/replays/abc"]) assert.equal((await at(p)).status, 404, p);
  assert.equal((await at("/v1/replays", { method: "POST", body: "{}" })).status, 404);
});

test("hourly online snapshots are archived forever and served with the token only", async () => {
  const e = env();
  for (const b of [beat(1, { playing: true }), beat(2, { playing: false }), beat(3, { playing: true })]) assert.equal((await ping(e, b)).status, 200);
  await worker.scheduled({ cron: "0 * * * *" }, e);
  assert.equal(count(e, "online_history"), 1);
  // Seed an older day's rows and verify nightly cleanup does NOT delete online_history.
  e.DB.db.prepare("INSERT INTO online_history (ts, online, playing) VALUES (?, ?, ?), (?, ?, ?)").run(
    Math.floor(Date.now() / 1000) - 3 * 86400, 10, 4,
    Math.floor(Date.now() / 1000) - 3 * 86400 + 3600, 20, 8,
  );
  await worker.scheduled({ cron: "17 3 * * *" }, e);
  assert.equal(count(e, "online_history"), 3);
  assert.equal((await get(e, "/v1/online/history")).status, 401);
  const res = await (await get(later(e), "/v1/online/history?hours=48&days=all", auth)).json();
  assert.equal(res.ok, true);
  assert.equal(res.current.online, 3);
  assert.equal(res.current.playing, 2);
  assert.equal(res.hourly.length, 1);
  assert.deepEqual({ online: res.hourly[0].online, playing: res.hourly[0].playing }, { online: 3, playing: 2 });
  assert.equal(res.daily.length, 2);
  assert.equal(res.daily[0].peak_online, 20);
  assert.equal(res.daily[0].avg_online, 15);
});

test("/v1/stats includes all-time and 7d per-model win rate and rating breakdown", async () => {
  const e = env();
  const today = new Date().toISOString().slice(0, 10);
  assert.equal((await send(e, battle({ winner: 0, recorded_side: 0, trophies0: 9000, recorded_on: today }, { frames_b64: frames(30, { a: 1 }) }))).status, 200);
  assert.equal((await send(e, battle({ winner: 1, recorded_side: 0, trophies0: 8000, recorded_on: "2025-01-01" }, { frames_b64: frames(30, { a: 2 }) }))).status, 200);
  const st = await (await get(e, "/v1/stats", auth)).json();
  assert.equal(st.model_stats.length, 1);
  assert.equal(st.model_stats[0].games, 2);
  assert.equal(st.model_stats[0].wins, 1);
  assert.equal(st.model_stats[0].losses, 1);
  assert.equal(st.model_stats[0].avg_trophies, 8500);
  assert.equal(st.model_stats_7d.length, 1);
  assert.equal(st.model_stats_7d[0].games, 1);
  assert.equal(st.model_stats_7d[0].wins, 1);
});
