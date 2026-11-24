import { render, screen } from "@testing-library/react"
import { App } from "./App"

test("the shell renders the product name", () => {
  render(<App />)
  expect(screen.getByRole("heading", { name: "John AI" })).toBeInTheDocument()
})
