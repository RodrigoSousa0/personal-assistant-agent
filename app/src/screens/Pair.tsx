import { QrCode, Smartphone } from "lucide-react"
import { useId, useState, type FormEvent } from "react"
import { ApiError, pairDevice } from "@/api/client"
import { fromBase64url } from "@/api/device"
import { App } from "@/App"
import { AuthCard } from "@/components/SignedOut"
import { I18nProvider, useI18n, type Key } from "@/i18n"

export interface PairCode {
  code: string
  secret: Uint8Array
}

/**
 * Reads `#c=<code>&s=<secret>` once (AD-39 item 2) and removes the fragment from the address bar
 * before anything else runs, so the secret is not left in the history. Called before React renders.
 * Anything malformed is "no code", never an exception.
 */
export function readPairFragment(): PairCode | null {
  const hash = window.location.hash
  window.history.replaceState(null, "", `${window.location.pathname}${window.location.search}`)
  return pairFromHash(hash)
}

/** The server writes exactly `c` and `s`, once each; any other shape is no code. */
function pairFromHash(hash: string): PairCode | null {
  const params = new URLSearchParams(hash.replace(/^#/, ""))
  if ([...params.keys()].sort().join("&") !== "c&s") return null
  const code = params.get("c") ?? ""
  const secret = fromBase64url(params.get("s") ?? "")
  if (!/^[A-Za-z0-9]{1,32}$/.test(code) || secret === null || secret.length !== 32) return null
  return { code, secret }
}

/**
 * A pairing link the owner pasted: this app's own `/pair#c=<code>&s=<secret>` on this origin, and
 * nothing else (another scheme, host, port, path, a query or surrounding text is null). The link is
 * only read, never opened, so a pasted address can lead nowhere.
 */
export function parsePairLink(text: string, origin: string = window.location.origin): PairCode | null {
  let url: URL
  try {
    url = new URL(text.trim())
  } catch {
    return null
  }
  if (url.origin !== origin || url.pathname !== "/pair" || url.search !== "" || url.username !== "" || url.password !== "") return null
  return pairFromHash(url.hash)
}

function problemKey(error: unknown): Key {
  if (!(error instanceof ApiError) || error.status === 0) return "pairUnreachable"
  return "pairWrongCode"
}

/** `/pair` on the phone: the pairing page, then the app on Today. There is no `/me` before pairing,
 * so the page speaks the browser's language. */
export function PairRoute({ pair }: { pair: PairCode | null }) {
  const [paired, setPaired] = useState(false)
  if (paired) return <App />
  const language = navigator.language.toLowerCase().startsWith("pt") ? "pt" : "en"
  return (
    <I18nProvider language={language} zone={undefined}>
      <PairPage
        pair={pair}
        onPaired={() => {
          window.history.replaceState(null, "", "/#/today")
          setPaired(true)
        }}
      />
    </I18nProvider>
  )
}

/** The phone's pairing page: one field, the device's name. Only the code, the name and the proof
 * are sent; the secret and the key stay on the phone. */
export function PairPage(props: { pair: PairCode | null; onPaired: () => void; unpaired?: boolean }) {
  const { t } = useI18n()
  const fieldId = useId()
  const [label, setLabel] = useState("")
  const [busy, setBusy] = useState(false)
  const [problem, setProblem] = useState<Key | null>(null)
  const [pasted, setPasted] = useState<PairCode | null>(null)
  const pair = props.pair ?? pasted

  if (pair === null) {
    return (
      <AuthCard icon={props.unpaired ? Smartphone : QrCode} title={t(props.unpaired ? "unpairedTitle" : "pairNoCodeTitle")}>
        <p className="hy-secondary text-ink">{t(props.unpaired ? "unpairedBody" : "pairNoCodeBody")}</p>
        {problem ? (
          <p className="hy-banner hy-banner--warning" role="alert">
            <span className="hy-banner__body">{t(problem)}</span>
          </p>
        ) : null}
        <PasteLink
          onLink={(link) => {
            setProblem(null)
            setPasted(link)
          }}
        />
      </AuthCard>
    )
  }

  const submit = async (event: FormEvent) => {
    event.preventDefault()
    if (busy || label.trim() === "") return
    setBusy(true)
    setProblem(null)
    try {
      await pairDevice(pair.code, pair.secret, label.trim())
      props.onPaired()
    } catch (error) {
      setProblem(problemKey(error))
      setBusy(false)
      setPasted(null) // a pasted code that failed goes back to the paste field, with the reason
    }
  }

  return (
    <AuthCard icon={Smartphone} title={t("pairTitle")}>
      <p className="hy-secondary text-ink">{t("pairBody")}</p>
      <form className="hy-stack mt-2 gap-3" onSubmit={(event) => void submit(event)}>
        <label className="hy-label" htmlFor={fieldId}>
          {t("pairLabel")}
        </label>
        <input
          id={fieldId}
          className="hy-input h-12 w-full"
          maxLength={40}
          autoComplete="off"
          required
          value={label}
          onChange={(event) => setLabel(event.target.value)}
        />
        {problem ? (
          <p className="hy-banner hy-banner--warning" role="alert">
            <span className="hy-banner__body">{t(problem)}</span>
          </p>
        ) : null}
        <button type="submit" className="hy-btn hy-btn--primary min-h-12 w-full" disabled={busy || label.trim() === ""}>
          {busy ? t("pairWorking") : t("pairSubmit")}
        </button>
      </form>
    </AuthCard>
  )
}

/**
 * A home-screen app keeps its own storage on an iPhone, apart from the browser that scanned the
 * code, so it cannot pair by scanning. The owner copies the code's link from the camera and pastes
 * it here instead. The field is emptied on every try, so the secret does not stay on screen.
 */
function PasteLink({ onLink }: { onLink: (pair: PairCode) => void }) {
  const { t } = useI18n()
  const fieldId = useId()
  const [text, setText] = useState("")
  const [wrong, setWrong] = useState(false)

  const submit = (event: FormEvent) => {
    event.preventDefault()
    const pair = parsePairLink(text)
    setText("")
    if (pair === null) setWrong(true)
    else onLink(pair)
  }

  return (
    <form className="hy-stack mt-2 gap-3" onSubmit={submit}>
      <label className="hy-label" htmlFor={fieldId}>
        {t("pairPasteLabel")}
      </label>
      <p className="hy-meta" id={`${fieldId}-help`}>
        {t("pairPasteHelp")}
      </p>
      <input
        id={fieldId}
        className="hy-input h-12 w-full"
        inputMode="url"
        autoComplete="off"
        autoCapitalize="off"
        autoCorrect="off"
        spellCheck={false}
        aria-describedby={`${fieldId}-help`}
        value={text}
        onChange={(event) => {
          setText(event.target.value)
          setWrong(false)
        }}
      />
      {wrong ? (
        <p className="hy-banner hy-banner--warning" role="alert">
          <span className="hy-banner__body">{t("pairPasteWrong")}</span>
        </p>
      ) : null}
      <button type="submit" className="hy-btn min-h-12 w-full" disabled={text.trim() === ""}>
        {t("pairPasteSubmit")}
      </button>
    </form>
  )
}
