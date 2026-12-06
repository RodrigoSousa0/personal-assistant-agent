import { Check, ShieldCheck, X } from "lucide-react"
import { useId, useState, type CSSProperties } from "react"
import { ApiError } from "@/api/client"
import { readDevice } from "@/api/device"
import { approve, approvalCode, deny } from "@/api/harness"
import { refusalText } from "@/api/refusals"
import type { ApprovalCardData, CodeAnswer } from "@/api/types"
import { refreshAll, useResource } from "@/api/useResource"
import { useI18n } from "@/i18n"
import { useApp } from "@/lib/app-context"
import { fingerprint } from "@/lib/proof"
import { formatLeft, useCountdown } from "@/lib/useNow"
import { CodeStep } from "./CodeStep"
import { HoldButton } from "./HoldButton"
import { PreviewParts } from "./PreviewParts"
import { Waiting } from "./Waiting"

interface Issued {
  answer: CodeAnswer
  /** The payload hash the code was asked for: it is sent back with the code, as the contract says. */
  hash: string
}

interface Decision {
  tone: "positive" | "neutral"
  text: string
}

// A refusal that means the card no longer stands: the decision exists, or the window ended.
const ENDED = new Set(["already_decided", "superseded_or_decided"])

function Expiry({ at }: { at: string }) {
  const { t } = useI18n()
  const left = useCountdown(at)
  const style = { "--hy-p": left.fraction } as CSSProperties
  return (
    <span
      className={`hy-expiry shrink-0${left.remainingMs < 120_000 ? " is-low" : ""}`}
      role="timer"
      aria-label={t("timeLeftToApprove")}
      style={style}
    >
      {left.expired ? t("expired") : formatLeft(left.remainingMs, t)}
    </span>
  )
}

/**
 * The exact approval of a background proposal (Hyaline ExactApproval): what will change, until
 * when, and the typed app code. The owner asks for a code, reads it on the card and types it back;
 * the approval is that one change, once. A tap never approves, the nonce never reaches the app,
 * and a `lan` session can read the card but not act on it. "Approve this change" is the card's one
 * accent-filled button, and it waits for all six characters with the reason written under it.
 */
export function ApprovalCard({ actionId }: { actionId: string }) {
  const { t } = useI18n()
  const { lan } = useApp()
  const [decision, setDecision] = useState<Decision | null>(null)
  const card = useResource<ApprovalCardData>(
    decision === null ? `/approvals/${encodeURIComponent(actionId)}` : null,
  )
  const [issued, setIssued] = useState<Issued | null>(null)
  const [typed, setTyped] = useState("")
  const [problem, setProblem] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const hintId = useId()
  const data = card.data
  const left = useCountdown(data?.expires_at ?? "")

  if (decision !== null) {
    return (
      <p className="hy-cell hy-secondary text-ink" role="status" data-testid="approval-decided">
        {decision.tone === "positive" ? <Check aria-hidden="true" className="size-4 text-positive" /> : <X aria-hidden="true" className="size-4" />}
        {decision.text}
      </p>
    )
  }
  if (data === null) {
    return card.status === "error" ? (
      <p className="hy-meta" role="status">
        {card.error?.status === 404 ? t("approvalGone") : t("errorBody")}
      </p>
    ) : (
      <div className="hy-skel h-24 w-full" aria-label={t("loading")} role="status" />
    )
  }

  // A code is bound to the hash it was asked for. If the card changed, the code is void.
  const live = issued !== null && issued.hash === data.payload_hash ? issued : null
  const finish = (text: string, tone: Decision["tone"]) => {
    setDecision({ tone, text })
    refreshAll()
  }
  const fail = (error: unknown, context: "approval" | "code") => {
    const api = error instanceof ApiError ? error : new ApiError(0, "source_unavailable", "")
    const line = refusalText(t, api, context)
    if (api.category === "approval_expired" || (api.reason !== null && ENDED.has(api.reason))) {
      finish(line, "neutral")
      return
    }
    if (api.reason === "hash_mismatch") {
      // The card changed under the code: open it again and ask for a new one.
      setIssued(null)
      setTyped("")
      card.retry()
    }
    setProblem(line)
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
        const answer = await approvalCode(actionId, data.payload_hash)
        setIssued({ answer, hash: data.payload_hash })
        setTyped("")
      } catch (error) {
        fail(error, "approval")
      }
    })
  const approveIt = () =>
    run(async () => {
      if (live === null) return
      try {
        const answer = await approve(actionId, live.hash, typed)
        finish(answer.reply ?? t("approvedLine"), "positive")
      } catch (error) {
        fail(error, "code")
      }
    })
  const denyIt = () =>
    run(async () => {
      try {
        const answer = await deny(actionId, data.payload_hash)
        finish(answer.reply ?? t("deniedLine"), "neutral")
      } catch (error) {
        fail(error, "approval")
      }
    })

  // AD-41: a paired phone approves with a deliberate hold (or a second press). The code is still
  // asked from the server for this change and sent back with it: two signed requests in a row.
  const holdIt = () =>
    run(async () => {
      const hash = data.payload_hash
      let code: CodeAnswer
      try {
        code = await approvalCode(actionId, hash)
      } catch (error) {
        return fail(error, "approval")
      }
      try {
        const answer = await approve(actionId, hash, code.code)
        finish(answer.reply ?? t("approvedLine"), "positive")
      } catch (error) {
        fail(error, "code")
      }
    })
  const phone = readDevice() !== null
  const short = live !== null && typed.length < 6
  return (
    <article className="jc-decision" data-kind="approval" aria-label={t("approvalFor", { label: data.label })} data-testid="approval-card">
      <div className="jc-decision__head">
        <span className="hy-list__icon hy-list__icon--warning" aria-hidden="true">
          <ShieldCheck />
        </span>
        <div className="hy-stack min-w-0 flex-1 gap-1">
          <p className="jc-decision__kicker">{t("decisionApproval")}</p>
          <p className="hy-title">{data.label}</p>
          <p className="hy-meta">{t("approvalOnce")}</p>
          {/* The payload hash's first six: what is approved here is the change that runs. */}
          <p className="hy-meta jc-mono" data-testid="fingerprint">
            {t("fingerprint", { code: fingerprint(data.payload_hash) })}
          </p>
        </div>
        <Expiry at={data.expires_at} />
      </div>
      <PreviewParts parts={data.preview} />
      {problem ? (
        <p className="hy-banner hy-banner--warning" role="alert">
          <span className="hy-banner__body">{problem}</span>
        </p>
      ) : null}
      {lan ? (
        <Waiting feature="lanApproval" />
      ) : left.expired ? (
        <p className="hy-secondary text-ink" role="status">
          {t("approvalExpired")}
        </p>
      ) : (
        <div className="jc-decision__actions flex-col items-stretch">
          {phone ? (
            <HoldButton
              key={data.payload_hash}
              label={t("holdToApprove", { code: fingerprint(data.payload_hash) })}
              again={t("pressAgainToApprove", { code: fingerprint(data.payload_hash) })}
              hint={t("holdHint")}
              hintId={hintId}
              disabled={busy}
              onConfirm={() => void holdIt()}
            />
          ) : (
            <CodeStep
              issued={live?.answer ?? null}
              typed={typed}
              onTyped={setTyped}
              onGet={() => void getCode()}
              disabled={false}
              busy={busy}
            />
          )}
          <div className="hy-row gap-2">
            {live && !phone ? (
              <button
                type="button"
                className="hy-btn hy-btn--primary min-h-12 md:min-h-9"
                disabled={busy || typed.length < 6}
                aria-describedby={short ? hintId : undefined}
                onClick={() => void approveIt()}
              >
                {t("approveThis")}
              </button>
            ) : null}
            <button type="button" className="hy-btn min-h-12 md:min-h-9" disabled={busy} onClick={() => void denyIt()}>
              {t("deny")}
            </button>
          </div>
          {short && !phone ? (
            <p className="hy-meta" id={hintId}>
              {t("codeNeedAll")}
            </p>
          ) : null}
        </div>
      )}
    </article>
  )
}
