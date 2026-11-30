import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// In development (npm run dev) the interface runs on Vite's server and sends
// /api calls to the backend. In Docker, nginx does the same (nginx.conf).
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: { "/api": process.env.API_URL ?? "http://localhost:8000" },
  },
});
