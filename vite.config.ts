import { defineConfig } from "vite";
import { resolve } from "node:path";

export default defineConfig({
  root: "web",
  build: {
    outDir: resolve(__dirname, "web/dist"),
    emptyOutDir: true,
    rollupOptions: {
      input: resolve(__dirname, "web/index.html"),
    },
  },
  server: {
    port: 8771,
    proxy: {
      // Regex (leading `^`) so the proxy doesn't swallow `/api.ts` — the SPA's
      // own module — under Vite's default prefix matching.
      "^/api/": "http://localhost:8770",
    },
  },
});
