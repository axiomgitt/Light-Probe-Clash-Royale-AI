import { bindings, defineConfig, triggers } from "cf/config";

export default defineConfig({
	worker: {
		name: "light-replay-telemetry",
		compatibilityDate: "2026-01-01",
		entrypoint: "worker.js",
		// No second address that would go around the domain's own protections, no logs (they would hold IP addresses).
		workersDev: false,
		previewUrls: false,
		observability: { enabled: false },
		domains: ["telemetry.ofthevalley.cc", "presence.ofthevalley.cc"],
		// Every hour: archive aggregate online count. Every night: remove the files of deleted battles.
		triggers: [
			triggers.scheduled({ schedule: "0 * * * *" }),
			triggers.scheduled({ schedule: "17 3 * * *" }),
		],
		env: {
			DB: bindings.d1({
				name: "light-replay-telemetry",
				id: "REPLACE_WITH_D1_DATABASE_ID",
			}),
			// The battle files: a private bucket, put its real name here.
			BUCKET: bindings.r2({ name: "light-replays" }),
			// Same limit as wrangler.toml and worker.js. Without it only a weaker counter in memory is left.
			UPLOAD_LIMIT: bindings.rateLimit({ namespace: "1001", simple: { limit: 30, period: 60 } }),
			READ_LIMIT: bindings.rateLimit({ namespace: "1002", simple: { limit: 120, period: 60 } }),
			ONLINE_LIMIT: bindings.rateLimit({ namespace: "1003", simple: { limit: 10, period: 60 } }),
			// Storage caps, in bytes (see wrangler.toml).
			MAX_TOTAL_BYTES: bindings.text("100000000000"),
			MAX_DAY_BYTES: bindings.text("5000000000"),
			MAX_DB_BYTES: bindings.text("450000000"),
			MAX_DAY_UPLOADS: bindings.text("8000"),
			// Public model lists (see wrangler.toml).
			PUBLIC_MODELS_URL: bindings.text("https://ofthevalley.cc/towerbench/data/public_models.json,https://raw.githubusercontent.com/ofthevalley/towerbench/main/data/public_models.json"),
			MODEL_CATALOG_URL: bindings.text("https://raw.githubusercontent.com/axiomgitt/Light-Probe-Clash-Royale-AI/main/Light_probev1/agent/model_catalog.py"),
			READ_TOKEN: bindings.secret(),
		},
	},
});
