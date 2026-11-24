import { StrictMode } from "react"
import { createRoot } from "react-dom/client"
import { App } from "./App"
import { startSession } from "./api/session"
import "./styles/app.css"

// The login fragment is read and removed here, before React renders, so it is exchanged once.
const bootstrap = startSession()

const root = document.getElementById("root")
if (root) {
  createRoot(root).render(
    <StrictMode>
      <App bootstrap={bootstrap} />
    </StrictMode>,
  )
}
