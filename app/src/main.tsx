import { StrictMode } from "react"
import { createRoot } from "react-dom/client"
import { App } from "./App"
import { startSession } from "./api/session"
import { installDemoRouting, restorePlace } from "./lib/route"
import { PairRoute, readPairFragment } from "./screens/Pair"
import "./styles/app.css"

// The demo bundle runs inside an artifact frame: it marks itself and routes hash links in memory
// when the frame refuses to write the address. `MODE` is "production" in the served build, so this
// branch and `installDemoRouting` leave it.
if (import.meta.env.MODE === "demo") {
  document.documentElement.dataset.demo = "john-demo"
  installDemoRouting()
}

// The phone's pairing link (AD-39) and the login fragment are read and removed here, before React
// renders, so each is used once.
const pairing = window.location.pathname === "/pair"
const pair = pairing ? readPairFragment() : null
const bootstrap = pairing ? undefined : startSession()
if (!pairing) restorePlace()

const root = document.getElementById("root")
if (root) {
  createRoot(root).render(
    <StrictMode>{pairing ? <PairRoute pair={pair} /> : <App bootstrap={bootstrap} />}</StrictMode>,
  )
}
