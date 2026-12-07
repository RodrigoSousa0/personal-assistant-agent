import { ArrowLeft, Check, TriangleAlert } from "lucide-react"
import { useCallback, useEffect, useId, useRef, useState, type FormEvent, type ReactNode } from "react"
import { ApiError } from "@/api/client"
import { refusalText } from "@/api/refusals"
import { isHeld, job, setup, setupTiming, type Job, type SecretName, type Started } from "@/api/setup"
import type { ConfirmationItem, Confirmations } from "@/api/types"
import { useResource } from "@/api/useResource"
import { ConfirmationCard } from "@/components/ConfirmationCard"
import { PageTitle } from "@/components/ui"
import { useI18n, type T } from "@/i18n"
import { hrefFor } from "@/lib/route"
import { useLayout } from "@/lib/layout"
import * as kit from "@/phone/ui"
import { muted, Note, Panel as KitPanel } from "@/phone/ui"

export const setupHref = (part?: string): string => (part ? `${hrefFor("more", "setup")}/${part}` : hrefFor("more", "setup"))

export const asError = (error: unknown): ApiError =>
  error instanceof ApiError ? error : new ApiError(0, "source_unavailable", "")

/** The line for a refused setup call. A failed setup step says what went wrong in the server's own
 * words (it names the file or the account); everything else uses the app's fixed lines. */
export function problemText(t: T, error: ApiError): string {
  if (error.category === "desktop_only") return t("setupDesktopOnly")
  if (error.category === "job_not_found") return t("setupJobLost")
  if (error.category === "setup_failed" && error.message) return error.message
  return refusalText(t, error)
}

export function Problem({ error, text }: { error?: ApiError | null; text?: string | null }) {
  const { t } = useI18n()
  const line = text ?? (error ? problemText(t, error) : null)
  const phone = useLayout() === "phone"
  if (!line) return null
  if (phone)
    return (
      <Note icon={TriangleAlert} tone="warning" role="alert">
        {line}
      </Note>
    )
  return (
    <p className="hy-banner hy-banner--warning" role="alert">
      <TriangleAlert aria-hidden="true" />
      <span className="hy-banner__body">{line}</span>
    </p>
  )
}

export function Done({ children }: { children: ReactNode }) {
  const phone = useLayout() === "phone"
  return (
    <p className={phone ? "flex items-center gap-2 text-[14px] font-medium text-kit-fg" : "hy-secondary flex items-center gap-2 text-ink"} role="status">
      <Check aria-hidden="true" className="size-4 shrink-0 text-positive" />
      {children}
    </p>
  )
}

/** The page frame every setup screen shares: back to the Setup hub, the title, one hint line. */
export function SetupPage(props: { title: string; hint?: string; children: ReactNode }) {
  const { t } = useI18n()
  const back = (
    <a href={setupHref()} className="hy-btn hy-btn--ghost jc-back -ml-2 min-h-12 w-fit px-2 md:min-h-10">
      <ArrowLeft aria-hidden="true" />
      {t("setupTitle")}
    </a>
  )
  // A phone: the kit's pushed page, its groups 24px apart.
  if (useLayout() === "phone")
    return (
      <div className="flex flex-col gap-6">
        <div className="flex flex-col gap-1">
          {back}
          <PageTitle>{props.title}</PageTitle>
          {props.hint ? <p className={`text-[14px] ${muted}`}>{props.hint}</p> : null}
        </div>
        {props.children}
      </div>
    )
  return (
    <>
      {back}
      <PageTitle>{props.title}</PageTitle>
      {props.hint ? <p className="hy-secondary -mt-2 max-w-[60ch]">{props.hint}</p> : null}
      {props.children}
    </>
  )
}

export function Panel(props: { label: string; children: ReactNode; testId?: string }) {
  if (useLayout() === "phone") return <KitPanel label={props.label} testId={props.testId}>{props.children}</KitPanel>
  return (
    <section className="hy-glass hy-glass--card hy-stack max-w-3xl gap-4 p-4 md:p-5" aria-label={props.label} data-testid={props.testId}>
      {props.children}
    </section>
  )
}

function pause(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    const timer = window.setTimeout(resolve, ms)
    signal.addEventListener("abort", () => {
      window.clearTimeout(timer)
      resolve()
    }, { once: true })
  })
}

/** One write at a time: a second click or Enter while the first request is out does nothing. The
 * ref, not the state, is the guard, so two events before the next render still send one request. */
export function useOnce() {
  const [busy, setBusy] = useState(false)
  const running = useRef(false)
  const run = useCallback(async (work: () => Promise<void>) => {
    if (running.current) return
    running.current = true
    setBusy(true)
    try {
      await work()
    } finally {
      running.current = false
      setBusy(false)
    }
  }, [])
  return { busy, run }
}

/** Poll failures in a row before the screen gives up on a job that is still running in John. */
export const POLL_TRIES = 3

/** A refused poll that will not get better by asking again: the job is gone, or the request is. */
const terminal = (error: ApiError): boolean =>
  error.category === "job_not_found" || (error.status >= 400 && error.status < 500 && error.status !== 429)

/**
 * Starts a job route and polls `GET /setup/jobs/{id}` until it is done or failed, one request at
 * a time. A dropped poll (John busy, the network blinking) is asked again at the same pace; only
 * `POLL_TRIES` failures in a row, or a refusal that says the job is gone, end it. Leaving the
 * screen stops the polling (the job itself runs on in John).
 */
export function useJob<R>() {
  const [current, setCurrent] = useState<Job<R> | null>(null)
  const [error, setError] = useState<ApiError | null>(null)
  const [busy, setBusy] = useState(false)
  const abort = useRef<AbortController | null>(null)
  useEffect(() => () => abort.current?.abort(), [])

  const start = useCallback(async (begin: () => Promise<Started>) => {
    abort.current?.abort()
    const mine = new AbortController()
    abort.current = mine
    setBusy(true)
    setError(null)
    setCurrent(null)
    try {
      const { job_id: id } = await begin()
      let misses = 0
      while (!mine.signal.aborted) {
        await pause(setupTiming.pollMs, mine.signal)
        if (mine.signal.aborted) return
        let now: Job<R>
        try {
          now = await job<R>(id)
        } catch (caught) {
          const failed = asError(caught)
          misses += 1
          if (terminal(failed) || misses >= POLL_TRIES) throw failed
          continue
        }
        misses = 0
        if (mine.signal.aborted) return
        setCurrent(now)
        if (now.state !== "running") break
      }
    } catch (caught) {
      if (!mine.signal.aborted) setError(asError(caught))
    } finally {
      if (!mine.signal.aborted) setBusy(false)
    }
  }, [])

  return { job: current, error, busy, start }
}

/** A job's failure line: its own detail when it has one. */
export function JobFailed({ job: failed }: { job: Job<unknown> | null }) {
  const { t } = useI18n()
  if (failed?.state !== "failed") return null
  return <Problem text={failed.detail ?? t("setupJobFailed")} />
}

/**
 * The confirmation a setup route asked for, on the same card as every held change (code step,
 * Yes, No). The card stays on screen after it is answered, when the list no longer has it.
 */
export function HeldCard({ id, what }: { id: string; what: string }) {
  const { t } = useI18n()
  const list = useResource<Confirmations>("/confirmations")
  const seen = useRef<ConfirmationItem | null>(null)
  const item = list.data?.items.find((i) => i.id === id) ?? (seen.current?.id === id ? seen.current : null)
  if (item) seen.current = item
  // AD-40 rule 0: one plain sentence of what happens on Yes, above the card's exact detail.
  return (
    <div className="hy-stack max-w-3xl gap-2" data-testid="held-card">
      <p className="hy-secondary text-ink" data-testid="held-what">
        {what}
      </p>
      {item ? (
        <ConfirmationCard key={item.id} item={item} />
      ) : (
        <p className="hy-meta" role="status">
          {list.status === "error" ? t("setupHeldMissing") : t("loading")}
        </p>
      )}
    </div>
  )
}

/**
 * A write-only secret field (AD-40 rule 3). The input is uncontrolled, so the value is never in
 * React state: it is read once on submit, the field is cleared at once, and the value lives only in
 * that one request's body. Afterwards the screen says "Stored" and nothing else.
 */
export function SecretField(props: { name: SecretName; label: string; hint?: string; onStored?: () => void }) {
  const { t } = useI18n()
  const id = useId()
  const hintId = useId()
  const field = useRef<HTMLInputElement>(null)
  const [stored, setStored] = useState(false)
  const [held, setHeld] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<ApiError | null>(null)
  const phone = useLayout() === "phone"

  const submit = async (event: FormEvent) => {
    event.preventDefault()
    const input = field.current
    if (busy || !input || input.value === "") return
    const value = input.value
    input.value = ""
    setBusy(true)
    setError(null)
    try {
      const answer = await setup.storeSecret(props.name, value)
      if (isHeld(answer)) setHeld(answer.confirmation_id)
      else {
        setStored(true)
        props.onStored?.()
      }
    } catch (caught) {
      setError(asError(caught))
    } finally {
      setBusy(false)
    }
  }

  return (
    <form className={phone ? "flex flex-col gap-1.5" : "hy-field"} onSubmit={(event) => void submit(event)} data-testid={`secret-${props.name}`}>
      <label className={phone ? kit.label : "hy-field__label"} htmlFor={id}>
        {props.label}
      </label>
      {props.hint ? (
        <p className={phone ? `text-[14px] ${muted}` : "hy-field__help"} id={hintId}>
          {props.hint}
        </p>
      ) : null}
      <div className="flex flex-wrap items-center gap-2">
        <input
          ref={field}
          id={id}
          type="password"
          className={phone ? `${kit.input} flex-1 basis-48` : "hy-input min-w-0 flex-1 basis-56"}
          autoComplete="off"
          spellCheck={false}
          aria-describedby={props.hint ? hintId : undefined}
          onChange={() => setStored(false)}
        />
        <button type="submit" className={phone ? kit.btn.primary : "hy-btn hy-btn--primary min-h-12 md:min-h-10"} disabled={busy}>
          {t("setupStore")}
        </button>
      </div>
      {stored ? <Done>{t("setupStored")}</Done> : null}
      <Problem error={error} />
      {held !== null ? <HeldCard id={held} what={t("setupKeyReplaceWhat")} /> : null}
    </form>
  )
}
