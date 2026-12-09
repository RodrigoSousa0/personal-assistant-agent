import { render } from "@testing-library/react"
import { afterEach, expect, test, vi } from "vitest"
import { memory } from "@/api/fixtures"
import { MemoryTimeline } from "@/components/MemoryTimeline"
import { I18nProvider } from "@/i18n"

// AUDIT7: at 1280 beside the inspector the timeline box is ~606px wide; a fixed 760-unit drawing
// put today's line past the edge, behind a sideways scroll. The drawing now takes the box's width.

afterEach(() => vi.unstubAllGlobals())

function stubBox(width: number) {
  vi.stubGlobal(
    "ResizeObserver",
    class {
      constructor(private readonly callback: () => void) {}
      observe() {
        this.callback()
      }
      disconnect() {}
    },
  )
  vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(width)
}

const now = Date.parse("2026-12-09T12:00:00Z")
const draw = () =>
  render(
    <I18nProvider zone="Europe/Brussels">
      <MemoryTimeline data={memory} now={now} needle="" />
    </I18nProvider>,
  )

test("the wide timeline is drawn at its box's width, so today needs no sideways scroll", () => {
  stubBox(606)
  const { container } = draw()
  // 606px less the box's 16px padding on each side.
  expect(container.querySelector("svg")?.getAttribute("viewBox")).toMatch(/^0 0 574 /)
})

test("a very narrow box keeps a floor so the 12px labels never squash", () => {
  stubBox(400)
  const { container } = draw()
  expect(container.querySelector("svg")?.getAttribute("viewBox")).toMatch(/^0 0 560 /)
})
