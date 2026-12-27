import { bindings, defineConfig } from "cf/config";

export default defineConfig({
	worker: {
		name: "light-replay-telemetry",
		compatibilityDate: "2026-01-01",
		entrypoint: "worker.js",
		domains: ["telemetry.ofthevalley.cc"],
		env: {
			DB: bindings.d1({
				name: "light-replay-telemetry",
				id: "REPLACE_WITH_D1_DATABASE_ID",
			}),
		},
	},
});
