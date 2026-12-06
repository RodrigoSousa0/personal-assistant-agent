import type { Memory } from "@/api/types"
import { toolLine, tryLine } from "@/api/toolLines"
import { Badge } from "@/components/ui"
import { useI18n } from "@/i18n"
import { skillName } from "@/lib/labels"
import { btn, HeldCard, ReplyText, ToolForm, ToolSection, Unavailable, useToolLine } from "./parts"

// Skills read from /memory (it already carries name and state). Workflows, sites and MCP servers
// have no read route: their list is the router's reply to `/workflows`, `/sites` and `/mcp`, shown
// as the text it is, and the owner names an item in a field.

export function SkillsSection({ skills }: { skills: Memory["skills"] }) {
  const { t } = useI18n()
  const line = useToolLine()
  const acting = !line.lan && !line.waiting
  return (
    <ToolSection id="tools-skills" title={t("tcSkills")} hint={t("tcSkillsHint")}>
      <Unavailable lan={line.lan} waiting={line.waiting} />
      {skills.length === 0 ? <p className="hy-secondary">{t("tcNoSkills")}</p> : null}
      <ul className="hy-list">
        {skills.map((s) => {
          const on = s.state === "on"
          const next = tryLine(() => (on ? toolLine.skillDisable(s.name) : toolLine.skillEnable(s.name)))
          return (
            <li key={s.name} className="hy-list__row items-center">
              <div className="hy-list__body">
                <p className="text-sm text-ink" id={`tool-skill-${s.name}`}>
                  {skillName(s.name)}
                </p>
              </div>
              <Badge tone={on ? "positive" : undefined}>{on ? t("skillOn") : t("skillOff")}</Badge>
              {acting ? (
                <button
                  type="button"
                  className={btn}
                  disabled={line.off || next === null}
                  aria-describedby={`tool-skill-${s.name}`}
                  onClick={() => next && void line.send(next)}
                >
                  {on ? t("tcTurnOff") : t("tcTurnOn")}
                </button>
              ) : null}
            </li>
          )
        })}
      </ul>
      {acting ? (
        <div className="hy-row gap-2" role="group" aria-label={t("tcLearning")}>
          <span className="hy-meta w-full">{t("tcLearningHint")}</span>
          <button type="button" className={btn} disabled={line.off} onClick={() => void line.send(toolLine.skillsLearning(true))}>
            {t("tcLearningOn")}
          </button>
          <button type="button" className={btn} disabled={line.off} onClick={() => void line.send(toolLine.skillsLearning(false))}>
            {t("tcLearningOff")}
          </button>
        </div>
      ) : null}
      <ReplyText text={line.reply} />
      <HeldCard id={line.heldId} />
    </ToolSection>
  )
}

export function WorkflowsSection() {
  const { t } = useI18n()
  const line = useToolLine()
  if (line.lan || line.waiting) {
    return (
      <ToolSection id="tools-workflows" title={t("tcWorkflows")} hint={t("tcWorkflowsHint")}>
        <Unavailable lan={line.lan} waiting={line.waiting} />
      </ToolSection>
    )
  }
  return (
    <ToolSection id="tools-workflows" title={t("tcWorkflows")} hint={t("tcWorkflowsHint")}>
      <div className="hy-row gap-2">
        <button type="button" className={btn} disabled={line.off} onClick={() => void line.send(toolLine.workflows())}>
          {t("tcShowList")}
        </button>
        <button type="button" className={btn} disabled={line.off} onClick={() => void line.send(toolLine.workflows(true))}>
          {t("tcShowArchived")}
        </button>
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
          {t("tcShowList")}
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
          {t("tcShowList")}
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
