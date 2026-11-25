// Records which sources the committed build in src/pa/appserver/static came from (AD-36 section 2).
// `node scripts/build-meta.mjs` writes src/pa/appserver/build_info.py after a build; `--check` exits
// 1 when the sources changed since. tests/unit/test_app_build.py recomputes the same hash in Python.
// It is a Python module, not JSON, so the hash can carry the project's inline
// `pragma: allowlist secret` marker: the secret scan reads a 64-hex hash as a possible credential.
//
// The hashes: SHA-256 over every file in sorted order of its POSIX path relative to app/,
// each contributing `<path>\0<bytes>\0`. Line endings are normalised to LF first, so a Windows
// checkout with autocrlf hashes like a Linux one.
import { createHash } from "node:crypto"
import { existsSync, readdirSync, readFileSync, statSync, writeFileSync } from "node:fs"
import { join, relative, sep } from "node:path"
import { fileURLToPath } from "node:url"

const APP = fileURLToPath(new URL("..", import.meta.url))
const OUT = join(APP, "..", "src", "pa", "appserver", "build_info.py")
const STATIC = join(APP, "..", "src", "pa", "appserver", "static")
const ROOTS = ["src", "public", "design/hyaline/project/components/bundle.css", "design/hyaline/project/tokens.css"]
const FILES = ["index.html", "package.json", "package-lock.json", "vite.config.ts", "tsconfig.json"]

function walk(path, found) {
  if (!existsSync(path)) return
  if (statSync(path).isDirectory()) {
    for (const name of readdirSync(path)) walk(join(path, name), found)
  } else {
    found.push(path)
  }
}

function treeHash(base, found) {
  const rel = found.map((p) => relative(base, p).split(sep).join("/")).sort()
  const hash = createHash("sha256")
  for (const path of rel) {
    const bytes = readFileSync(join(base, path))
    const text = bytes.includes(0) ? bytes : Buffer.from(bytes.toString("utf8").replace(/\r\n/g, "\n"), "utf8")
    hash.update(`${path}\0`)
    hash.update(text)
    hash.update("\0")
  }
  return { hash: hash.digest("hex"), files: rel.length }
}

export function sourceHash() {
  const found = []
  for (const root of ROOTS) walk(join(APP, root), found)
  for (const file of FILES) walk(join(APP, file), found)
  return treeHash(APP, found)
}

// The emitted files themselves, so a hand-edited or swapped bundle is caught, not only a stale one.
export function outputHash() {
  const found = []
  walk(STATIC, found)
  return treeHash(STATIC, found)
}

const { hash, files } = sourceHash()
const output = outputHash()
if (process.argv.includes("--check")) {
  const text = existsSync(OUT) ? readFileSync(OUT, "utf8") : ""
  const recorded = (name) => (new RegExp(`${name} = \\(\\s*"([0-9a-f]{64})"`).exec(text) ?? [])[1] ?? null
  if (recorded("SOURCE_SHA256") !== hash) {
    console.error(`The committed app build is stale: run \`npm run build\` in app/ (sources ${hash.slice(0, 12)}, recorded ${String(recorded("SOURCE_SHA256")).slice(0, 12)}).`)
    process.exit(1)
  }
  if (recorded("OUTPUT_SHA256") !== output.hash) {
    console.error(`The committed build files differ from the ones recorded: rebuild with \`npm run build\` in app/ (output ${output.hash.slice(0, 12)}, recorded ${String(recorded("OUTPUT_SHA256")).slice(0, 12)}).`)
    process.exit(1)
  }
  console.log(`App build is current (${files} source files, ${output.files} built files).`)
} else {
  const module = [
    '"""Source hash of the committed app build (AD-36); written by app/scripts/build-meta.mjs."""',
    "",
    "# A SHA-256 of the app sources, not a credential (the secret scan would read it as one).",
    "SOURCE_SHA256 = (",
    `    "${hash}"  # pragma: allowlist secret`,
    ")",
    `SOURCE_FILES = ${files}`,
    "OUTPUT_SHA256 = (",
    `    "${output.hash}"  # pragma: allowlist secret`,
    ")",
    `OUTPUT_FILES = ${output.files}`,
    "",
  ].join("\n")
  writeFileSync(OUT, module)
  console.log(`Wrote build_info.py for ${files} source files.`)
}
