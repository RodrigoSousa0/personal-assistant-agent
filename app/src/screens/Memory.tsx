import { Brain, MessageCircle, Pin, Search } from "lucide-react"
import { useState, type ReactNode } from "react"
import type { Memory, MemoryNote } from "@/api/types"
import { command } from "@/api/harness"
import { useResource } from "@/api/useResource"
import { Waiting } from "@/components/Waiting"
import { Badge, DataView, EmptyState, Text } from "@/components/ui"
import { useI18n } from "@/i18n"
import { formatInstant } from "@/lib/format"
import { hrefFor } from "@/lib/route"
import { useActions } from "@/state/actions"
import { useChat } from "@/state/chat"

function NoteCard({ note, hintId }: { note: MemoryNote; hintId: string }) {
  const { t, language, zone } = useI18n()
  const actions = useActions()
  const [asking, setAsking] = useState(false)
  const disabled = !actions.enabled || actions.busy
  const hint = actions.waiting ? hintId : undefined
  return (
    <article className="hy-glass hy-glass--2 hy-stack gap-2 rounded-lg p-4" data-testid="note">
      <p className="hy-label min-w-0 text-base leading-snug break-words">
        <Text value={note.text} />
      </p>
      <p className="hy-meta flex flex-wrap items-center gap-x-2 gap-y-1">
        <span>{note.source === "owner" ? t("youSaid") : t("johnNoted")}</span>
        <span>
          {note.last_used_at
            ? t("lastUsed", { when: formatInstant(note.last_used_at, zone, language) })
            : t("neverUsed")}
        </span>
        {note.pinned ? (
          <span className="inline-flex items-center gap-1">
            <Pin aria-hidden="true" className="size-3.5" />
            {t("pinned")}
          </span>
        ) : null}
      </p>
      {actions.lan ? null : asking ? (
        <div className="hy-stack gap-2" role="group" aria-label={t("forgetAsk")}>
          <p className="hy-secondary text-ink">{t("forgetAsk")}</p>
          <div className="hy-row gap-2">
            <button
              type="button"
              className="hy-btn hy-btn--danger hy-btn--sm min-h-12 md:min-h-0"
              disabled={disabled}
              onClick={() => {
                setAsking(false)
                void actions.run(command.memoryForget(note.id))
              }}
            >
              {t("forget")}
            </button>
            <button type="button" className="hy-btn hy-btn--sm min-h-12 md:min-h-0" onClick={() => setAsking(false)}>
              {t("cancel")}
            </button>
          </div>
        </div>
      ) : (
        <div className="hy-row gap-2">
          <button
            type="button"
            className="hy-btn hy-btn--sm min-h-12 md:min-h-0"
            disabled={disabled}
            aria-describedby={hint}
            onClick={() => void actions.run(note.pinned ? command.memoryUnpin(note.id) : command.memoryPin(note.id))}
          >
            {note.pinned ? t("unpin") : t("pin")}
          </button>
          <button
            type="button"
            className="hy-btn hy-btn--sm min-h-12 md:min-h-0"
            disabled={disabled}
            aria-describedby={hint}
            onClick={() => setAsking(true)}
          >
            {t("forget")}
          </button>
        </div>
      )}
    </article>
  )
}

function Panel(props: { id: string; title: string; children: ReactNode }) {
  return (
    <section className="hy-glass hy-glass--card hy-pad--sm hy-stack gap-3 md:p-5" aria-labelledby={props.id}>
      <h2 className="hy-title" id={props.id}>
        {props.title}
      </h2>
      {props.children}
    </section>
  )
}

function MemoryBody({ data }: { data: Memory }) {
  const { t, language, zone } = useI18n()
  const [query, setQuery] = useState("")
  const needle = query.trim().toLowerCase()
  const match = (text: string | null) => needle === "" || (text ?? "").toLowerCase().includes(needle)
  const about = data.notes.filter((n) => n.kind === "profile" && match(n.text))
  const remember = data.notes.filter((n) => n.kind !== "profile" && match(n.text))
  const skills = data.skills.filter((s) => match(s.name))
  const facts = data.facts.filter((f) => match(f.label))
  const nothing = about.length + remember.length + skills.length + facts.length === 0
  const note = "memory-actions-note"
  const actions = useActions()
  const chat = useChat()
  const turns =
    data.conversation_turns === 1 ? t("turnsReadOne") : t("turnsRead", { n: data.conversation_turns })

  return (
    <>
      <div className="hy-glass hy-glass--card hy-pad--sm hy-stack gap-3 md:p-5">
        <div className="hy-search">
          <Search aria-hidden="true" />
          <input
            className="hy-input h-12 w-full md:h-10"
            type="search"
            aria-label={t("memorySearch")}
            placeholder={t("memorySearch")}
            value={query}
            onChange={(event) => setQuery(event.target.value)}
          />
        </div>
        <p className="hy-meta">{turns}</p>
        <div className="hy-row gap-2">
          <button
            type="button"
            className="hy-btn hy-btn--sm min-h-12 md:min-h-0"
            onClick={() => {
              chat.requestFocus()
              window.location.hash = hrefFor("chat")
            }}
          >
            <MessageCircle aria-hidden="true" />
            {t("tellJohn")}
          </button>
        </div>
        {actions.lan ? (
          <Waiting feature="lan" />
        ) : actions.waiting && data.notes[0] ? (
          <Waiting feature="memory" command={command.memoryForget(data.notes[0].id)} id={note} />
        ) : null}
      </div>

      {nothing && needle !== "" ? (
        <EmptyState icon={Search} title={t("noResultsTitle", { q: query.trim() })} body={t("noResultsBody")}>
          <button type="button" className="hy-btn min-h-12 md:min-h-0" onClick={() => setQuery("")}>
            {t("clearSearch")}
          </button>
        </EmptyState>
      ) : null}

      {about.length > 0 ? (
        <Panel id="mem-about" title={t("aboutYou")}>
          <div className="grid gap-3 md:grid-cols-2">
            {about.map((n) => (
              <NoteCard key={n.id} note={n} hintId={note} />
            ))}
          </div>
        </Panel>
      ) : null}
      {remember.length > 0 ? (
        <Panel id="mem-notes" title={t("thingsToRemember")}>
          <div className="grid gap-3 md:grid-cols-2">
            {remember.map((n) => (
              <NoteCard key={n.id} note={n} hintId={note} />
            ))}
          </div>
        </Panel>
      ) : null}
      {skills.length > 0 ? (
        <Panel id="mem-skills" title={t("skillsLearned")}>
          <ul className="hy-list">
            {skills.map((s) => (
              <li key={s.name} className="hy-list__row items-center px-0">
                <div className="hy-list__body">
                  <b className="font-mono">{s.name}</b>
                  {s.learned_at ? (
                    <>
                      <br />
                      <span className="hy-meta">
                        {t("learned", { when: formatInstant(s.learned_at, zone, language) })}
                      </span>
                    </>
                  ) : null}
                </div>
                <Badge tone={s.state === "on" ? "positive" : undefined}>
                  {s.state === "on" ? t("skillOn") : s.state === "off" ? t("skillOff") : s.state}
                </Badge>
              </li>
            ))}
          </ul>
        </Panel>
      ) : null}
      {facts.length > 0 ? (
        <Panel id="mem-facts" title={t("alsoRemembered")}>
          <dl className="hy-kv">
            {facts.map((f) => (
              <div key={f.label} className="contents">
                <dt>{f.label}</dt>
                <dd className="hy-num">{f.count}</dd>
              </div>
            ))}
          </dl>
        </Panel>
      ) : null}
    </>
  )
}

export function MemoryScreen() {
  const { t } = useI18n()
  const resource = useResource<Memory>("/memory")
  return (
    <>
      <DataView
        resource={resource}
        isEmpty={(d) => d.notes.length + d.skills.length + d.facts.length === 0}
        empty={<EmptyState icon={Brain} title={t("memoryEmptyTitle")} body={t("memoryEmptyBody")} />}
      >
        {(data) => <MemoryBody data={data} />}
      </DataView>
    </>
  )
}
