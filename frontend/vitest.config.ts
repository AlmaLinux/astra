import { fileURLToPath } from "node:url";

import vue from "@vitejs/plugin-vue";
import { defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [vue()],
  resolve: {
    alias: {
      // The package has no exports map, so Node would load its CJS build, which registers on a second
      // copy of Chart.js. Its ESM entry (what the production build uses) shares the page's Chart.js.
      "chartjs-scale-timestack": fileURLToPath(
        new URL("./node_modules/chartjs-scale-timestack/dist/index.esm.js", import.meta.url),
      ),
    },
  },
  test: {
    environment: "jsdom",
    include: ["src/**/*.test.ts"],
    setupFiles: ["src/__tests__/setup.ts"],
  },
});
