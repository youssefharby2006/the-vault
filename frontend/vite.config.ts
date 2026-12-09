import path from "node:path";

import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: { "@": path.resolve(__dirname, "./src") },
  },
  server: {
    port: 5173,
    // Bound to all interfaces so the dev build is reachable from another
    // machine on the LAN, which is how this product is actually used.
    host: true,
    // A file edited on Windows and read through a Docker bind mount fires no
    // inotify event inside the container, so the watcher never wakes and the
    // dev server keeps serving the modules it read at startup. The symptom is
    // an edit that appears to have no effect: the file on disk is current, the
    // page is not, and reloading the browser does not help because the stale
    // copy is the server's. Polling is the fix, and it costs a little CPU, so
    // it is on only where it is needed. Compose sets this; a host `npm run
    // dev` leaves it unset and keeps native events.
    watch: process.env.VITE_USE_POLLING
      ? { usePolling: true, interval: 300 }
      : undefined,
    proxy: {
      "/api": {
        target: process.env.VITE_API_TARGET || "http://localhost:8000",
        changeOrigin: true,
      },
    },
  },
  build: {
    target: "es2022",
    sourcemap: true,
    rollupOptions: {
      output: {
        // Split the vendor shell out so a page-level change does not
        // invalidate the whole bundle on a slow internal network.
        manualChunks: {
          react: ["react", "react-dom", "react-router-dom"],
          radix: [
            "@radix-ui/react-dialog",
            "@radix-ui/react-dropdown-menu",
            "@radix-ui/react-tooltip",
            "@radix-ui/react-scroll-area",
          ],
        },
      },
    },
  },
});
