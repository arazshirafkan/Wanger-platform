import { fileURLToPath } from "node:url";

import react from "@vitejs/plugin-react";
import { loadEnv, type Plugin } from "vite";
import { defineConfig } from "vitest/config";

/** Cloudflare Pages reads `_headers`; the policy names the one API origin this build talks to. */
function headers(platform: string): Plugin {
  const policy = [
    "default-src 'none'",
    "script-src 'self'",
    "style-src 'self'",
    "img-src 'self' data: blob:",
    "font-src 'self'",
    "manifest-src 'self'",
    "worker-src 'self'",
    `connect-src ${platform}`,
    "base-uri 'none'",
    "form-action 'none'",
    "frame-ancestors 'none'",
  ].join("; ");
  const source = `/*
  Content-Security-Policy: ${policy}
  Strict-Transport-Security: max-age=31536000
  X-Content-Type-Options: nosniff
  Referrer-Policy: no-referrer
  Permissions-Policy: camera=(), microphone=(), geolocation=()
/assets/*
  Cache-Control: public, max-age=31536000, immutable
`;
  return {
    name: "headers",
    apply: "build",
    generateBundle() {
      this.emitFile({ type: "asset", fileName: "_headers", source });
    },
  };
}

export default defineConfig(({ mode, command }) => {
  const platform = loadEnv(mode, process.cwd(), "VITE_").VITE_PLATFORM_URL ?? process.env.VITE_PLATFORM_URL;
  if (command === "build" && !platform) throw new Error("set VITE_PLATFORM_URL, for example https://id.example.com");
  return {
    plugins: [react(), headers(platform ?? "")],
    resolve: { alias: { "@sdk": fileURLToPath(new URL("../sdks/typescript/src", import.meta.url)) } },
    server: { port: 5173, strictPort: true, fs: { allow: [".."] } },
    test: { environment: "jsdom", env: { VITE_PLATFORM_URL: "http://platform.test" } },
  };
});
