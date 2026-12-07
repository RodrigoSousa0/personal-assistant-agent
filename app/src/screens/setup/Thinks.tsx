import { Cloud, Laptop, RotateCw, type LucideIcon } from "lucide-react"
import { useId, useState } from "react"
import { ApiError } from "@/api/client"
import { isHeld, setup, type SetupSettings } from "@/api/setup"
import { refreshAll, useResource } from "@/api/useResource"
import { DataView, Text } from "@/components/ui"
import { useI18n, type Key } from "@/i18n"
import { asError, HeldCard, Panel, Problem, SecretField, SetupPage, useOnce } from "./common"

type Provider = SetupSettings["provider"]

const options: { value: Provider; title: Key; body: Key; icon: LucideIcon }[] = [
  { value: "local", title: "setupThinksLocal", body: "setupThinksLocalBody", icon: Laptop },
  { value: "anthropic", title: "setupThinksHosted", body: "setupThinksHostedBody", icon: Cloud },
]

function ThinksForm({ data, reload }: { data: SetupSettings; reload: () => void }) {
  const { t } = useI18n()
  const name = useId()
  const [choice, setChoice] = useState<Provider>(data.provider)
  const [held, setHeld] = useState<string | null>(null)
  const [restartAsked, setRestartAsked] = useState(false)
  const [restartHeld, setRestartHeld] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<ApiError | null>(null)
  const changed = choice !== data.provider
  const toHosted = changed && choice === "anthropic"
  // An older server does not say whether a key is stored; then the server's own check decides.
  const needsKey = toHosted && data.claude_key_stored === false
  const needsRestart = data.restart_needed ?? restartAsked
  const current = options.find((o) => o.value === data.provider) ?? options[0]

  const save = async () => {
    setBusy(true)
    setError(null)
    try {
      const answer = await setup.saveSettings({ provider: choice })
      if (isHeld(answer)) setHeld(answer.confirmation_id)
      else {
        if (answer.restart_needed) setRestartAsked(true)
        refreshAll()
      }
    } catch (caught) {
      setError(asError(caught))
    } finally {
      setBusy(false)
    }
  }

  const restarting = useOnce()
  const restart = () =>
    restarting.run(async () => {
      setError(null)
      try {
        setRestartHeld((await setup.restart()).confirmation_id)
      } catch (caught) {
        setError(asError(caught))
      }
    })

  return (
    <>
      <Panel label={t("setupThinks")} testId="thinks">
        <p className="hy-secondary text-ink" data-testid="thinks-current">
          {t("setupThinksNow", { choice: t(current?.title ?? "setupThinksLocal") })}
          {data.model ? (
            <>
              {" · "}
              <span className="hy-meta" translate="no">
                {data.model}
              </span>
            </>
          ) : null}
        </p>
        <fieldset className="hy-stack gap-3">
          <legend className="hy-field__label mb-2">{t("setupThinksChoose")}</legend>
          {options.map(({ value, title, body, icon: Icon }) => (
            <label
              key={value}
              className={`hy-glass hy-glass--card flex min-h-16 cursor-pointer items-start gap-3 border p-4 ${choice === value ? "border-accent" : "border-line"}`}
            >
              <input type="radio" name={name} value={value} className="mt-1" checked={choice === value} onChange={() => setChoice(value)} />
              <Icon aria-hidden="true" className="mt-0.5 size-5 shrink-0 text-ink-muted" />
              <span className="hy-stack gap-1">
                <span className="font-medium">{t(title)}</span>
                <span className="hy-meta">{t(body)}</span>
              </span>
            </label>
          ))}
        </fieldset>
        {toHosted ? (
          <div className="hy-banner hy-banner--warning" role="note" data-testid="hosted-disclosure">
            <span className="hy-banner__body">
              <Text value={data.hosted_disclosure} />
            </span>
          </div>
        ) : null}
        {needsKey ? (
          <SecretField name="claude_key" label={t("setupThinksKey")} hint={t("setupThinksKeyHint")} onStored={reload} />
        ) : null}
        {changed ? (
          <div className="hy-stack gap-3">
            <p className="hy-secondary text-ink" data-testid="thinks-what">
              {t(toHosted ? "setupWhatHosted" : "setupWhatLocal")}
            </p>
            <button type="button" className="hy-btn hy-btn--primary min-h-12 w-fit md:min-h-10" disabled={busy || needsKey} onClick={() => void save()}>
              {t(toHosted ? "setupThinksUseHosted" : "setupThinksUseLocal")}
            </button>
            {needsKey ? <p className="hy-meta">{t("setupThinksKeyFirst")}</p> : null}
          </div>
        ) : null}
        <Problem error={error} />
      </Panel>
      {held ? <HeldCard id={held} what={t("setupWhatHosted")} /> : null}
      {needsRestart && !restartHeld ? (
        <Panel label={t("setupRestart")} testId="restart">
          <p className="hy-secondary text-ink">{t("setupRestartHint")}</p>
          <button type="button" className="hy-btn hy-btn--primary min-h-12 w-fit md:min-h-10" disabled={restarting.busy} onClick={() => void restart()}>
            <RotateCw aria-hidden="true" />
            {t("setupRestart")}
          </button>
        </Panel>
      ) : null}
      {restartHeld ? <HeldCard id={restartHeld} what={t("setupWhatRestart")} /> : null}
    </>
  )
}

/** Where John thinks: on this computer, or Claude by Anthropic after the disclosure and the card. */
export function ThinksSetup() {
  const { t } = useI18n()
  const resource = useResource<SetupSettings>("/setup/settings")
  return (
    <SetupPage title={t("setupThinks")} hint={t("setupThinksHint")}>
      <DataView resource={resource}>{(data) => <ThinksForm data={data} reload={resource.retry} />}</DataView>
    </SetupPage>
  )
}
