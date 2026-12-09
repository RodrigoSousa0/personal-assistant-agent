import { render } from "@testing-library/react"
import { afterEach, expect, test, vi } from "vitest"
import { ReplyText } from "@/components/tools/parts"
import { I18nProvider } from "@/i18n"

// A tool button's answer is drawn under its whole section (More → Sources puts it below the sender
// form), so it scrolls itself into view: without that, "Check that Gmail works" looked like nothing.
afterEach(() => {
  delete (Element.prototype as { scrollIntoView?: unknown }).scrollIntoView
})

test("a new reply scrolls itself into view, and a repeated one does not move the page again", () => {
  const scroll = vi.fn()
  Element.prototype.scrollIntoView = scroll
  const view = (text: string | null) => (
    <I18nProvider zone="Europe/Brussels">
      <ReplyText text={text} />
    </I18nProvider>
  )
  const { rerender } = render(view(null))
  expect(scroll).not.toHaveBeenCalled()
  rerender(view("Gmail works."))
  expect(scroll).toHaveBeenCalledTimes(1)
  expect(scroll).toHaveBeenCalledWith({ block: "nearest" })
  rerender(view("Gmail works."))
  expect(scroll).toHaveBeenCalledTimes(1)
  rerender(view("WhatsApp works."))
  expect(scroll).toHaveBeenCalledTimes(2)
})
