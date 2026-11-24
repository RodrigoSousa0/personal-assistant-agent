import { TriangleAlert } from "lucide-react"
import { Component, type ReactNode } from "react"
import { useI18n } from "@/i18n"

function Fallback() {
  const { t } = useI18n()
  return (
    <div className="hy-backdrop grid min-h-dvh place-items-center bg-[url(/hyaline/backdrops/dusk-grid.svg)] bg-cover p-4 day:bg-[url(/hyaline/backdrops/day-grid.svg)]">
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
    </div>
  )
}

/** The last line of defence: a calm screen, never the exception's own text. */
export class ErrorBoundary extends Component<{ children: ReactNode }, { failed: boolean }> {
  state = { failed: false }

  static getDerivedStateFromError() {
    return { failed: true }
  }

  render() {
    return this.state.failed ? <Fallback /> : this.props.children
  }
}
