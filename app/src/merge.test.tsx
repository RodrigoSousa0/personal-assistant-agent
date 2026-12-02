import { describe, expect, test } from "vitest"
import { turnAnswered, turnErased } from "@/api/fixtures"
import { merge } from "@/screens/Chat"

describe("chat merge", () => {
  test("an erased turn wins over an answered copy, in either order", () => {
    const answered = { ...turnAnswered, turn_id: "turn_9" }
    const erased = { ...turnErased, turn_id: "turn_9" }
    expect(merge([[answered], [erased]])[0]?.state).toBe("erased")
    expect(merge([[erased], [answered]])[0]?.state).toBe("erased")
  })
})
