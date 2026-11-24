import { MotionConfig } from "motion/react"

// Placeholder shell from APP-0. APP-2 replaces it with the real app: Today, Chat, Tasks, Memory
// and More, laid out as a sidebar on desktop and a bottom tab bar on a phone (AD-36 section 1).
export function App() {
  return (
    <MotionConfig reducedMotion="user">
      <div className="hy-backdrop min-h-screen p-6">
        <main className="hy-glass mx-auto max-w-xl rounded-xl p-6">
          <h1 className="text-2xl font-semibold">John AI</h1>
          <p className="mt-2 text-ink-muted">The app is being built.</p>
        </main>
      </div>
    </MotionConfig>
  )
}
