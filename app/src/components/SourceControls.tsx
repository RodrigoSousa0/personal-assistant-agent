import { useState } from "react"
import { ApiError } from "@/api/client"
import { sendLine } from "@/api/harness"
import { refusalText } from "@/api/refusals"
import type { Source } from "@/api/types"
import { connectionChoices, toolLine, tryLine } from "@/api/toolLines"
import { useI18n } from "@/i18n"
import { useToasts } from "@/state/toasts"
import { useLayout } from "@/lib/layout"
import * as kit from "@/phone/ui"
import { HeldCard, ReplyText, ToolForm, ToolSection, Unavailable, useToolBtn, useToolLine } from "./tools/parts"

type Verb = "pause" | "resume"

/**
 * More → Sources controls (AD-40 rule 1): test, pause, resume, and the Gmail sender list. Pause and
 * resume name a connection by its ID, which `/sources` does not carry, so the app first sends the
 * bare `/pause` or `/resume` (the router answers with one `/pause <id> · <name>` line per
 * connection it could act on), shows those names as choices and sends the chosen one's own line.
 */
export function SourceControls({ sources }: { sources: Source[] }) {
  const btn = useToolBtn()
  const chip = useLayout() === "phone" ? kit.btn.chip : "hy-chip min-h-12 md:min-h-8"
  const { t, language } = useI18n()
  const toasts = useToasts()
  const line = useToolLine()
  const [choices, setChoices] = useState<{ verb: Verb; list: { id: string; label: string }[] } | null>(null)
  if (line.lan || line.waiting) {
    return (
      <ToolSection id="source-controls" title={t("srcControls")}>
        <Unavailable lan={line.lan} waiting={line.waiting} />
      </ToolSection>
    )
  }

  const ask = async (verb: Verb) => {
    try {
      const answer = await sendLine(verb === "pause" ? toolLine.pauseChoices() : toolLine.resumeChoices(), language)
      const list = answer.kind === "command" ? connectionChoices(answer.reply, verb) : []
      setChoices({ verb, list })
    } catch (error) {
      toasts.push({ text: refusalText(t, error instanceof ApiError ? error : new ApiError(0, "source_unavailable", "")), tone: "danger" })
    }
  }
  const choose = (verb: Verb, id: string) => {
    setChoices(null)
    void line.send(verb === "pause" ? toolLine.pause(id) : toolLine.resume(id))
  }

  return (
    <ToolSection id="source-controls" title={t("srcControls")} hint={t("srcControlsHint")}>
      <div className="hy-row gap-2">
        <button type="button" className={btn} disabled={line.off} onClick={() => void ask("pause")}>
          {t("srcPause")}
        </button>
        <button type="button" className={btn} disabled={line.off} onClick={() => void ask("resume")}>
          {t("srcResume")}
        </button>
      </div>
      {choices ? (
        <div className="hy-stack gap-2" role="group" aria-label={t(choices.verb === "pause" ? "srcPause" : "srcResume")}>
          {choices.list.length === 0 ? (
            <p className="hy-secondary">{t(choices.verb === "pause" ? "srcNonePause" : "srcNoneResume")}</p>
          ) : (
            <>
              <p className="hy-meta">{t("srcWhich")}</p>
              <div className="hy-row gap-2">
                {choices.list.map((c) => (
                  <button key={c.id} type="button" className={chip} disabled={line.off} onClick={() => choose(choices.verb, c.id)}>
                    {c.label}
                  </button>
                ))}
              </div>
            </>
          )}
        </div>
      ) : null}
      <div className="hy-row gap-2" role="group" aria-label={t("srcTestGroup")}>
        {sources.map((s) => {
          const test = tryLine(() => toolLine.sourceTest(s.name))
          return test === null ? null : (
            <button key={s.name} type="button" className={btn} disabled={line.off} onClick={() => void line.send(test)}>
              {t("srcTest", { name: s.name })}
            </button>
          )
        })}
      </div>
      <hr className="hy-divider" />
      <h3 className="john-subhead">{t("srcSenders")}</h3>
      <p className="hy-meta">{t("srcSendersHint")}</p>
      <button type="button" className={`${btn} w-fit`} disabled={line.off} onClick={() => void line.send(toolLine.senders())}>
        {t("srcShowSenders")}
      </button>
      <ToolForm
        legend={t("srcSenders")}
        fields={[{ label: t("srcAddress"), hint: t("srcAddressHint") }]}
        disabled={line.off}
        send={(l) => void line.send(l)}
        buttons={[
          { label: t("srcExclude"), build: ([a = ""]) => toolLine.senderExclude(a), confirm: t("srcExcludeAsk"), confirmLabel: t("srcExcludeYes") },
          { label: t("srcInclude"), build: ([a = ""]) => toolLine.senderInclude(a) },
        ]}
      />
      <ReplyText text={line.reply} />
      <HeldCard id={line.heldId} />
    </ToolSection>
  )
}
