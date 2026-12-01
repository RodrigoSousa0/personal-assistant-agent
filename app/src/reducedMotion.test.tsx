import { screen, waitFor } from "@testing-library/react"
import { expect, test } from "vitest"
import { setReducedMotion } from "@/test/environment"
import { mockApi, renderApp } from "@/test/helpers"

// Acceptance 7 and 25. Motion reads the preference once per module load, so this case has its own file.
test("with prefers-reduced-motion the shell is configured to skip transform animation", async () => {
  setReducedMotion(true)
  mockApi()
  renderApp("#/chat")
  const shell = await screen.findByTestId("shell")
  // MotionConfig reducedMotion="user" is what turns the preference into no transform animation.
  expect(shell).toHaveAttribute("data-motion", "user")
  expect(shell).toHaveAttribute("data-reduced-motion", "true")
  // The entrance of the view carries no transform once it has settled.
  const main = document.getElementById("main") as HTMLElement
  await waitFor(() => expect(main.style.transform).not.toMatch(/translate|scale/))
})

test("under reduced motion the open approval has no beam, and nothing else turns", async () => {
  setReducedMotion(true)
  mockApi()
  const { container } = renderApp("#/today")
  const card = await screen.findByTestId("focus-card")
  expect(card).toHaveAttribute("data-focus", "approval")
  expect(card).not.toHaveClass("hy-beam")
  expect(container.querySelector(".hy-beam, .hy-spin, .hy-orbit")).toBeNull()
})
