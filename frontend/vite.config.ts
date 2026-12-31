import { readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";
import { parse } from "yaml";

const rootDir = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const config = parse(readFileSync(resolve(rootDir, "config.yaml"), "utf-8"));
const serverHost = config?.server?.host ?? "127.0.0.1";
const serverPort = config?.server?.port ?? 18420;

export default defineConfig({
  plugins: [react()],
  server: {
    host: "127.0.0.1",
    port: 5173,
    proxy: {
      "/api": `http://${serverHost}:${serverPort}`,
    },
  },
});
