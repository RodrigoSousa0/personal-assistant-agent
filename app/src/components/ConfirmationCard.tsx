import { Check, ShieldQuestion, X } from "lucide-react"
import { useId, useState, type CSSProperties } from "react"
import { ApiError } from "@/api/client"
import { answer, confirmationCode } from "@/api/harness"
import { refusalText } from "@/api/refusals"
import type { CodeAnswer, ConfirmationItem } from "@/api/types"
import { refreshAll } from "@/api/useResource"
import { useI18n } from "@/i18n"
import { useApp } from "@/lib/app-context"
import { fingerprint } from "@/lib/proof"
import { formatLeft, useCountdown } from "@/lib/useNow"
import { useToasts } from "@/state/toasts"
import { InterfaceBadge } from "./ui"
import { CodeStep } from "./CodeStep"
import { PreviewParts } from "./PreviewParts"
import { Waiting } from "./Waiting"

const asked = { telegram: "askedTelegram", terminal: "askedTerminal", app: "askedApp" } as const

/**
 * A change John is holding for the owner's Yes or No (`GET /confirmations`). The card asks the
 * question in words, then shows the change itself at reading size, because that is what the owner
 * decides on. The server says how it is confirmed: a tap for a small change, the typed app code for
 * anything that widens what John reaches or keeps, or erases. The app follows `confirm_with` and
 * sends back the digest it was shown, so what runs is what the owner saw. The list is read again
 * after every answer.
 */
export function ConfirmationCard({ item }: { item: ConfirmationItem }) {
  const { t } = useI18n()
  const { lan } = useApp()
  const toasts = useToasts()
  const left = useCountdown(item.expires_at)
  const [issued, setIssued] = useState<{ answer: CodeAnswer; digest: string } | null>(null)
  const [typed, setTyped] = useState("")
  const [problem, setProblem] = useState<string | null>(null)
  const [done, setDone] = useState<{ text: string; yes: boolean } | null>(null)
  const [busy, setBusy] = useState(false)
  const hintId = useId()
  const previewId = useId()
  const byCode = item.confirm_with === "code"
  // A code is bound to the digest it was asked for. If the held change was replaced, it is void.
  const live = issued !== null && issued.digest === item.digest ? issued.answer : null

  if (done !== null) {
    return (
      <p className="hy-cell hy-secondary text-ink" role="status" data-testid="confirmation-decided">
        {done.yes ? <Check aria-hidden="true" className="size-4 text-positive" /> : <X aria-hidden="true" className="size-4" />}
        {done.text}
      </p>
    )
  }

  const end = (text: string, yes: boolean) => {
    setDone({ text, yes })
    toasts.push({ text })
    refreshAll()
  }
  const fail = (error: unknown) => {
    const api = error instanceof ApiError ? error : new ApiError(0, "source_unavailable", "")
    const line = refusalText(t, api, "code")
    if (api.category === "approval_expired" || api.reason === "already_decided") end(line, false)
    else setProblem(line)
  }
  const run = async (work: () => Promise<void>) => {
    if (busy) return
    setBusy(true)
    setProblem(null)
    try {
      await work()
    } finally {
      setBusy(false)
    }
  }
  const getCode = () =>
    run(async () => {
      try {
        setIssued({ answer: await confirmationCode(item.id, item.digest), digest: item.digest })
        setTyped("")
      } catch (error) {
        fail(error)
      }
    })
  const reply = (choice: "yes" | "no") =>
    run(async () => {
      try {
        const result = await answer(item.id, choice, item.digest, choice === "yes" && byCode ? typed : undefined)
        end(result.reply ?? (choice === "yes" ? t("doneLine") : t("declinedLine")), choice === "yes")
      } catch (error) {
        fail(error)
      }
    })

  // Yes waits for the whole code: the reason is written under the buttons, never a silent grey.
  const needsCode = byCode && (live === null || typed.length < 6)
  const style = { "--hy-p": left.fraction } as CSSProperties
  return (
    <article className="jc-decision" data-kind="held" data-testid="confirmation-card" aria-labelledby={previewId}>
      <div className="jc-decision__head">
        <span className="hy-list__icon text-[var(--accent-text)]" aria-hidden="true">
          <ShieldQuestion />
        </span>
        {/* The change itself is the card's headline: it is what the owner says yes or no to. The
            kicker asks the question; the fingerprint and where it was asked are the small print. */}
        <div className="hy-stack min-w-0 flex-1 gap-1.5">
          <p className="jc-decision__kicker">{t("decisionHeld")}</p>
          <PreviewParts parts={item.preview} id={previewId} />
          <p className="hy-meta flex flex-wrap items-center gap-x-3 gap-y-1">
            <span className="jc-mono" data-testid="fingerprint">
              {t("fingerprint", { code: fingerprint(item.digest) })}
            </span>
            <span className="inline-flex items-center gap-1.5">
              <span className="sr-only">{t(asked[item.asked_in])}</span>
              <span aria-hidden="true">{t("askedIn")}</span>
              <span aria-hidden="true">
                <InterfaceBadge iface={item.asked_in} />
              </span>
            </span>
          </p>
        </div>
        <span className={`hy-expiry shrink-0${left.remainingMs < 120_000 ? " is-low" : ""}`} role="timer" aria-label={t("timeLeftToApprove")} style={style}>
          {left.expired ? t("expired") : formatLeft(left.remainingMs, t)}
        </span>
      </div>
      {problem ? (
        <p className="hy-banner hy-banner--warning" role="alert">
          <span className="hy-banner__body">{problem}</span>
        </p>
      ) : null}
      {lan ? (
        <Waiting feature="lan" />
      ) : left.expired ? (
        <p className="hy-secondary text-ink" role="status">
          {t("approvalExpired")}
        </p>
      ) : (
        <div className="jc-decision__actions flex-col items-stretch">
          {byCode ? (
            <CodeStep issued={live} typed={typed} onTyped={setTyped} onGet={() => void getCode()} disabled={false} busy={busy} />
          ) : null}
          <div className="hy-row gap-2">
            <button
              type="button"
              className="hy-btn hy-btn--sm min-h-12 min-w-16 md:min-h-8"
              disabled={busy || needsCode}
              aria-describedby={byCode && live !== null && needsCode ? `${previewId} ${hintId}` : previewId}
              onClick={() => void reply("yes")}
            >
              <Check aria-hidden="true" />
              {t("yes")}
            </button>
            <button type="button" className="hy-btn hy-btn--sm min-h-12 min-w-16 md:min-h-8" disabled={busy} aria-describedby={previewId} onClick={() => void reply("no")}>
              {t("no")}
            </button>
          </div>
          {byCode && live !== null && needsCode ? (
            <p className="hy-meta" id={hintId}>
              {t("codeNeedAll")}
            </p>
          ) : null}
        </div>
      )}
    </article>
  )
}
