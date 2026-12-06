import { Brain, Ellipsis, House, ListChecks, MessageCircle, PanelLeftClose, PanelLeftOpen, Plus, type LucideIcon } from "lucide-react"
import { motion, useReducedMotion } from "motion/react"
import { useState, type ReactNode } from "react"
import type { Task } from "@/api/types"
import { useI18n, type Key } from "@/i18n"
import { useApp } from "@/lib/app-context"
import { InspectorContext } from "@/lib/inspector"
import { useLayout, useWide } from "@/lib/layout"
import { materialise } from "@/lib/motion"
import { rowPhases } from "@/lib/phases"
import { hrefFor, navigate, useRoute, type Place } from "@/lib/route"
import { useChat } from "@/state/chat"
import { Header } from "./Header"
import { stateLabel } from "@/lib/labels"
import { FollowThrough, Tip } from "./ui"

const places: { place: Place; label: Key; icon: LucideIcon }[] = [
  { place: "today", label: "today", icon: House },
  { place: "chat", label: "chat", icon: MessageCircle },
  { place: "tasks", label: "tasks", icon: ListChecks },
  { place: "memory", label: "memory", icon: Brain },
  { place: "more", label: "more", icon: Ellipsis },
]

// Who acts first: the owner's suggestions and questions, then what is stuck, then the rest.
const order: Record<string, number> = { proposed: 0, waiting_user: 1, blocked: 2, active: 3, waiting_external: 4 }
const SIDE_TASKS = 7

/** The open tasks, like the sessions of an agent app: the ones that need the owner first. */
export function openTasks(tasks: Task[]): Task[] {
  return tasks
    .filter((task) => task.state in order)
    .sort((a, b) => (order[a.state] ?? 9) - (order[b.state] ?? 9) || (a.due ?? "9999").localeCompare(b.due ?? "9999"))
}

/**
 * One open task in the sidebar. The title is drawn from a data attribute and the link carries it,
 * with the state, as its accessible name: the sidebar is a second way to the same tasks, so the
 * document holds each title once and find-in-page lands on the task itself.
 */
function SideTask({ task, current }: { task: Task; current: boolean }) {
  const { t } = useI18n()
  const title = task.title ?? t("hidden")
  return (
    <a
      href={hrefFor("tasks", task.id)}
      className="jc-side-task"
      aria-current={current ? "true" : undefined}
      aria-label={`${title} · ${stateLabel(t, task.state)}`}
    >
      <span className="jc-side-task__title" data-title={title} dir="auto" aria-hidden="true" />
      <span className="flex items-center gap-2" aria-hidden="true">
        <FollowThrough on={rowPhases(task)} />
        <span className={`text-xs ${task.state === "proposed" || task.state === "waiting_user" ? "text-warning" : "text-ink-muted"}`}>
          {stateLabel(t, task.state)}
        </span>
      </span>
    </a>
  )
}

function Sidebar({ rail }: { rail: boolean }) {
  const { t } = useI18n()
  const route = useRoute()
  const { me, needs, tasks, setRail } = useApp()
  const chat = useChat()
  const attention = needs ?? 0
  const open = openTasks(tasks.data?.tasks ?? [])
  const running = me.data?.run_state === "running"
  const where = me.data?.provider === "anthropic" ? t("barClaude") : t("barLocal")
  const newAsk = () => {
    chat.requestFocus()
    navigate(hrefFor("chat"))
  }
  const toggle = (
    <Tip label={rail ? t("expandSidebar") : t("collapseSidebar")} side="right">
      <button
        type="button"
        className="hy-sidebar__item w-full bg-transparent"
        aria-label={rail ? t("expandSidebar") : t("collapseSidebar")}
        aria-expanded={!rail}
        onClick={() => setRail(!rail)}
      >
        {rail ? <PanelLeftOpen aria-hidden="true" /> : <PanelLeftClose aria-hidden="true" />}
        {rail ? null : <span>{t("collapseSidebar")}</span>}
      </button>
    </Tip>
  )

  return (
    <aside className="hy-sidebar jc-side" aria-label={t("appName")}>
      <div className={rail ? "grid place-items-center pt-1" : "jc-identity"}>
        <span className="john-mark" aria-hidden="true">
          J
        </span>
        {rail ? null : (
          <div className="min-w-0">
            <p className="text-sm font-semibold leading-tight" translate="no">
              {t("appName")}
            </p>
            <p className="jc-identity__line" data-testid="identity-line">
              <span className="jc-dot" data-tone={running ? undefined : "warning"} aria-hidden="true" />
              {running ? t("barRunning") : t("barStopped")} · {where}
            </p>
          </div>
        )}
      </div>

      {rail ? (
        <Tip label={t("newAskHint")} side="right">
          <button type="button" className="hy-btn hy-btn--icon size-10" aria-label={t("newAskHint")} onClick={newAsk}>
            <Plus aria-hidden="true" />
          </button>
        </Tip>
      ) : (
        <button type="button" className="hy-btn w-full justify-start" onClick={newAsk}>
          <Plus aria-hidden="true" />
          {t("newAskHint")}
        </button>
      )}

      <nav className="hy-sidebar__group" aria-label={t("main")}>
        {places.map(({ place, label, icon: Icon }) => {
          const link = (
            <a
              key={place}
              href={hrefFor(place)}
              className="hy-sidebar__item"
              aria-current={route.place === place ? "page" : undefined}
            >
              <Icon aria-hidden="true" />
              {rail ? <span className="sr-only">{t(label)}</span> : t(label)}
              {place === "today" && attention > 0 ? <span className="hy-sidebar__count">{attention}</span> : null}
            </a>
          )
          return rail ? (
            <Tip key={place} label={t(label)} side="right">
              {link}
            </Tip>
          ) : (
            link
          )
        })}
      </nav>

      {!rail && open.length > 0 ? (
        <nav className="hy-stack min-h-0 flex-1 gap-1.5" aria-label={t("openTasks")}>
          <p className="jc-side-label" aria-hidden="true">
            {t("openTasks")}
          </p>
          <div className="jc-side-tasks hy-stack gap-px">
            {open.slice(0, SIDE_TASKS).map((task) => (
              <SideTask key={task.id} task={task} current={route.place === "tasks" && route.sub === task.id} />
            ))}
          </div>
        </nav>
      ) : null}

      <div className="jc-side-foot w-full">{toggle}</div>
    </aside>
  )
}

// The places with a selection to show beside the list. The agents' activity lives under Advanced.
const detailed = new Set<Place>(["today", "tasks", "memory"])

/** The right pane (1280px and wider): the place's selected item, nothing else. */
function Inspector({ onTarget }: { onTarget: (node: HTMLElement | null) => void }) {
  const { t } = useI18n()
  return (
    <div className="jc-inspector" data-testid="inspector">
      <div className="jc-inspector__body" role="region" aria-label={t("inspectorDetails")} ref={onTarget} />
    </div>
  )
}

/**
 * The agent console. From 1024px: a sidebar (248px, or a 56px rail), the place in the centre, the
 * inspector from 1280px. Between 720 and 1023px a nav bar over a scrolling page;
 * under 720px the floating tab bar. One shell; the screens never know which one they are in, except
 * through the inspector slot.
 */
export function Shell({ children }: { children: ReactNode }) {
  const layout = useLayout()
  const wide = useWide()
  const route = useRoute()
  const reduced = useReducedMotion()
  const { t } = useI18n()
  const { rail, needs } = useApp()
  const attention = needs ?? 0
  const [target, setTarget] = useState<HTMLElement | null>(null)
  // A pushed screen (a More page, a task on a phone) has its own heading and a way back.
  const hideTitle = route.sub !== null && (route.place === "more" || (route.place === "tasks" && layout !== "desktop"))
  const chat = route.place === "chat"
  const desktop = layout === "desktop"
  const inspector = desktop && wide && detailed.has(route.place)

  const content = (
    <motion.main
      key={route.place}
      id="main"
      tabIndex={-1}
      className={`hy-stack min-w-0 gap-4 outline-none ${desktop ? "jc-main" : ""}${chat ? " john-chat-main" : ""}`}
      data-fill={desktop && chat ? "true" : undefined}
      {...materialise}
    >
      <Header place={route.place} hideTitle={hideTitle} />
      {children}
    </motion.main>
  )

  return (
    <div
      data-testid="shell"
      data-layout={layout}
      data-motion="user"
      data-reduced-motion={String(Boolean(reduced))}
      className="jc-shell min-h-dvh w-full max-w-full overflow-x-hidden text-ink"
    >
      <a href="#main" className="hy-btn sr-only focus:not-sr-only focus:fixed focus:top-2 focus:left-2 focus:z-50">
        {t("skipToContent")}
      </a>
      <InspectorContext.Provider value={{ enabled: inspector, target: inspector ? target : null }}>
        {desktop ? (
          <div className="jc-desk" data-wide={inspector ? "true" : undefined} data-rail={rail ? "true" : undefined}>
            <Sidebar rail={rail} />
            <div className="jc-center">{content}</div>
            {inspector ? <Inspector onTarget={setTarget} /> : null}
          </div>
        ) : (
          <div className={`jc-page px-4 pt-[max(0.75rem,env(safe-area-inset-top))] md:px-6 md:pt-[max(1rem,env(safe-area-inset-top))] ${layout === "phone" ? (chat ? "jc-clear-tabbar jc-clear-tabbar--chat" : "jc-clear-tabbar") : chat ? "pb-6" : "pb-32"}`}>
            {layout === "tablet" ? (
              <nav className="hy-glass hy-nav mb-5 w-fit max-w-full" aria-label={t("main")}>
                {places.map(({ place, label, icon: Icon }) => (
                  <a key={place} href={hrefFor(place)} className="hy-nav__item" aria-current={route.place === place ? "page" : undefined}>
                    <Icon aria-hidden="true" />
                    {t(label)}
                  </a>
                ))}
              </nav>
            ) : null}
            {content}
          </div>
        )}
      </InspectorContext.Provider>
      {layout === "phone" ? (
        <nav className="hy-tabbar fixed right-3 bottom-[max(12px,env(safe-area-inset-bottom))] left-3 z-30" aria-label={t("main")}>
          {places.map(({ place, label, icon: Icon }) => (
            <a key={place} href={hrefFor(place)} className="hy-tabbar__item min-h-12" aria-current={route.place === place ? "page" : undefined}>
              <Icon aria-hidden="true" />
              {t(label)}
              {place === "today" && attention > 0 ? <span className="jc-tab-count" data-testid="tab-count"><span className="sr-only">, </span>{attention}</span> : null}
            </a>
          ))}
        </nav>
      ) : null}
    </div>
  )
}
