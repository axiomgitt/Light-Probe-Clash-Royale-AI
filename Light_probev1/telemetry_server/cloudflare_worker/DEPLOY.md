# Light replay server: how to put this version online

New in this version: the battle files go to **R2**, the D1 database only keeps the list of battles. Room for about 120,000 battles instead of 2,000, and one player can send up to 1,600 battles a day instead of 40, so old battles get through in one go.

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
   Only if your `replays` table still has a column called `received_at_utc` (first test version), run this too:
   ```
   npx wrangler d1 execute light-replay-telemetry --remote --command="ALTER TABLE replays RENAME COLUMN received_at_utc TO received_on"
   ```
5. Create the bucket (skip this if you already have one, and put its name in `bucket_name` in `wrangler.toml`):
   ```
   npx wrangler r2 bucket create light-replays
   ```
   Use a bucket made for this only, and keep it **private**: no `r2.dev` address, no custom domain. Otherwise the reading password protects nothing.
6. Set the reading password. Long and random, 40 characters or more, from a password manager. Do not send it in a public channel:
   ```
   npx wrangler secret put READ_TOKEN
   ```
   Without this secret (or under 16 characters) nobody can read the battles. The old version did the opposite: no secret meant everybody could read.
7. Put it online:
   ```
   npx wrangler deploy
   ```
   If it says the domain already has a DNS record or belongs to another Worker, stop and check in the dashboard which one it is before you accept to replace it.

## Check
- `https://telemetry.ofthevalley.cc/health` answers `{"ok":true}`.
- `https://telemetry.ofthevalley.cc/v1/stats` answers `unauthorized`.
- The home page shows the battles once the password is typed in the top-right box.
- Send a few real battles, short and long ones. Each must show up on the page, with its file under `battles/` in the bucket. Checking a battle is real work for the Worker: if some fail with error 1102 or "exceeded CPU", tell us, that is the first thing to adjust.
- In the dashboard, the Worker has no `workers.dev` address and no preview address left.

## In the Cloudflare dashboard (strongly advised)
- **Security > WAF > Rate limiting rules** on `ofthevalley.cc`: host equals `telemetry.ofthevalley.cc`, counted per IP, 20 requests in 10 seconds, action Block. It stops a flood before it reaches the Worker.

## Later
- Room used: `npx wrangler d1 execute light-replay-telemetry --remote --command="SELECT * FROM usage ORDER BY day DESC LIMIT 10"`
- Junk sent on one day: the two commands at the top of `recount.sql`. **They delete every battle received that day**, so make a backup first. The Worker removes their files from R2 during a following night (03:17 UTC), and never the same day.
- Close the uploads at once: set `MAX_DAY_UPLOADS = "0"` in `wrangler.toml`, then `npx wrangler deploy`.
- Accept a new public model: add its SHA-256 to `PUBLIC_MODELS` under `[vars]` (comma separated).

## Why there are still limits
Anybody can send battles, there is no account. With no limit at all, one stranger could fill the bucket and run up the bill. So `wrangler.toml` keeps high caps: 100 GB in total, 5 GB and 8,000 battles a day, a fifth of a day for one source. Players should never notice them. At 100 GB, R2 storage is about $1.35 a month (first 10 GB free, then $0.015 per GB, December 2026).

The list of battles has its own cap (`MAX_DB_BYTES`, 450 MB), because a D1 database here stops at 500 MB. With normal battles it is reached first, around 120,000 battles or 25 GB.

## Good to know
- `cloudflare.config.ts` holds the same settings for the newer `cf` tool. Use one or the other, not both.
- Tests, no Cloudflare needed (Node 22.15 or newer): `node --test worker.test.mjs`
- The server cannot prove that a battle was really played. Treat the data as unverified.
