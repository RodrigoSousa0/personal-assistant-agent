import { useId, useState } from "react"
import type { Memory } from "@/api/types"
import { parseWorkflowRows, toolLine, tryLine, type WorkflowRow } from "@/api/toolLines"
import { Switch } from "@/components/ui"
import { useI18n } from "@/i18n"
import { useLayout } from "@/lib/layout"
import { skillName } from "@/lib/labels"
import { HeldCard, ReplyText, ToolForm, ToolSection, Unavailable, useToolBtn, useToolLine } from "./parts"

// Skills read from /memory (it already carries name and state). Workflows, sites and MCP servers
// have no read route: their list is the router's reply to `/workflows`, `/sites` and `/mcp`, shown
// as the text it is, and the owner names an item in a field.

/** One labelled list row with a switch: the pattern every on/off on this screen uses. */
function SwitchRow(props: { id: string; label: string; hint?: string; checked: boolean; disabled: boolean; onChange: (next: boolean) => void }) {
  const phone = useLayout() === "phone"
  return (
    <li className={phone ? "flex min-h-14 items-center justify-between gap-4 py-3" : "hy-list__row min-h-14 items-center"}>
      <div className={phone ? "min-w-0" : "hy-list__body"}>
        <p className={phone ? "text-[16px] leading-[22px] text-kit-fg" : "text-sm text-ink"} id={props.id}>
          {props.label}
        </p>
        {props.hint ? (
          <p className={phone ? "mt-0.5 text-[14px] text-kit-muted-fg" : "hy-meta"} id={`${props.id}-hint`}>
            {props.hint}
          </p>
        ) : null}
      </div>
      <Switch
        checked={props.checked}
        labelledBy={props.id}
        describedBy={props.hint ? `${props.id}-hint` : undefined}
        disabled={props.disabled}
        onChange={props.onChange}
      />
    </li>
  )
}

export function SkillsSection({ skills, learning }: { skills: Memory["skills"]; learning: Memory["learning"] }) {
  const { t } = useI18n()
  const line = useToolLine()
  // The stored policy from /memory: only "on" is on (no policy is off, fail closed; paused is off).
  // A switch flipped here holds its new state until /memory is read again.
  const [flipped, setFlipped] = useState<boolean | null>(null)
  const checked = flipped ?? learning === "on"
  // A frozen catalog refuses the change, so the switch is not offered as if it worked.
  const frozen = learning === "frozen"
  const acting = !line.lan && !line.waiting
  const phone = useLayout() === "phone"
  const setLearningTo = async (on: boolean) => {
    const answer = await line.send(toolLine.skillsLearning(on))
    // Only a line that ran moves the switch; a held one waits for the owner's code on its card.
    if (answer?.kind === "command" && answer.executed) setFlipped(on)
  }
  return (
    <ToolSection id="tools-skills" title={t("tcSkills")} hint={t("tcSkillsHint")}>
      <Unavailable lan={line.lan} waiting={line.waiting} />
      {skills.length === 0 ? <p className={phone ? "text-[14px] text-kit-muted-fg" : "hy-secondary"}>{t("tcNoSkills")}</p> : null}
      <ul className={phone ? "divide-y divide-kit-border" : "hy-list"}>
        {skills.map((s) => {
          const on = s.state === "on"
          const next = tryLine(() => (on ? toolLine.skillDisable(s.name) : toolLine.skillEnable(s.name)))
          // The switch shows the server's state; a click asks for the change and never flips first.
          return (
            <SwitchRow
              key={s.name}
              id={`tool-skill-${s.name}`}
              label={skillName(s.name)}
              checked={on}
              disabled={!acting || line.off || next === null}
              onChange={() => next && void line.send(next)}
            />
          )
        })}
      </ul>
      {acting ? (
        <ul className={phone ? "divide-y divide-kit-border" : "hy-list"}>
          <SwitchRow
            id="tools-learning"
            label={t("tcLearning")}
            hint={frozen ? t("tcLearningFrozen") : t("tcLearningHint")}
            checked={checked}
            disabled={line.off || frozen}
            onChange={(next) => void setLearningTo(next)}
          />
        </ul>
      ) : null}
      <ReplyText text={line.reply} />
      <HeldCard id={line.heldId} />
    </ToolSection>
  )
}

const routineStates: Record<string, Parameters<ReturnType<typeof useI18n>["t"]>[0]> = {
  active: "tcRoutineOn",
  off: "tcRoutineOff",
  checked: "tcRoutineChecked",
  draft: "tcRoutineDraft",
  stale: "tcRoutineStale",
  archived: "tcRoutineArchived",
}

/** One learned routine: its name in words, what it is, and its own buttons (the same lines the form sends). */
function RoutineRow(props: { row: WorkflowRow; disabled: boolean; send: (line: string) => void }) {
  const { t } = useI18n()
  const btn = useToolBtn()
  const phone = useLayout() === "phone"
  const [asking, setAsking] = useState(false)
  const { row } = props
  const label = skillName(row.name)
  const on = row.state === "active"
  const named = (action: string) => t("tcRoutineAction", { action, name: label })
  const state = routineStates[row.state]
  const meta = [
    state ? t(state) : row.state,
    row.pinned ? t("tcRoutinePinned") : null,
    row.effect === "changes" ? t("tcRoutineChanges") : t("tcRoutineReads"),
    t("tcRoutineUses", { n: row.uses }),
  ].filter(Boolean)
  return (
    <li className={phone ? "flex flex-col gap-2 py-3" : "hy-list__row flex-col items-start gap-2"}>
      <div className="min-w-0">
        <p className={phone ? "text-[16px] leading-[22px] text-kit-fg" : "text-sm text-ink"}>{label}</p>
        <p className={phone ? "text-[14px] text-kit-muted-fg" : "hy-meta"}>{meta.join(" · ")}</p>
      </div>
      <div className="hy-row gap-2">
        <button type="button" className={btn} aria-label={named(on ? t("tcTurnOff") : t("tcTurnOn"))} disabled={props.disabled} onClick={() => props.send(toolLine.workflow(on ? "off" : "on", row.name))}>
          {on ? t("tcTurnOff") : t("tcTurnOn")}
        </button>
        {row.pinned ? null : (
          <button type="button" className={btn} aria-label={named(t("tcPin"))} disabled={props.disabled} onClick={() => props.send(toolLine.workflow("pin", row.name))}>
            {t("tcPin")}
          </button>
        )}
        <button type="button" className={btn} aria-label={named(t("tcDelete"))} disabled={props.disabled} onClick={() => setAsking(true)}>
          {t("tcDelete")}
        </button>
      </div>
      {asking ? (
        <p className="hy-banner hy-banner--warning w-auto" role="alert">
          <span className="hy-banner__body">{t("tcDeleteWorkflowAsk")}</span>
          <button
            type="button"
            className={`${btn} hy-btn--danger`}
            disabled={props.disabled}
            onClick={() => {
              setAsking(false)
              props.send(toolLine.workflow("delete", row.name))
            }}
          >
            {t("tcDeleteYes")}
          </button>
          <button type="button" className={btn} onClick={() => setAsking(false)}>
            {t("cancel")}
          </button>
        </p>
      ) : null}
    </li>
  )
}

export function WorkflowsSection() {
  const btn = useToolBtn()
  const { t } = useI18n()
  const line = useToolLine()
  const archivedId = useId()
  const [archived, setArchived] = useState(false)
  // Rows exist once a list reply parsed; until then (and when it does not parse) the typed form stays.
  const [rows, setRows] = useState<WorkflowRow[] | null>(null)
  const [note, setNote] = useState<string | null>(null)
  const phone = useLayout() === "phone"
  const list = async () => {
    const answer = await line.send(toolLine.workflows(archived))
    if (answer?.kind !== "command") return
    const parsed = parseWorkflowRows(answer.reply)
    setRows(parsed.length > 0 ? parsed : null)
    setNote(null)
  }
  const change = async (command: string) => {
    const answer = await line.send(command)
    if (answer?.kind !== "command") return
    // The list is read again so the row shows what the router now says; the change's own reply stays.
    const reply = answer.reply
    const again = await line.send(toolLine.workflows(archived))
    if (again?.kind === "command") {
      const parsed = parseWorkflowRows(again.reply)
      setRows(parsed.length > 0 ? parsed : null)
    }
    setNote(reply)
  }
  if (line.lan || line.waiting) {
    return (
      <ToolSection id="tools-workflows" title={t("tcWorkflows")} hint={t("tcWorkflowsHint")}>
        <Unavailable lan={line.lan} waiting={line.waiting} />
      </ToolSection>
    )
  }
  return (
    <ToolSection id="tools-workflows" title={t("tcWorkflows")} hint={t("tcWorkflowsHint")}>
      <div className="hy-row items-center gap-3">
        <button type="button" className={btn} disabled={line.off} onClick={() => void list()}>
          {t("tcShowWorkflows")}
        </button>
        <label className={phone ? "inline-flex min-h-11 cursor-pointer items-center gap-2 text-[16px] text-kit-fg" : "hy-secondary inline-flex min-h-12 cursor-pointer items-center gap-2 lg:min-h-8"} htmlFor={archivedId}>
          <input id={archivedId} type="checkbox" className={phone ? "size-5 accent-[var(--kit-primary)]" : "size-5 accent-[var(--accent)]"} checked={archived} onChange={(e) => setArchived(e.target.checked)} />
          {t("tcShowArchived")}
        </label>
      </div>
      {rows ? (
        <>
          <ul className={phone ? "divide-y divide-kit-border" : "hy-list"} aria-label={t("tcRoutinesList")}>
            {rows.map((row) => (
              <RoutineRow key={row.name} row={row} disabled={line.off} send={(l) => void change(l)} />
            ))}
          </ul>
          <ReplyText text={note} />
        </>
      ) : (
        <ReplyText text={line.reply} />
      )}
      {rows ? null : <ToolForm
        legend={t("tcWorkflows")}
        fields={[{ label: t("tcWorkflowName"), hint: t("tcNameHint") }]}
        disabled={line.off}
        send={(l) => void line.send(l)}
        buttons={[
          { label: t("tcTurnOn"), build: ([n = ""]) => toolLine.workflow("on", n) },
          { label: t("tcTurnOff"), build: ([n = ""]) => toolLine.workflow("off", n) },
          { label: t("tcPin"), build: ([n = ""]) => toolLine.workflow("pin", n) },
          {
            label: t("tcDelete"),
            build: ([n = ""]) => toolLine.workflow("delete", n),
            confirm: t("tcDeleteWorkflowAsk"),
            confirmLabel: t("tcDeleteYes"),
          },
        ]}
      />}
      <HeldCard id={line.heldId} />
    </ToolSection>
  )
}

export function SitesSection() {
  const btn = useToolBtn()
  const { t } = useI18n()
  const line = useToolLine()
  if (line.lan || line.waiting) {
    return (
      <ToolSection id="tools-sites" title={t("tcSites")} hint={t("tcSitesHint")}>
        <Unavailable lan={line.lan} waiting={line.waiting} />
      </ToolSection>
    )
  }
  return (
    <ToolSection id="tools-sites" title={t("tcSites")} hint={t("tcSitesHint")}>
      <div className="hy-row gap-2">
        <button type="button" className={btn} disabled={line.off} onClick={() => void line.send(toolLine.sites())}>
          {t("tcShowSites")}
        </button>
        <button type="button" className={btn} disabled={line.off} onClick={() => void line.send(toolLine.siteRefreshAll())}>
          {t("tcRefreshAll")}
        </button>
      </div>
      <ReplyText text={line.reply} />
      <ToolForm
        legend={t("tcAddSite")}
        fields={[{ label: t("tcSiteAddress") }, { label: t("tcSitePrefixes"), hint: t("tcSitePrefixesHint"), optional: true }]}
        disabled={line.off}
        send={(l) => void line.send(l)}
        buttons={[{ label: t("tcAdd"), build: ([url = "", prefixes = ""]) => toolLine.siteAdd(url, prefixes) }]}
      />
      <ToolForm
        legend={t("tcManageSite")}
        fields={[{ label: t("tcSiteHost") }]}
        disabled={line.off}
        send={(l) => void line.send(l)}
        buttons={[
          { label: t("tcRemove"), build: ([h = ""]) => toolLine.siteRemove(h) },
          { label: t("tcRefresh"), build: ([h = ""]) => toolLine.siteRefresh(h) },
        ]}
      />
      <HeldCard id={line.heldId} />
    </ToolSection>
  )
}

export function McpSection() {
  const btn = useToolBtn()
  const { t } = useI18n()
  const line = useToolLine()
  const phone = useLayout() === "phone"
  if (line.lan || line.waiting) {
    return (
      <ToolSection id="tools-mcp" title={t("tcMcp")} hint={t("tcMcpHint")}>
        <Unavailable lan={line.lan} waiting={line.waiting} />
      </ToolSection>
    )
  }
  return (
    <ToolSection id="tools-mcp" title={t("tcMcp")} hint={t("tcMcpHint")}>
      <div className="hy-row gap-2">
        <button type="button" className={btn} disabled={line.off} onClick={() => void line.send(toolLine.mcp())}>
          {t("tcShowMcp")}
        </button>
      </div>
      <ReplyText text={line.reply} />
      <ToolForm
        legend={t("tcMcp")}
        fields={[{ label: t("tcServer"), hint: t("tcNameHint") }, { label: t("tcTool"), optional: true }]}
        disabled={line.off}
        send={(l) => void line.send(l)}
        buttons={[
          { label: t("tcShow"), build: ([s = ""]) => toolLine.mcpShow(s) },
          { label: t("tcToolOff"), build: ([s = "", tool = ""]) => toolLine.mcpDisable(s, tool) },
          { label: t("tcServerOff"), build: ([s = ""]) => toolLine.mcpOff(s) },
        ]}
      />
      <p className={phone ? "text-[14px] text-kit-muted-fg" : "hy-meta"}>{t("tcMcpComputer")}</p>
      <HeldCard id={line.heldId} />
    </ToolSection>
  )
}
