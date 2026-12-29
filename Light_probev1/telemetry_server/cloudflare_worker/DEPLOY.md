# Light replay server: how to put this version online

New in this version: the battle files go to **R2**, the D1 database only keeps the list of battles. Room for about 120,000 battles instead of 2,000, and one player can send up to 1,600 battles a day instead of 40, so old battles get through in one go.

Also new: the number of **players online**. Light AI sends a small signal every 10 minutes, and shows how many people are online (see "Players online" below). Step 4 creates its table, so do not skip it.

Run everything from this folder. You need Node.js and the Cloudflare account that owns `ofthevalley.cc`.

## Before you start
- Nothing here deletes the battles already stored. The ones already in D1 stay there and can still be read.
- If you already changed the code on your side, compare before you deploy: this version replaces `worker.js`.

## Steps
1. Install the tools and sign in:
   ```
   npm install
   npx wrangler login
   ```
2. Open `wrangler.toml` and replace `REPLACE_WITH_D1_DATABASE_ID` with the id of the existing database (`npx wrangler d1 list` shows it).
3. Make a backup. Keep the file private, never put it on GitHub:
   ```
   npx wrangler d1 export light-replay-telemetry --remote --output=backup.sql
   ```
4. Update the database. The same file works for a new and for an existing database:
   ```
   npx wrangler d1 execute light-replay-telemetry --remote --file=schema.sql
   ```
5. Create the bucket (skip this if you already have one, and put its name in `bucket_name` in `wrangler.toml`):
   ```
   npx wrangler r2 bucket create light-replays
   ```
   Use a bucket made for this only, and keep it **private**: no `r2.dev` address, no custom domain. Otherwise the reading password protects nothing.
6. Set the reading password. **Already set? Skip this step**: the command replaces the whole secret, so the readers you leave out lose access. Long and random, 40 characters or more, from a password manager. Do not send it in a public channel:
   ```
   npx wrangler secret put READ_TOKEN
   ```
   One password per reader, comma separated, so one can be taken back alone. Without this secret (or under 16 characters) nobody can read the battles. The old version did the opposite: no secret meant everybody could read.
7. Only if your `replays` table still has a column called `received_at_utc` (first test version), run this just before the next command, because the old server cannot save battles any more after it:
   ```
   npx wrangler d1 execute light-replay-telemetry --remote --command="ALTER TABLE replays RENAME COLUMN received_at_utc TO received_on"
   ```
   Put it online:
   ```
   npx wrangler deploy
   ```
   If it says the domain already has a DNS record or belongs to another Worker, stop and check in the dashboard which one it is before you accept to replace it.

8. If the server was already receiving battles, count again once, for those that came in between:
   ```
   npx wrangler d1 execute light-replay-telemetry --remote --file=recount.sql
   ```

## Check
- `https://telemetry.ofthevalley.cc/health` answers `{"ok":true}`.
- `https://telemetry.ofthevalley.cc/v1/stats` answers `unauthorized`.
- The home page shows the battles once the password is typed in the top-right box.
- Send a few real battles, short and long ones. Each must show up on the page, with its file under `battles/` in the bucket. Checking a battle is real work for the Worker: if some fail with error 1102 or "exceeded CPU", tell us, that is the first thing to adjust.
- In the dashboard, the Worker has no `workers.dev` address and no preview address left.

## Players online
It is the same Worker with a second address, `presence.ofthevalley.cc`, already in `wrangler.toml`: `npx wrangler deploy` creates it. That address only answers these two (and `/health`), never the battles:
- `POST https://presence.ofthevalley.cc/v1/online`: Light AI sends it every 10 minutes.
- `GET https://presence.ofthevalley.cc/v1/online`: open to everybody, answers `{"ok":true,"online":42}`. Light AI shows this number, a Discord bot can read it too.

With the reading password the answer also has who is playing and the versions:
```
curl -H "Authorization: Bearer YOUR_READ_TOKEN" https://presence.ofthevalley.cc/v1/online
```
The number is refreshed once a minute; somebody who closes Light AI leaves it 15 to 20 minutes later. No name, account or IP address is stored, only a random number that is removed the night after. Anybody can send a signal, so take it as a good guess.

## In the Cloudflare dashboard (strongly advised)
- **Security > WAF > Rate limiting rules** on `ofthevalley.cc`: host equals `telemetry.ofthevalley.cc`, counted per IP, 20 requests in 10 seconds, action Block. It stops a flood before it reaches the Worker.

## Later
- Room used: `npx wrangler d1 execute light-replay-telemetry --remote --command="SELECT * FROM usage ORDER BY day DESC LIMIT 10"`
- Junk sent on one day: the two commands at the top of `recount.sql`. **They delete every battle received that day**, so make a backup first. The Worker removes their files from R2 during a following night (03:17 UTC), and never the same day.
- Close the uploads at once: set `MAX_DAY_UPLOADS = "0"` in `wrangler.toml`, then `npx wrangler deploy`.
- Accept a new public model: add it to TowerBench's `public_models.json` or to `agent/model_catalog.py` in Light AI's repo. The Worker reads both every 15 minutes (`PUBLIC_MODELS_URL` and `MODEL_CATALOG_URL` in `wrangler.toml`); if they cannot be read it goes on with the last list, or the one in `worker.js`. `PUBLIC_MODELS` (comma separated SHA-256) still works too.
- SF-Net is always refused (`PRIVATE_MODELS` in `worker.js`), even though TowerBench lists it: its author asked that the model stay private.

## Why there are still limits
Anybody can send battles, there is no account. With no limit at all, one stranger could fill the bucket and run up the bill. So `wrangler.toml` keeps high caps: 100 GB in total, 5 GB and 8,000 battles a day, a fifth of a day for one source. Players should never notice them.

The list of battles has its own cap (`MAX_DB_BYTES`, 450 MB), because a D1 database here stops at 500 MB. With normal battles it is reached first, around 120,000 battles or 25 GB.

## Good to know
- `cloudflare.config.ts` holds the same settings for the newer `cf` tool. Use one or the other, not both.
- Tests, no Cloudflare needed (Node 22.15 or newer): `node --test worker.test.mjs`
- The server cannot prove that a battle was really played. Treat the data as unverified.
