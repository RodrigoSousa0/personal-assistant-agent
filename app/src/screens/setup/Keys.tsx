import { useId, useState, type FormEvent } from "react"
import { ApiError } from "@/api/client"
import { setup, type McpAdd } from "@/api/setup"
import { useI18n } from "@/i18n"
import { asError, HeldCard, Panel, Problem, SecretField, SetupPage } from "./common"

/** Keys: each one is posted once and never shown again (AD-40 rule 3). */
export function KeysSetup() {
  const { t } = useI18n()
  return (
    <SetupPage title={t("setupKeys")} hint={t("setupKeysHint")}>
      <Panel label={t("setupKeys")}>
        <SecretField name="telegram_token" label={t("setupKeyTelegram")} hint={t("setupKeyTelegramHint")} />
        <hr className="hy-divider" />
        <SecretField name="claude_key" label={t("setupKeyClaude")} hint={t("setupKeyClaudeHint")} />
        <hr className="hy-divider" />
        <SecretField name="tavily_key" label={t("setupKeyTavily")} hint={t("setupKeyTavilyHint")} />
      </Panel>
    </SetupPage>
  )
}

const SERVER = /^[A-Za-z0-9_-]{1,64}$/
const VAR = /^[A-Z_][A-Z0-9_]{0,63}$/
const lines = (text: string) => text.split("\n").map((line) => line.trim()).filter((line) => line !== "")

/** The form's text as the route's body, or `null` when a line is not in the shape asked for. */
export function parseMcp(name: string, command: string, env: string, secrets: string): McpAdd | null {
  const words = lines(command)
  const pairs = lines(env).map((line) => {
    const at = line.indexOf("=")
    return at > 0 ? ([line.slice(0, at).trim(), line.slice(at + 1)] as const) : null
  })
  const secretNames = lines(secrets)
  if (!SERVER.test(name.trim()) || words.length === 0) return null
  if (pairs.some((pair) => pair === null || !VAR.test(pair[0])) || secretNames.some((s) => !VAR.test(s))) return null
  return {
    name: name.trim(),
    command: words,
    env: Object.fromEntries(pairs.filter((pair) => pair !== null)),
    secret_env: secretNames,
  }
}

/** Other programs (MCP servers): the exact command is shown on the card before anything runs. */
export function McpSetup() {
  const { t } = useI18n()
  const id = useId()
  const [name, setName] = useState("")
  const [command, setCommand] = useState("")
  const [env, setEnv] = useState("")
  const [secrets, setSecrets] = useState("")
  const [invalid, setInvalid] = useState(false)
  const [error, setError] = useState<ApiError | null>(null)
  const [held, setHeld] = useState<{ id: string; body: McpAdd } | null>(null)

  const submit = async (event: FormEvent) => {
    event.preventDefault()
    const body = parseMcp(name, command, env, secrets)
    setInvalid(body === null)
    setError(null)
    if (body === null) return
    try {
      setHeld({ id: (await setup.mcpAdd(body)).confirmation_id, body })
    } catch (caught) {
      setError(asError(caught))
    }
  }

  const field = (key: string, label: string, hint: string, value: string, set: (v: string) => void, rows?: number) => (
    <div className="hy-field">
      <label className="hy-field__label" htmlFor={`${id}-${key}`}>
        {label}
      </label>
      <p className="hy-field__help" id={`${id}-${key}-hint`}>
        {hint}
      </p>
      {rows ? (
        <textarea
          id={`${id}-${key}`}
          className="hy-input h-auto py-2"
          rows={rows}
          spellCheck={false}
          aria-describedby={`${id}-${key}-hint`}
          value={value}
          onChange={(event) => set(event.target.value)}
        />
      ) : (
        <input
          id={`${id}-${key}`}
          className="hy-input"
          autoComplete="off"
          spellCheck={false}
          aria-describedby={`${id}-${key}-hint`}
          value={value}
          onChange={(event) => set(event.target.value)}
        />
      )}
    </div>
  )

  return (
    <SetupPage title={t("setupMcp")} hint={t("setupMcpHint")}>
      <Panel label={t("setupMcp")}>
        <form className="hy-stack gap-4" onSubmit={(event) => void submit(event)}>
          {field("name", t("setupMcpName"), t("setupMcpNameHint"), name, setName)}
          {field("command", t("setupMcpCommand"), t("setupMcpCommandHint"), command, setCommand, 3)}
          {field("env", t("setupMcpEnv"), t("setupMcpEnvHint"), env, setEnv, 2)}
          {field("secrets", t("setupMcpSecrets"), t("setupMcpSecretsHint"), secrets, setSecrets, 2)}
          {invalid ? <Problem text={t("setupMcpInvalid")} /> : null}
          <Problem error={error} />
          <button type="submit" className="hy-btn hy-btn--primary min-h-12 w-fit md:min-h-10">
            {t("setupMcpAdd")}
          </button>
        </form>
      </Panel>
      {held ? (
        <div className="hy-stack max-w-3xl gap-4">
          <HeldCard id={held.id} what={t("setupWhatMcp", { name: held.body.name })} />
          {held.body.secret_env.length > 0 ? (
            <Panel label={t("setupMcpSecrets")}>
              {held.body.secret_env.map((secret) => (
                <SecretField key={secret} name={`mcp:${held.body.name}:${secret}`} label={secret} hint={t("setupMcpSecretHint", { server: held.body.name })} />
              ))}
            </Panel>
          ) : null}
        </div>
      ) : null}
    </SetupPage>
  )
}
