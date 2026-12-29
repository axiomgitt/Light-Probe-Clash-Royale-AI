-- After deleting battles by hand, so the freed space can be used again at once:
--   npx wrangler d1 execute light-replay-telemetry --remote --command="DELETE FROM replays WHERE received_on = '2026-12-28'"
--   npx wrangler d1 execute light-replay-telemetry --remote --file=recount.sql
-- The files in R2 are removed by the Worker the next night.
DELETE FROM replay_blobs WHERE replay_sha256 NOT IN (SELECT replay_sha256 FROM replays);
DELETE FROM usage;
INSERT INTO usage (day, uploads, bytes)
SELECT r.received_on, COUNT(*), SUM(COALESCE(f.bytes, LENGTH(b.payload_gz), 0) + COALESCE(LENGTH(r.deck0), 4) + COALESCE(LENGTH(r.deck1), 4) + 2000)
FROM replays r LEFT JOIN replay_files f ON f.replay_sha256 = r.replay_sha256
LEFT JOIN replay_blobs b ON b.replay_sha256 = r.replay_sha256 GROUP BY r.received_on;
INSERT INTO usage (day, uploads, bytes)
SELECT 'total', COALESCE(SUM(uploads), 0), COALESCE(SUM(bytes), 0) FROM usage;
INSERT INTO usage (day, uploads, bytes)
SELECT 'db', COUNT(*), COALESCE(SUM(COALESCE(LENGTH(b.payload_gz), 0) + COALESCE(LENGTH(r.deck0), 4) + COALESCE(LENGTH(r.deck1), 4) + 2000), 0)
FROM replays r LEFT JOIN replay_blobs b ON b.replay_sha256 = r.replay_sha256;
