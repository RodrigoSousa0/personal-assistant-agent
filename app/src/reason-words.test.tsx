import { expect, test } from "vitest"
import { makeT } from "@/i18n"
import { reasonKeys } from "@/screens/TaskDetail"

// AUDIT7: every reason the obligation ledger writes to a task's history has words; the fallback
// (the code with spaces) was showing "owner created" on every task added in chat.
const t = makeT()

test.each([
  ["owner_created", "You added it"],
  ["expired_unanswered", "Dropped: nobody answered it in time"],
  ["stale_on_arrival", "Dropped: it was already out of date when John read it"],
])("the history reason %s reads %s", (code, words) => {
  const key = reasonKeys[code]
  expect(key).toBeDefined()
  expect(t(key!)).toBe(words)
})
