import { screen, within } from "@testing-library/react"
import { describe, expect, test } from "vitest"
import { taskDetails } from "@/api/fixtures"
import { formatDuration, formatMoney } from "@/lib/format"
import { mockApi, ok, renderApp } from "@/test/helpers"

// FLIGHT-VIEW: the typed flight options John prepared, on the travel task's page.

describe("flight options on the trip task", () => {
  test("render cheapest first with route, Brussels times, duration, stops, price and baggage", async () => {
    mockApi()
    renderApp("#/tasks/obl_trip01")
    const list = await screen.findByTestId("flight-options")
    const rows = within(list).getAllByTestId("flight-option")
    expect(rows).toHaveLength(3)
    expect(rows.map((r) => within(r).getByText(/^€/).textContent)).toEqual(["€96.00", "€112.00", "€128.00"])
    const first = rows[0]!
    // The route reads "BRU to LIS" to a screen reader; the arrow is decoration.
    expect(first.querySelector(".john-row__title")?.textContent).toMatch(/BRU\s*→\s*to\s*LIS/)
    // 20:05 UTC is 21:05 in Brussels, and the arrival the next day carries its own day.
    expect(first).toHaveTextContent("Tue 22 Dec, 21:05 – Wed 23 Dec, 02:35 · 5 h 30 min · 1 stop")
    expect(first).toHaveTextContent("Synthetic Air · Personal item only")
    expect(within(first).queryByText("Availability not confirmed")).toBeNull()
    expect(rows[1]).toHaveTextContent("Wed 23 Dec, 18:40 – 21:30 · 2 h 50 min · Direct")
    expect(within(rows[1]!).getByText("Availability not confirmed")).toBeInTheDocument()
    expect(within(list).getByText("Nothing is booked. Book it yourself when you are ready.")).toBeInTheDocument()
    // Observed web data is never a link.
    expect(list.querySelector("a")).toBeNull()
    // The preparation text still shows beside the options.
    expect(within(screen.getByTestId("next-prepared")).getByText(/Three flights found/)).toBeInTheDocument()
  })

  test("an empty list shows no options and no booking line", async () => {
    const trip = taskDetails.obl_trip01!
    mockApi({ "/tasks/obl_trip01": ok({ ...trip, preparation: { ...trip.preparation!, options: [] } }) })
    renderApp("#/tasks/obl_trip01")
    await screen.findByTestId("next-prepared")
    expect(screen.queryByTestId("flight-options")).toBeNull()
    expect(screen.queryByText(/Nothing is booked/)).toBeNull()
  })

  test("options without a text show no 'Hidden' line, and hidden option text says Hidden", async () => {
    const trip = taskDetails.obl_trip01!
    const options = trip.preparation!.options.map((o) => ({ ...o, provider: null, baggage: null, fare_conditions: null }))
    mockApi({ "/tasks/obl_trip01": ok({ ...trip, preparation: { at: trip.preparation!.at, text: null, options } }) })
    renderApp("#/tasks/obl_trip01")
    const prepared = await screen.findByTestId("next-prepared")
    expect(within(prepared).getAllByTestId("flight-option")).toHaveLength(3)
    expect(within(prepared).getAllByText("Hidden")).toHaveLength(6) // provider and baggage, per row
  })
})

describe("money and duration", () => {
  test("price comes from integer minor units in the currency's own scale", () => {
    expect(formatMoney(12999, "EUR", "en")).toBe("€129.99")
    expect(formatMoney(9600, "EUR", "pt").replace(/\s/g, " ")).toBe("96,00 €")
    expect(formatMoney(5, "GBP", "en")).toBe("£0.05")
    // A currency without minor units is not divided by 100.
    expect(formatMoney(1500, "JPY", "en")).toMatch(/1,500$/)
  })

  test("duration in hours and minutes", () => {
    expect(formatDuration(170)).toBe("2 h 50 min")
    expect(formatDuration(45)).toBe("45 min")
    expect(formatDuration(120)).toBe("2 h")
  })
})
