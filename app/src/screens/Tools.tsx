import type { ReactNode } from "react"
import type { Memory } from "@/api/types"
import { useResource } from "@/api/useResource"
import { McpSection, SitesSection, SkillsSection, WorkflowsSection } from "@/components/tools/sections"
import { DataView, PageTitle } from "@/components/ui"
import { useI18n } from "@/i18n"

/**
 * More → Tools (AD-40 rule 1): skills, workflows, sites and MCP servers, every control the router
 * line it names. A held or proposed change shows the confirmation card under the section; nothing
 * here widens what John reaches without the owner's code.
 */
export function ToolsScreen({ back }: { back: ReactNode }) {
  const { t } = useI18n()
  const memory = useResource<Memory>("/memory")
  return (
    <>
      {back}
      <PageTitle>{t("toolsTitle")}</PageTitle>
      <DataView resource={memory}>{(data) => <SkillsSection skills={data.skills} learning={data.learning} />}</DataView>
      <WorkflowsSection />
      <SitesSection />
      <McpSection />
    </>
  )
}
