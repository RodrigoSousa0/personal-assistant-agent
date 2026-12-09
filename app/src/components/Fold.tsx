import { ChevronRight, type LucideIcon } from "lucide-react"
import { useId, useState, type ReactNode } from "react"
import { readFolds, writeFolds } from "@/lib/theme"


/** Open or folded, remembered per section word across visits; every section starts open. */
export function useFold(name: string): [boolean, () => void] {
  const [open, setOpen] = useState(() => !readFolds().has(name))
  const toggle = () => {
    const closed = readFolds()
    if (open) closed.add(name)
    else closed.delete(name)
    writeFolds(closed)
    setOpen(!open)
  }
  return [open, toggle]
}

/**
 * A desktop panel whose heading folds it (the WAI-ARIA disclosure: a button inside the heading,
 * with `aria-expanded` and `aria-controls`). `forceOpen` holds it open with a plain heading, for a
 * search: a match inside a folded section would read as no match.
 */
export function FoldPanel(props: {
  name: string
  id: string
  title: string
  icon?: LucideIcon
  count?: number
  hint?: ReactNode
  forceOpen?: boolean
  /** The panel takes the focus after a Forget (Memory's notes). */
  forgetFocus?: boolean
  testId?: string
  children: ReactNode
}) {
  const [stored, toggle] = useFold(props.name)
  const open = props.forceOpen === true || stored
  const body = useId()
  const Icon = props.icon
  const label = (
    <>
      {Icon ? <Icon aria-hidden="true" className="jc-fold__icon" /> : null}
      <span className="min-w-0">{props.title}</span>
      {props.count === undefined ? null : <span className="john-count">{props.count}</span>}
    </>
  )
  return (
    <section
      className="hy-glass hy-glass--card john-panel"
      aria-labelledby={props.id}
      data-testid={props.testId}
      data-open={open ? "true" : "false"}
      tabIndex={props.forgetFocus ? -1 : undefined}
      data-forget-focus={props.forgetFocus ? "" : undefined}
    >
      <div className="jc-panel-head flex-wrap">
        <h2 className="hy-title john-section-title">
          {props.forceOpen ? (
            <span id={props.id} className="jc-fold">
              {label}
            </span>
          ) : (
            <button id={props.id} type="button" className="jc-fold" aria-expanded={open} aria-controls={open ? body : undefined} onClick={toggle}>
              <ChevronRight aria-hidden="true" className="jc-fold__chevron" data-open={open ? "true" : "false"} />
              {label}
            </button>
          )}
        </h2>
        {props.hint && open ? <p className="hy-meta">{props.hint}</p> : null}
      </div>
      {open ? (
        <div id={body} className="jc-fold__body">
          {props.children}
        </div>
      ) : null}
    </section>
  )
}
