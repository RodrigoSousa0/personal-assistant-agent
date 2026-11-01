# Laptop probe item: does `If-Match` on `events.delete` behave as documented? (S0b, N3)

Status: **not verified**. Nothing here has been run. The Calendar API reference lists
`calendar.events.owned` among the scopes of `events.delete` and the version-resources guide says a
modification **or deletion** with `If-Match` fails with 412 when the ETag is stale, but no request
was sent to Google from this repository. The code (`GoogleCalendarWriter._delete`) and its tests
rest on that documentation and a local stand-in (`tests/calendar_server.py`), not on a live answer.

Do this on the owner's laptop, with a **throw-away calendar event that the owner created for the
test**, never an event that matters. Record only capability facts (which status came back), never
event titles, times, IDs, ETags or account names (lessons: the repository holds no data derived
from the owner's calendar).

## Method

1. Make sure `john google consent` has granted the calendar write scope (`calendar.events.owned`).
2. Create the test event through John AI (a normal owner-chat create). Note its ETag from a read
   (`GoogleCalendarWriter.readback` or the Calendar API explorer), but do not paste it anywhere.
3. **Stale precondition.** Change the event once from the Google Calendar app (any harmless edit,
   such as the description), so its ETag moves. Then send the delete with the old ETag in
   `If-Match`.
   - Expected: HTTP 412, event still present.
   - Record: `412` or the status actually seen; whether the event survived.
4. **Fresh precondition.** Read the new ETag, send the delete with it.
   - Expected: HTTP 204 (or 200) and the event is gone from the calendar.
   - Record: the status seen; whether `sendUpdates=none` was honoured (no mail to a guest; use an
     event with no guests).
5. **Already gone.** Send the same delete a second time.
   - Expected: HTTP 410 (or 404).
   - Record: which of the two.
6. **Read-back.** `GET` the event after step 4.
   - Expected: 404 or 410, or `200` with `status: cancelled`.
   - Record which one. `GoogleCalendarWriter.is_gone` accepts all three.
7. **Scope.** Repeat step 4 once with a grant that holds only `calendar.events.owned` (no broader
   calendar scope), to confirm no new consent is needed.

## What to write back

Add one dated line to `docs/probes/results.md` under the capability facts:
`calendar events.delete with If-Match: <works | fails: status>`, and flip the "not verified" note
in `docs/operations.md` (section "Owner-chat calendar writes, notes and chat skills"). If step 3
returns anything other than 412, stop: a delete that ignores `If-Match` could remove an event that
changed since the owner saw it, and the adapter must not be enabled until the code is reviewed.

The orchestrator, not an implementing agent, runs this and writes the result.
