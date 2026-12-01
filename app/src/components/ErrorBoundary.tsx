import { TriangleAlert } from "lucide-react"
import { Component, type ReactNode } from "react"
import { useI18n } from "@/i18n"

function Fallback({ inline }: { inline: boolean }) {
  const { t } = useI18n()
  const card = (
    <main role="alert" className="hy-glass hy-glass--card hy-empty w-full max-w-md">
      <span className="hy-empty__icon">
        <TriangleAlert aria-hidden="true" />
      </span>
      <h1 className="hy-title">{t("crashTitle")}</h1>
      <div className="hy-row">
        <button
          type="button"
          className="hy-btn hy-btn--primary min-h-12"
          onClick={() => window.location.reload()}
        >
          {t("reload")}
        </button>
      </div>
    </main>
  )
  // A screen's own boundary keeps the shell around it; the top one owns the whole page.
  return inline ? (
    <div className="grid place-items-center py-8">{card}</div>
  ) : (
    <div className="jc-empty-field grid min-h-dvh place-items-center bg-[var(--canvas)] p-4">
      {card}
    </div>
  )
}

/** The last line of defence: a calm screen, never the exception's own text. */
export class ErrorBoundary extends Component<
  { children: ReactNode; inline?: boolean },
  { failed: boolean }
> {
  state = { failed: false }

  static getDerivedStateFromError() {
    return { failed: true }
  }

  render() {
    return this.state.failed ? <Fallback inline={this.props.inline === true} /> : this.props.children
  }
}
