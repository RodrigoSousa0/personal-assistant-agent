import { readFileSync } from "node:fs"
import { join } from "node:path"
import { fireEvent, render, screen } from "@testing-library/react"
import { describe, expect, test } from "vitest"
import { Sheet } from "@/components/ui"
import { mockApi, renderApp } from "@/test/helpers"

// A11Y-250: WCAG 2.1 AA fixes found by the audit of the fixture app.

describe("headings", () => {
  test("a task page steps h1, h2, h3 without skipping a level", async () => {
    mockApi()
    renderApp("#/tasks/obl_trip01")
    await screen.findByRole("heading", { level: 2, name: "How John followed it through" })
    const levels = screen.getAllByRole("heading").map((h) => Number(h.tagName[1]))
    levels.forEach((level, i) => expect(level - (levels[i - 1] ?? 0)).toBeLessThanOrEqual(1))
    expect(screen.getByRole("heading", { level: 1 })).toBeInTheDocument()
  })
})

describe("keyboard", () => {
  test("every keyboard-reachable control kind gets the focus ring", () => {
    const css = readFileSync(join(__dirname, "styles", "console.css"), "utf8")
    const rule = css.match(/:where\(([^)]*)\):focus-visible \{\s*outline: 2px/)?.[1] ?? ""
    for (const kind of ["a", "button", "input", "select", "textarea", "summary"]) expect(rule.split(/,\s*/)).toContain(kind)
  })

  test("a sheet keeps Tab inside, including a select and a details summary", () => {
    render(
      <Sheet label="Test sheet" onClose={() => undefined}>
        <button type="button">first</button>
        <details>
          <summary>more</summary>
        </details>
        <select aria-label="pick">
          <option>one</option>
        </select>
      </Sheet>,
    )
    const dialog = screen.getByRole("dialog", { name: "Test sheet" })
    const select = screen.getByRole("combobox", { name: "pick" })
    select.focus()
    fireEvent.keyDown(dialog, { key: "Tab" })
    // The select is the last control, so Tab wraps to the first one (the close button).
    expect(document.activeElement).not.toBe(select)
    expect(dialog.contains(document.activeElement)).toBe(true)
  })
})

describe("touch targets", () => {
  test("the same-message link on a task row is 44px tall on a phone", async () => {
    mockApi()
    renderApp("#/tasks")
    const note = (await screen.findAllByTestId("same-source"))[0]
    expect(note).toHaveClass("min-h-11")
  })
})
