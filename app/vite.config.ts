/// <reference types="vitest/config" />
import { readFileSync, writeFileSync } from "node:fs"
import { resolve } from "node:path"
import { fileURLToPath, URL } from "node:url"
import tailwindcss from "@tailwindcss/vite"
import react from "@vitejs/plugin-react"
import { defineConfig, type Plugin } from "vite"

// The repository's end-of-file hook rewrites any text file that does not end in exactly one
// newline; emitting every text file that way keeps a fresh build byte-identical to the committed one.
function finalNewline(): Plugin {
  return {
    name: "final-newline",
    enforce: "post",
    // On disk, after every other plugin (Vite's CSS is emitted late), so nothing escapes it.
    writeBundle(options, bundle) {
      for (const name of Object.keys(bundle)) {
        if (!/\.(css|js|html|svg|json)$/.test(name)) continue
        const path = resolve(options.dir ?? "", name)
        const text = readFileSync(path, "utf8")
        const once = `${text.replace(/\n+$/, "")}\n`
        if (once !== text) writeFileSync(path, once)
      }
    },
  }
}

// The demo bundle (`npm run build:demo`, APP-7): the same app in Vite mode "demo", built into the
// ignored dist-demo/ as one script, one stylesheet and the fonts inlined as data, which
// scripts/inline-demo.mjs then folds into a single self-contained index.html for the artifact.
// Nothing of this reaches the served build: it only applies in that mode.
const demo = {
  base: "./",
  publicDir: false as const,
  build: {
    outDir: "dist-demo",
    emptyOutDir: true,
    assetsInlineLimit: 100_000_000,
    cssCodeSplit: false,
    modulePreload: false,
    sourcemap: false,
    chunkSizeWarningLimit: 4000,
    rollupOptions: { output: { inlineDynamicImports: true } },
  },
}

// The build lands inside the Python package so an owner never needs Node (AD-36 section 2).
export default defineConfig(({ mode }) => ({
  plugins: [react(), tailwindcss(), finalNewline()],
  base: "/",
  resolve: {
    alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) },
  },
  // No build-time environment reaches the bundle: nothing a shell exports can be inlined into it.
  envPrefix: "JOHN_APP_NEVER_",
  build: mode === "demo" ? demo.build : {
    outDir: "../src/pa/appserver/static",
    emptyOutDir: true,
    rollupOptions: {
      output: {
        // React and React DOM in their own chunk: the secret scan skips only this file (React
        // DOM's `type === "password"` input check reads as a secret); the app's own code and CSS
        // stay scanned.
        manualChunks(id) {
          if (/[\\/]node_modules[\\/](react|react-dom|scheduler)[\\/]/.test(id)) return "vendor-react"
          // Other libraries apart too, so no built file passes the 500 KB repository limit.
          if (/[\\/]node_modules[\\/]/.test(id)) return "vendor"
          return undefined
        },
      },
    },
    // No inline scripts or styles: the server sends `Content-Security-Policy: default-src 'self'`.
    assetsInlineLimit: 0,
    sourcemap: false,
  },
  ...(mode === "demo" ? { base: demo.base, publicDir: demo.publicDir } : {}),
  server: {
    // `npm run dev` talks to a local `john run`; never to anything else.
    proxy: { "/api": "http://127.0.0.1:8765" },
  },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["./src/test/setup.ts"],
    css: false,
    // Screens poll and probe on mount, and the walk-through tests visit every screen: 5 s is too
    // tight on a busy machine and says nothing about the code.
    testTimeout: 20_000,
  },
}))
