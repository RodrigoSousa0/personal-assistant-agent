import { Bell, Check, Plane } from "lucide-react"
import type { FlightOption, TaskDetail as Detail } from "@/api/types"
import { TaskActions } from "@/components/TaskActions"
import { TaskChange } from "@/components/TaskChange"
import { Waiting } from "@/components/Waiting"
import { Text } from "@/components/ui"
import { useI18n } from "@/i18n"
import { useApp } from "@/lib/app-context"
import { formatDay, formatDuration, formatInstant, formatMoney, formatTime, valueText } from "@/lib/format"
import { stateLabel } from "@/lib/labels"
import { phaseKeys } from "@/lib/phases"
import { fingerprint, reminderKeys } from "@/lib/proof"
import { witnessOf } from "@/lib/witness"
import { closesKeys, hints, outcomeOf, reasonKeys, storyParts, type Action } from "@/screens/TaskDetail"
import { card, divide, Fold, muted, strong, Tag, toneText } from "./ui"

/** KokonutUI boarding pass, in the kit: codes and times, a torn edge, the stub with bags and price. */
function Pass({ o }: { o: FlightOption }) {
  const { t, zone } = useI18n()
  const stops = o.stops === 0 ? t("flightDirect") : o.stops === 1 ? t("flightOneStop") : t("flightStops", { n: o.stops })
  const end = (code: string, at: string, right?: boolean) => (
    <div className={`min-w-0 ${right ? "text-right" : ""}`}>
      <p className={`text-[22px] font-semibold leading-none tracking-tight ${strong}`}>{code}</p>
      <p className={`mt-1.5 text-[14px] font-medium tabular-nums ${strong}`}>
        <time dateTime={at}>{formatTime(at, zone)}</time>
      </p>
      <p className={`text-[12px] ${muted}`}>{formatDay(at, zone)}</p>
    </div>
  )
  return (
    <li className={`${card} overflow-hidden`} data-testid="flight-option">
      <div className="flex flex-col gap-3 p-3.5">
        <p className={`flex items-center gap-2 text-[14px] ${muted}`}>
          <Plane aria-hidden="true" className="size-3.5" />
          <span className="min-w-0 flex-1 truncate">
            <Text value={o.provider} />
          </span>
          {o.availability_uncertain ? <Tag tone="warning">{t("flightUncertain")}</Tag> : null}
        </p>
        <div className="grid grid-cols-[1fr_auto_1fr] items-start gap-3">
          {end(o.from, o.departure_at)}
          <div className="flex flex-col items-center pt-1.5" aria-hidden="true">
            <span className={`text-[12px] tabular-nums ${muted}`}>{formatDuration(o.duration_minutes)}</span>
            <span className="mt-1 h-px w-12 bg-kit-input" />
            <span className={`mt-1 text-[12px] ${muted}`}>{stops}</span>
          </div>
          {end(o.to, o.arrival_at, true)}
        </div>
        <p className="sr-only">
          {o.from} {t("flightTo")} {o.to}, {formatDuration(o.duration_minutes)}, {stops}
        </p>
      </div>
      <div className="flex items-center justify-between gap-3 border-t border-dashed border-kit-border px-3.5 py-2.5">
        <span className={`min-w-0 truncate text-[14px] ${muted}`}>
          <Text value={o.baggage} />
        </span>
        <span className={`text-[16px] font-semibold tabular-nums ${strong}`}>{formatMoney(o.price.minor, o.price.currency)}</span>
      </div>
    </li>
  )
}

export function PhoneFlights({ options }: { options: FlightOption[] }) {
  const { t } = useI18n()
  if (options.length === 0) return null
  return (
    <div className="flex flex-col gap-2" data-testid="flight-options">
      <ul className="flex flex-col gap-2" aria-label={t("flightOptions")}>
        {options.map((o, n) => (
          <Pass key={n} o={o} />
        ))}
      </ul>
      <p className={`px-1 text-[14px] ${muted}`}>{t("nothingBooked")}</p>
    </div>
  )
}

function ActionLine({ entry }: { entry: Action }) {
  const { t, zone } = useI18n()
  const outcome = outcomeOf(entry, t)
  const witness = witnessOf(entry.id, entry.hash)
  return (
    <li className="flex flex-col gap-1">
      <span className={`text-[14px] ${strong}`}>{entry.label}</span>
      <span className="text-[14px]">
        <span className={`font-medium ${toneText[outcome.tone ?? "neutral"]}`}>{outcome.text}</span>
        <time className={`ml-2 text-[12px] whitespace-nowrap ${muted}`} dateTime={entry.at}>
          {formatInstant(entry.at, zone)}
        </time>
      </span>
      {entry.hash ? (
        // Only for matching against the approval card, so it is folded away as on the desktop.
        <details className={`text-[12px] ${muted}`}>
          <summary className="cursor-pointer">{t("details")}</summary>
          <span data-testid="action-fingerprint">{t("fingerprint", { code: fingerprint(entry.hash) })}</span>
        </details>
      ) : null}
      {witness ? (
        <span className={`text-[14px] font-medium ${toneText[witness.state === "match" ? "positive" : "danger"]}`} data-testid="witness">
          {t(witness.state === "match" ? "approvedFromPhone" : "differsFromApproved", { code: witness.approved })}
        </span>
      ) : null}
    </li>
  )
}

/**
 * KokonutUI order status, as the task's story: five steps down one line, each with the time the data
 * proved it and the entries that prove it; an unproven step says what would prove it.
 */
function Steps({ detail }: { detail: Detail }) {
  const { t, zone } = useI18n()
  const { lit, last, buckets, reminders, provenAt } = storyParts(detail)
  return (
    <div className={`${card} p-4`} data-testid="task-story">
      <ol>
        {phaseKeys.map((key, i) => {
          const entries = buckets[i] ?? []
          const state = i === last ? "now" : lit[i] ? "on" : entries.length > 0 ? "open" : "off"
          const at = provenAt(i)
          const done = state === "on" || state === "now"
          return (
            <li key={key} className="relative flex gap-3 pb-5 last:pb-0" data-phase={key} data-state={state}>
              {i < phaseKeys.length - 1 ? (
                <span className={`absolute top-6 bottom-0 left-[11px] w-px ${lit[i + 1] ? "bg-kit-primary" : "bg-kit-input"}`} aria-hidden="true" />
              ) : null}
              <span
                className={`relative z-[1] mt-px flex size-6 shrink-0 items-center justify-center rounded-full ${
                  done ? "bg-kit-primary text-kit-primary-fg" : "bg-kit-card ring-1 ring-kit-input"
                } ${state === "now" ? "ring-4 ring-kit-fg/10" : ""}`}
                aria-hidden="true"
              >
                {done ? <Check className="size-3.5" strokeWidth={2.5} /> : null}
              </span>
              <div className="min-w-0 flex-1">
                <div className="flex items-baseline justify-between gap-3">
                  <h3 className={`text-[14px] font-medium ${done ? strong : muted}`}>{t(key)}</h3>
                  {at ? (
                    <time className={`shrink-0 text-[12px] tabular-nums ${muted}`} dateTime={at}>
                      {formatInstant(at, zone)}
                    </time>
                  ) : state === "open" ? (
                    <span className={`shrink-0 text-[12px] ${toneText.warning}`}>{t("phaseOpen")}</span>
                  ) : null}
                </div>
                {state === "off" ? <p className={`mt-0.5 text-[14px] ${muted}`}>{t(hints[i] ?? "phaseNone")}</p> : null}
                {i === 0
                  ? entries.map((e, n) =>
                      e.kind === "noticed" ? (
                        <blockquote key={n} className="mt-2 border-l-2 border-kit-border pl-3">
                          <p className={`text-[14px] ${strong}`}>
                            {e.dropped ? <span className={muted}>{t("textRemoved")}</span> : <>“<Text value={e.quote} />”</>}
                          </p>
                          <footer className={`mt-1 text-[12px] ${muted}`}>
                            <Text value={e.source} /> · {t("readAt", { when: formatInstant(e.at, zone) })}
                          </footer>
                        </blockquote>
                      ) : null,
                    )
                  : null}
                {i === 1 && entries.length > 0 ? (
                  <ul className="mt-1.5 flex flex-col gap-1">
                    {entries.map((e, n) =>
                      e.kind === "history" ? (
                        <li key={n} className={`flex justify-between gap-3 text-[14px] ${muted}`}>
                          <span>
                            {reasonKeys[e.reason] ? t(reasonKeys[e.reason]!) : e.reason.replaceAll("_", " ")} · {stateLabel(t, e.state)}
                          </span>
                          {/* The step's heading already carries this time; repeat it only when it differs. */}
                          {at && formatInstant(at, zone) === formatInstant(e.at, zone) ? null : (
                            <time className="shrink-0 tabular-nums" dateTime={e.at}>
                              {formatInstant(e.at, zone)}
                            </time>
                          )}
                        </li>
                      ) : null,
                    )}
                  </ul>
                ) : null}
                {i === 2 && detail.preparation && detail.why.next_step === "" ? (
                  <div className="mt-2 flex flex-col gap-2">
                    {detail.preparation.text !== null || detail.preparation.options.length === 0 ? (
                      <p className={`whitespace-pre-line text-[14px] ${strong}`}>
                        <Text value={detail.preparation.text} />
                      </p>
                    ) : null}
                    <PhoneFlights options={detail.preparation.options} />
                  </div>
                ) : null}
                {i === 3 && entries.length > 0 ? (
                  <ul className="mt-2 flex flex-col gap-3">
                    {entries.map((e, n) => (e.kind === "action" ? <ActionLine key={n} entry={e} /> : null))}
                  </ul>
                ) : null}
                {i === 4 && entries.length > 0 ? (
                  <ul className="mt-1.5 flex flex-col gap-1">
                    {entries.map((e, n) =>
                      e.kind === "action" ? (
                        <li key={n} className={`text-[14px] ${muted}`}>
                          <span className={strong}>{e.label}</span> · {e.receipt}
                        </li>
                      ) : null,
                    )}
                  </ul>
                ) : null}
              </div>
            </li>
          )
        })}
      </ol>
      {reminders.length > 0 ? (
        <div className={`mt-4 flex gap-3 border-t border-kit-border pt-4`}>
          <Bell aria-hidden="true" className={`mt-0.5 size-4 shrink-0 ${muted}`} />
          <div className="min-w-0 flex-1">
            <h3 className={`text-[14px] font-medium ${strong}`}>{t("remindersTitle")}</h3>
            <ul className={`mt-1 flex flex-col gap-1 text-[14px] ${muted}`}>
              {reminders.map((r, n) => (
                <li key={n} className="flex justify-between gap-3">
                  {r.state === "pending" ? (
                    <span>{t("storyReminderOn", { when: formatInstant(r.at, zone) })}</span>
                  ) : (
                    <>
                      <span>{t("storyReminder", { state: t(reminderKeys[r.state]) })}</span>
                      <time className="shrink-0 tabular-nums" dateTime={r.at}>
                        {formatInstant(r.at, zone)}
                      </time>
                    </>
                  )}
                </li>
              ))}
            </ul>
          </div>
        </div>
      ) : null}
    </div>
  )
}

/** One task on a phone: the task as the title, then what to do next, the buttons, and its story. */
export function PhoneTaskBody({ detail, awaiting }: { detail: Detail; awaiting: string | null | undefined }) {
  const { t, zone } = useI18n()
  const { lan } = useApp()
  const { why } = detail
  const open = why.state !== "closed" && why.state !== "cancelled"
  const prep = detail.preparation
  const closes = awaiting ? closesKeys[awaiting as keyof typeof closesKeys] : undefined
  return (
    <div className="flex flex-col gap-6">
      <header className="flex flex-col gap-1">
        <h1 className={`text-[24px] font-semibold leading-tight tracking-tight text-balance ${strong}`}>
          <Text value={why.title} />
        </h1>
        <p className={`text-[14px] ${muted}`}>
          {[why.due ? valueText(why.due, zone) : null, stateLabel(t, why.state)].filter(Boolean).join(" · ")}
        </p>
        {closes ? (
          <p className={`text-[14px] ${muted}`} data-testid="closes-when">
            {t(closes)}
          </p>
        ) : null}
      </header>

      {why.next_step !== "" ? (
        <section className={`${card} ${divide} overflow-hidden`} aria-labelledby={`next-${why.id}`}>
          <div className="p-4">
            <h2 id={`next-${why.id}`} className={`text-[14px] font-medium ${muted}`}>
              {t("nextStep")}
            </h2>
            <p className={`mt-1 text-[16px] leading-snug ${strong}`}>
              <Text value={why.next_step} />
            </p>
          </div>
          {prep ? (
            <div className="flex flex-col gap-2 bg-kit-muted p-3" data-testid="next-prepared">
              <p className={`px-1 text-[14px] ${muted}`}>{t("preparedFound")}</p>
              {prep.text !== null && prep.options.length === 0 ? (
                <p className={`whitespace-pre-line px-1 text-[14px] ${strong}`}>
                  <Text value={prep.text} />
                </p>
              ) : null}
              <PhoneFlights options={prep.options} />
              {/* The typed options are the cards; the same list as John wrote it folds away under them. */}
              {prep.text !== null && prep.options.length > 0 ? (
                <div className="px-1">
                  <Fold label={t("preparedNote")}>
                    <p className={`whitespace-pre-line text-[14px] ${strong}`}>
                      <Text value={prep.text} />
                    </p>
                  </Fold>
                </div>
              ) : null}
            </div>
          ) : null}
        </section>
      ) : null}

      {lan ? (
        <Waiting feature="lan" />
      ) : open ? (
        <div className="flex flex-col gap-2">
          <TaskActions task={{ id: why.id, handle: detail.handle, state: why.state }} hint variant="focus" />
          <TaskChange task={{ id: why.id, state: why.state }} />
        </div>
      ) : null}

      <section className="flex flex-col gap-2" aria-labelledby={`story-${why.id}`}>
        <h2 id={`story-${why.id}`} className={`px-1 text-[14px] font-medium ${muted}`}>
          {t("storyTitle")}
        </h2>
        <Steps detail={detail} />
      </section>
    </div>
  )
}
