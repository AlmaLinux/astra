import { fileURLToPath, URL } from "node:url";

import vue from "@vitejs/plugin-vue";
import { defineConfig } from "vite";

import { buildEntrypointInputs } from "./src/config/viteEntrypoints";

export default defineConfig(({ command }) => ({
  appType: "custom",
  base: command === "build" ? "/static/bundler/" : "/",
  plugins: [vue()],
  resolve: {
    alias: {
      "@": fileURLToPath(new URL("./src", import.meta.url)),
    },
  },
  server: {
    host: "0.0.0.0",
    port: 5173,
    strictPort: true,
    watch: {
      usePolling: true,
    },
  },
  build: {
    manifest: "manifest.json",
    outDir: "dist",
    emptyOutDir: true,
    rolldownOptions: {
      input: buildEntrypointInputs(new URL("./", import.meta.url)),
      output: {
        // The lazily loaded editor is too big for one chunk: the language parsers (HTML with its
        // embedded JS and CSS) and the linter go apart from the editor core.
        codeSplitting: {
          groups: [
            { name: "editor-languages", test: /node_modules[\\/](?:@codemirror[\\/]lang-|@lezer[\\/](?:html|css|javascript))/ },
            { name: "editor-lint", test: /node_modules[\\/](?:htmlhint|@codemirror[\\/]lint)/ },
          ],
        },
      },
    },
  },
}));