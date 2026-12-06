import { useId, useState } from "react"
import type { Memory } from "@/api/types"
import { toolLine, tryLine } from "@/api/toolLines"
import { Switch } from "@/components/ui"
import { useI18n } from "@/i18n"
import { skillName } from "@/lib/labels"
import { btn, HeldCard, ReplyText, ToolForm, ToolSection, Unavailable, useToolLine } from "./parts"

// Skills read from /memory (it already carries name and state). Workflows, sites and MCP servers
// have no read route: their list is the router's reply to `/workflows`, `/sites` and `/mcp`, shown
// as the text it is, and the owner names an item in a field.

/** One labelled list row with a switch: the pattern every on/off on this screen uses. */
function SwitchRow(props: { id: string; label: string; hint?: string; checked: boolean; disabled: boolean; onChange: (next: boolean) => void }) {
  return (
    <li className="hy-list__row min-h-14 items-center">
      <div className="hy-list__body">
        <p className="text-sm text-ink" id={props.id}>
          {props.label}
        </p>
        {props.hint ? (
          <p className="hy-meta" id={`${props.id}-hint`}>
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

export function SkillsSection({ skills }: { skills: Memory["skills"] }) {
  const { t } = useI18n()
  const line = useToolLine()
  // No route reads the learning policy, and it starts on (AD-33), so the switch shows on until the
  // owner flips it here. shortcut: a change made from Telegram is not seen; upgrade when /memory carries it.
  const [learning, setLearning] = useState(true)
  const acting = !line.lan && !line.waiting
  const setLearningTo = async (on: boolean) => {
    const answer = await line.send(toolLine.skillsLearning(on))
    // Only a line that ran moves the switch; a held one waits for the owner's code on its card.
    if (answer?.kind === "command" && answer.executed) setLearning(on)
  }
  return (
    <ToolSection id="tools-skills" title={t("tcSkills")} hint={t("tcSkillsHint")}>
      <Unavailable lan={line.lan} waiting={line.waiting} />
      {skills.length === 0 ? <p className="hy-secondary">{t("tcNoSkills")}</p> : null}
      <ul className="hy-list">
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
        <ul className="hy-list">
          <SwitchRow
            id="tools-learning"
            label={t("tcLearning")}
            hint={t("tcLearningHint")}
            checked={learning}
            disabled={line.off}
            onChange={(next) => void setLearningTo(next)}
          />
        </ul>
      ) : null}
      <ReplyText text={line.reply} />
      <HeldCard id={line.heldId} />
    </ToolSection>
  )
}

export function WorkflowsSection() {
  const { t } = useI18n()
  const line = useToolLine()
  const archivedId = useId()
  const [archived, setArchived] = useState(false)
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
        <button type="button" className={btn} disabled={line.off} onClick={() => void line.send(toolLine.workflows(archived))}>
          {t("tcShowWorkflows")}
        </button>
        <label className="hy-secondary inline-flex min-h-12 cursor-pointer items-center gap-2 md:min-h-8" htmlFor={archivedId}>
          <input id={archivedId} type="checkbox" className="size-5 accent-[var(--accent)]" checked={archived} onChange={(e) => setArchived(e.target.checked)} />
          {t("tcShowArchived")}
        </label>
      </div>
      <ReplyText text={line.reply} />
      <ToolForm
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
      />
      <HeldCard id={line.heldId} />
    </ToolSection>
  )
}

export function SitesSection() {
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
  const { t } = useI18n()
  const line = useToolLine()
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
      <p className="hy-meta">{t("tcMcpComputer")}</p>
      <HeldCard id={line.heldId} />
    </ToolSection>
  )
}
