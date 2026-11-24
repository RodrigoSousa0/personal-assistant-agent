import { screen } from "@testing-library/react"
import { expect, test } from "vitest"
import { setReducedMotion } from "@/test/environment"
import { mockApi, renderApp } from "@/test/helpers"

// Acceptance 7. Motion reads the preference once per module load, so this case has its own file.
test("with prefers-reduced-motion the shell is configured to skip transform animation", async () => {
  setReducedMotion(true)
  mockApi()
  renderApp("#/chat")
  const shell = await screen.findByTestId("shell")
  // MotionConfig reducedMotion="user" is what turns the preference into no transform animation.
  expect(shell).toHaveAttribute("data-motion", "user")
  expect(shell).toHaveAttribute("data-reduced-motion", "true")
})
