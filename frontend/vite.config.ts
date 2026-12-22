import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// The result is part of the Python package, so the dashboard runs without Node.
// Fixed file names: a rebuild without changes gives the same files.
export default defineConfig({
  plugins: [react()],
  build: {
    outDir: "../src/btcbot/api/static",
    emptyOutDir: true,
    assetsInlineLimit: 0,
    rollupOptions: {
      output: { entryFileNames: "app.js", assetFileNames: "app[extname]", chunkFileNames: "[name].js" },
    },
  },
  server: {
    proxy: { "/api": { target: "http://127.0.0.1:8000", ws: true } },
  },
});
