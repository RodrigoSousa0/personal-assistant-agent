import { Link2, MessageCircle, Users, User } from "lucide-react"
import { useId, useState, type FormEvent } from "react"
import { ApiError } from "@/api/client"
import { isHeld, setup, type TelegramPairing, type WhatsAppChat } from "@/api/setup"
import { useResource } from "@/api/useResource"
import { DataView, EmptyState, Text } from "@/components/ui"
import { useI18n } from "@/i18n"
import { useApp } from "@/lib/app-context"
import { formatInstant } from "@/lib/format"
import { Qr } from "../Devices"
import { asError, Done, HeldCard, JobFailed, Panel, Problem, SetupPage, setupHref, useJob, useOnce } from "./common"

/** The keys the server's disconnect accepts (setup.py DISCONNECTABLE); the /sources list names more. */
const DISCONNECT_KEYS: Record<string, string> = { gmail: "gmail", calendar: "calendar", "google calendar": "calendar", whatsapp: "whatsapp" }

/** Display name for the owner, key for the request. */
function disconnectChoices(names: string[]): { key: string; label: string }[] {
  const seen = new Set<string>()
  const out: { key: string; label: string }[] = []
  for (const label of names) {
    const key = DISCONNECT_KEYS[label.trim().toLowerCase()]
    if (key === undefined || seen.has(key)) continue
    seen.add(key)
    out.push({ key, label })
  }
  return out
}

/** Connect Gmail and Calendar: the client file, the consent in this computer's browser, recheck
 * and disconnect. */
export function GoogleSetup() {
  const { t } = useI18n()
  const { sources } = useApp()
  const pathId = useId()
  const [path, setPath] = useState("")
  const [stored, setStored] = useState(false)
  const [pathError, setPathError] = useState<ApiError | null>(null)
  const [replace, setReplace] = useState(false)
  const consent = useJob<{ account: string }>()
  const recheck = useJob<{ removed: number }>()
  const [target, setTarget] = useState("")
  const [removeSignin, setRemoveSignin] = useState(false)
  // The sentence above the card says what was asked for, not what the controls show now.
  const [held, setHeld] = useState<{ id: string; name: string; signin: boolean } | null>(null)
  const [heldError, setHeldError] = useState<ApiError | null>(null)
  const importing = useOnce()
  const disconnecting = useOnce()
  const choices = disconnectChoices(sources.data?.sources.map((s) => s.name) ?? [])
  const chosen = target || choices[0]?.key || ""

  const importClient = (event: FormEvent) => {
    event.preventDefault()
    void importing.run(async () => {
      setPathError(null)
      try {
        await setup.googleClient(path.trim())
        setStored(true)
      } catch (error) {
        setPathError(asError(error))
      }
    })
  }
  const disconnect = () =>
    disconnecting.run(async () => {
      setHeldError(null)
      const signin = removeSignin
      const name = choices.find((c) => c.key === chosen)?.label ?? chosen
      try {
        setHeld({ id: (await setup.disconnect(chosen, signin)).confirmation_id, name, signin })
      } catch (error) {
        setHeldError(asError(error))
      }
    })

  return (
    <SetupPage title={t("setupGoogle")} hint={t("setupGoogleHint")}>
      <Panel label={t("setupGoogleConsent")}>
        <p className="hy-title">{t("setupGoogleConsent")}</p>
        <p className="hy-secondary">{t("setupGoogleConsentHint")}</p>
        <label className="hy-check min-h-11 items-center">
          <input type="checkbox" checked={replace} onChange={(event) => setReplace(event.target.checked)} />
          <span>{t("setupReplaceAccount")}</span>
        </label>
        <button type="button" className="hy-btn hy-btn--primary min-h-12 w-fit lg:min-h-10" disabled={consent.busy} onClick={() => void consent.start(() => setup.googleConsent(replace))}>
          <Link2 aria-hidden="true" />
          {consent.busy ? t("setupConsentWaiting") : t("setupOpenConsent")}
        </button>
        {consent.job?.state === "done" && consent.job.result ? <Done>{t("setupConnectedAs", { account: consent.job.result.account })}</Done> : null}
        <JobFailed job={consent.job} />
        <Problem error={consent.error} />
      </Panel>
      <Panel label={t("setupGoogleClient")}>
        <form className="hy-field" onSubmit={importClient}>
          <label className="hy-field__label" htmlFor={pathId}>
            {t("setupGoogleClient")}
          </label>
          <p className="hy-field__help">{t("setupGoogleClientHint")}</p>
          <div className="flex flex-wrap items-center gap-2">
            <input
              id={pathId}
              className="hy-input min-w-0 flex-1 basis-64"
              autoComplete="off"
              spellCheck={false}
              value={path}
              onChange={(event) => {
                setPath(event.target.value)
                setStored(false)
              }}
            />
            <button type="submit" className="hy-btn hy-btn--primary min-h-12 lg:min-h-10" disabled={path.trim() === "" || importing.busy}>
              {t("setupImport")}
            </button>
          </div>
          {stored ? <Done>{t("setupClientStored")}</Done> : null}
          <Problem error={pathError} />
        </form>
      </Panel>
      <Panel label={t("setupRecheck")}>
        <p className="hy-title">{t("setupRecheck")}</p>
        <p className="hy-secondary">{t("setupRecheckHint")}</p>
        <button type="button" className="hy-btn min-h-12 w-fit lg:min-h-10" disabled={recheck.busy} onClick={() => void recheck.start(setup.recheckMail)}>
          {recheck.busy ? t("setupWorking") : t("setupRecheckRun")}
        </button>
        {recheck.job?.state === "done" && recheck.job.result ? <Done>{t("setupRemoved", { n: recheck.job.result.removed })}</Done> : null}
        <JobFailed job={recheck.job} />
        <Problem error={recheck.error} />
      </Panel>
      {choices.length > 0 ? (
        <Panel label={t("setupDisconnect")}>
          <p className="hy-title">{t("setupDisconnect")}</p>
          <div className="hy-field">
            <label className="hy-field__label" htmlFor={`${pathId}-src`}>
              {t("setupDisconnectWhich")}
            </label>
            <select id={`${pathId}-src`} className="hy-input w-full max-w-sm" value={chosen} onChange={(event) => setTarget(event.target.value)}>
              {choices.map((c) => (
                <option key={c.key} value={c.key}>
                  {c.label}
                </option>
              ))}
            </select>
          </div>
          <label className="hy-check min-h-11 items-center">
            <input type="checkbox" checked={removeSignin} onChange={(event) => setRemoveSignin(event.target.checked)} />
            <span>{t("setupRemoveSignin")}</span>
          </label>
          <button type="button" className="hy-btn hy-btn--danger min-h-12 w-fit lg:min-h-10" disabled={disconnecting.busy} onClick={() => void disconnect()}>
            {t("setupDisconnectRun")}
          </button>
          <Problem error={heldError} />
          {held ? <HeldCard id={held.id} what={t(held.signin ? "setupWhatDisconnectSignin" : "setupWhatDisconnect", { name: held.name })} /> : null}
        </Panel>
      ) : null}
    </SetupPage>
  )
}

/** Pair WhatsApp: the QR text from the job, drawn here, re-read until the phone has linked. */
export function WhatsAppPair() {
  const { t } = useI18n()
  const pair = useJob<{ qr?: string | null; linked?: boolean }>()
  const qr = pair.job?.state === "running" ? pair.job.result?.qr ?? null : null
  const linked = pair.job?.state === "done" && pair.job.result?.linked === true
  return (
    <SetupPage title={t("setupWhatsApp")} hint={t("setupWhatsAppHint")}>
      <Panel label={t("setupWhatsApp")} testId="whatsapp-pairing">
        {linked ? (
          <>
            <Done>{t("setupWhatsAppLinked")}</Done>
            <a href={setupHref("whatsapp-chats")} className="hy-btn hy-btn--primary min-h-12 w-fit lg:min-h-10">
              {t("setupChooseChats")}
            </a>
          </>
        ) : (
          <div className="flex flex-col items-center gap-4 md:flex-row md:items-start">
            {qr ? <Qr text={qr} label={t("setupWhatsAppQr")} /> : null}
            <div className="hy-stack gap-3">
              {qr ? (
                <ol className="hy-stack list-decimal gap-1 pl-5 text-ink">
                  <li className="hy-secondary text-ink">{t("setupWhatsAppStep1")}</li>
                  <li className="hy-secondary text-ink">{t("setupWhatsAppStep2")}</li>
                  <li className="hy-secondary text-ink">{t("setupWhatsAppStep3")}</li>
                </ol>
              ) : pair.busy ? (
                <p className="hy-meta" role="status">
                  {t("setupWhatsAppPreparing")}
                </p>
              ) : null}
              {pair.busy ? null : (
                <button type="button" className="hy-btn hy-btn--primary min-h-12 w-fit lg:min-h-10" onClick={() => void pair.start(setup.whatsappPair)}>
                  <MessageCircle aria-hidden="true" />
                  {pair.job || pair.error ? t("setupTryAgain") : t("setupWhatsAppStart")}
                </button>
              )}
            </div>
          </div>
        )}
        <JobFailed job={pair.job} />
        <Problem error={pair.error} />
      </Panel>
    </SetupPage>
  )
}

function ChatRow(props: { chat: WhatsAppChat; onHeld: (held: { id: string; name: string }) => void; onChanged: () => void }) {
  const { t } = useI18n()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<ApiError | null>(null)
  const { chat } = props
  const send = async (excluded: boolean, forget: boolean) => {
    setBusy(true)
    setError(null)
    try {
      const answer = await setup.whatsappChat(chat.id, excluded, forget)
      if (isHeld(answer)) props.onHeld({ id: answer.confirmation_id, name: chat.name })
      else props.onChanged()
    } catch (caught) {
      setError(asError(caught))
    } finally {
      setBusy(false)
    }
  }
  const Icon = chat.kind === "group" ? Users : User
  return (
    <li className="hy-list__row flex-wrap items-center gap-3">
      <label className="hy-check min-h-11 min-w-0 flex-1 items-center">
        <input type="checkbox" checked={!chat.excluded} disabled={busy} onChange={(event) => void send(!event.target.checked, false)} />
        <Icon aria-hidden="true" className="size-4 shrink-0 text-ink-muted" />
        <span className="hy-check__text min-w-0">
          <span className="font-medium">
            <Text value={chat.name} />
          </span>
          <span className="hy-meta">{t(chat.kind === "group" ? "setupChatGroup" : "setupChatPerson")}</span>
        </span>
      </label>
      {chat.excluded ? (
        <button
          type="button"
          className="hy-btn hy-btn--ghost min-h-12 lg:min-h-9"
          disabled={busy}
          aria-label={t("setupForgetChatLabel", { name: chat.name })}
          onClick={() => void send(true, true)}
        >
          {t("setupForgetChat")}
        </button>
      ) : null}
      {error ? (
        <div className="w-full">
          <Problem error={error} />
        </div>
      ) : null}
    </li>
  )
}

/** WhatsApp chats: ticked chats are read; an unticked chat can also be erased, after the card. */
export function WhatsAppChats() {
  const { t } = useI18n()
  const resource = useResource<{ schema: 1; chats: WhatsAppChat[] }>("/setup/whatsapp/chats")
  const [held, setHeld] = useState<{ id: string; name: string } | null>(null)
  return (
    <SetupPage title={t("setupWhatsAppChats")} hint={t("setupWhatsAppChatsHint")}>
      {held ? <HeldCard id={held.id} what={t("setupWhatForget", { name: held.name })} /> : null}
      <DataView
        resource={resource}
        isEmpty={(d) => d.chats.length === 0}
        empty={<EmptyState icon={MessageCircle} title={t("setupNoChats")} body={t("setupNoChatsBody")} />}
      >
        {(data) => (
          <section className="hy-glass hy-glass--card max-w-3xl overflow-clip" aria-label={t("setupWhatsAppChats")}>
            <ul className="hy-list">
              {data.chats.map((chat) => (
                <ChatRow key={chat.id} chat={chat} onHeld={setHeld} onChanged={resource.retry} />
              ))}
            </ul>
          </section>
        )}
      </DataView>
    </SetupPage>
  )
}

/** Telegram pairing requests: approving one (or replacing the paired account) goes through the card. */
export function TelegramSetup() {
  const { t, zone } = useI18n()
  const resource = useResource<TelegramPairing>("/setup/telegram/pairing")
  const [held, setHeld] = useState<string | null>(null)
  const [error, setError] = useState<ApiError | null>(null)
  const approving = useOnce()
  const approve = (code: string, replace: boolean) =>
    approving.run(async () => {
      setError(null)
      try {
        setHeld((await setup.telegramApprove(code, replace)).confirmation_id)
      } catch (caught) {
        setError(asError(caught))
      }
    })
  return (
    <SetupPage title={t("setupTelegram")} hint={t("setupTelegramHint")}>
      <Problem error={error} />
      {held ? <HeldCard id={held} what={t("setupWhatTelegram")} /> : null}
      <DataView resource={resource}>
        {(data) => (
          <Panel label={t("setupTelegram")}>
            <p className="hy-secondary text-ink">
              {data.paired ? t("setupTelegramPaired", { name: data.paired }) : t("setupTelegramNotPaired")}
            </p>
            {data.bot === false ? (
              <p className="hy-secondary" data-testid="telegram-no-bot">
                {t("setupTelegramNoBot")}{" "}
                <code className="hy-kbd jc-code" translate="no">
                  john onboard telegram
                </code>
              </p>
            ) : data.requests.length === 0 ? (
              <p className="hy-meta">{t("setupTelegramNoRequests")}</p>
            ) : (
              <ul className="hy-list overflow-clip border border-line">
                {data.requests.map((request) => (
                  <li key={request.code} className="hy-list__row flex-wrap items-center gap-3 px-3">
                    <div className="hy-list__body min-w-0">
                      <b>
                        <Text value={request.name} />
                      </b>{" "}
                      <span className="hy-kbd jc-code" translate="no">
                        {request.code}
                      </span>
                      <br />
                      <span className="hy-meta">
                        {t("setupAskedAt", { when: formatInstant(request.asked_at, zone) })} ·{" "}
                        {t("setupExpiresAt", { when: formatInstant(request.expires_at, zone) })}
                      </span>
                    </div>
                    <button type="button" className="hy-btn hy-btn--primary min-h-12 lg:min-h-9" disabled={approving.busy} onClick={() => void approve(request.code, data.paired !== null)}>
                      {data.paired ? t("setupTelegramReplace") : t("setupTelegramApprove")}
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </Panel>
        )}
      </DataView>
    </SetupPage>
  )
}
