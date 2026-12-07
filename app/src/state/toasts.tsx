import { X } from "lucide-react"
import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from "react"
import { Tip } from "@/components/ui"
import { useI18n } from "@/i18n"

export interface ToastInput {
  /** Rendered as a text node: replies from John and from the router are never markup. */
  text: string
  tone?: "default" | "danger"
  action?: { label: string; href?: string; onClick?: () => void }
}

interface ToastValue {
  push: (toast: ToastInput) => void
}

const Context = createContext<ToastValue>({ push: () => undefined })

const SHOW_MS = 7000

/** One toast at a time, announced politely, gone after a few seconds or when dismissed. */
export function ToastProvider({ children }: { children: ReactNode }) {
  const { t } = useI18n()
  const [toast, setToast] = useState<(ToastInput & { id: number }) | null>(null)
  const counter = useRef(0)
  const timer = useRef<number | undefined>(undefined)

  const dismiss = useCallback(() => {
    window.clearTimeout(timer.current)
    setToast(null)
  }, [])

  const push = useCallback((input: ToastInput) => {
    window.clearTimeout(timer.current)
    counter.current += 1
    setToast({ ...input, id: counter.current })
    timer.current = window.setTimeout(() => setToast(null), SHOW_MS)
  }, [])

  useEffect(() => () => window.clearTimeout(timer.current), [])

  const value = useMemo(() => ({ push }), [push])
  return (
    <Context.Provider value={value}>
      {children}
      <div className="hy-toasts max-sm:right-3 max-sm:bottom-24 max-sm:left-3" aria-live="polite">
        {toast ? (
          <div
            key={toast.id}
            role="status"
            className={`hy-glass hy-glass--card hy-toast${toast.tone === "danger" ? " hy-toast--danger" : ""}`}
          >
            <div className="hy-toast__body">
              <p className="hy-toast__title break-words">{toast.text}</p>
              {toast.action?.href ? (
                <a href={toast.action.href} className="hy-secondary inline-flex min-h-11 w-fit items-center text-ink underline underline-offset-4 lg:min-h-0" onClick={dismiss}>
                  {toast.action.label}
                </a>
              ) : toast.action ? (
                <button
                  type="button"
                  className="hy-secondary inline-flex min-h-11 w-fit items-center text-ink underline underline-offset-4 lg:min-h-0"
                  onClick={() => {
                    dismiss()
                    toast.action?.onClick?.()
                  }}
                >
                  {toast.action.label}
                </button>
              ) : null}
            </div>
            <Tip label={t("dismissToast")} align="end" side="top">
              <button
                type="button"
                className="hy-btn hy-btn--ghost hy-btn--icon hy-btn--sm size-11 shrink-0 lg:size-8"
                onClick={dismiss}
                aria-label={t("dismissToast")}
              >
                <X aria-hidden="true" />
              </button>
            </Tip>
          </div>
        ) : null}
      </div>
    </Context.Provider>
  )
}

export function useToasts(): ToastValue {
  return useContext(Context)
}
