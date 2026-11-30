// Folds the demo build (app/dist-demo, Vite mode "demo") into one self-contained index.html: the
// stylesheet becomes a <style>, the script an inline module, and every other emitted file is
// removed. The fonts are already data URIs (assetsInlineLimit in the demo config). The result opens
// from disk and makes no network request, which is what an artifact frame needs (APP-7).
// `--check` only verifies an existing bundle: one file, no external reference.
import { existsSync, readdirSync, readFileSync, rmSync, statSync, writeFileSync } from "node:fs"
import { join, relative, sep } from "node:path"
import { fileURLToPath } from "node:url"

const OUT = fileURLToPath(new URL("../dist-demo", import.meta.url))
const INDEX = join(OUT, "index.html")

function files(dir, found = []) {
  for (const name of readdirSync(dir)) {
    const path = join(dir, name)
    if (statSync(path).isDirectory()) files(path, found)
    else found.push(path)
  }
  return found
}

function check(html) {
  const problems = []
  if (/<script\b[^>]*\ssrc=/i.test(html)) problems.push("a script with src")
  if (/<link\b[^>]*rel=["']?(stylesheet|modulepreload|icon)/i.test(html)) problems.push("a linked stylesheet, preload or icon")
  // A url() that loads a file: a path, a relative asset or a remote address (data: and #fragment stay).
  if (/url\(\s*["']?(?:https?:|\/\/|\/[a-z]|\.\.?\/|assets\/)/i.test(html)) problems.push("a url() that loads a file")
  if (/(?:src|href)=["'](?!data:|#|javascript:void)[^"']+["']/i.test(html.replace(/<script[\s\S]*?<\/script>|<style[\s\S]*?<\/style>/gi, ""))) {
    problems.push("an attribute that loads a file")
  }
  const rest = files(OUT).filter((f) => f !== INDEX)
  if (rest.length > 0) problems.push(`other files: ${rest.map((f) => relative(OUT, f).split(sep).join("/")).join(", ")}`)
  return problems
}

if (!existsSync(INDEX)) {
  console.error("dist-demo/index.html is missing: run `vite build --mode demo` first.")
  process.exit(1)
}

let html = readFileSync(INDEX, "utf8")

if (!process.argv.includes("--check")) {
  const read = (ref) => readFileSync(join(OUT, ref.replace(/^\.?\//, "")), "utf8")
  html = html.replace(/<link\b[^>]*rel="stylesheet"[^>]*href="([^"]+)"[^>]*>/g, (_, ref) => `<style>\n${read(ref)}\n</style>`)
  html = html.replace(/<script\b([^>]*)\ssrc="([^"]+)"([^>]*)><\/script>/g, (_, before, ref, after) => {
    // A module script may contain "</script" inside a string; escape it so the HTML parser keeps going.
    const code = read(ref).replace(/<\/script/gi, "<\\/script")
    const attrs = `${before}${after}`.replace(/\scrossorigin(="[^"]*")?/g, "")
    return `<script${attrs}>\n${code}\n</script>`
  })
  // The favicon lives in public/, which the demo does not copy: drop the link rather than point at
  // nothing.
  html = html.replace(/\s*<link\b[^>]*rel="icon"[^>]*>/g, "")
  for (const file of files(OUT)) if (file !== INDEX) rmSync(file)
  for (const name of readdirSync(OUT)) {
    const path = join(OUT, name)
    if (statSync(path).isDirectory()) rmSync(path, { recursive: true, force: true })
  }
  writeFileSync(INDEX, html)
}

const problems = check(html)
if (problems.length > 0) {
  console.error(`The demo bundle is not self-contained: ${problems.join("; ")}.`)
  process.exit(1)
}
console.log(`Wrote one self-contained dist-demo/index.html (${(statSync(INDEX).size / 1024).toFixed(0)} KiB).`)
