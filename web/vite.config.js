import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  base: "/ui/",
  build: {
    outDir: "dist",
    emptyOutDir: true,
  },
  server: {
    proxy: {
      "/status": "http://127.0.0.1:8765",
      "/events": "http://127.0.0.1:8765",
      "/switch": "http://127.0.0.1:8765",
      "/servers": "http://127.0.0.1:8765",
      "/updates": "http://127.0.0.1:8765",
      "/health": "http://127.0.0.1:8765",
      "/client": "http://127.0.0.1:8765",
      "/metrics": "http://127.0.0.1:8765",
      "/stats": "http://127.0.0.1:8765",
      "/double-vpn": "http://127.0.0.1:8765",
      "/backup": "http://127.0.0.1:8765",
    },
  },
});
