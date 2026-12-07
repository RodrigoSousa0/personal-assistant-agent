import { useState } from "react"
import type { PreviewPart } from "@/api/types"
import { useI18n, type Key } from "@/i18n"
import { lookup } from "@/lib/lookup"

const FOLD_AT = 240

const originKeys: Record<string, Key> = {
  third_party: "originThirdParty",
  model: "originModel",
  owner: "originOwner",
}

// Words from someone else carry the caution colour on their rule; John's and the owner's are quiet.
// The rule is the cue for the eye; the origin is always written on a line under the words as well.
const ruleOf: Record<string, string> = {
  third_party: "border-warning",
  model: "border-info",
  owner: "border-[var(--line-strong)]",
}

function Quoted({ part }: { part: PreviewPart }) {
  const { t } = useI18n()
  const [full, setFull] = useState(false)
  const long = part.text.length > FOLD_AT
  const shown = long && !full ? `${part.text.slice(0, FOLD_AT)}…` : part.text
  // An origin the app does not know (or none) is said to be unknown, never left unlabeled.
  const origin = lookup(originKeys, part.origin) ?? "originUnknown"
  const rule = lookup(ruleOf, part.origin) ?? "border-warning"
  return (
    <span
      data-part="quoted"
      data-origin={part.origin ?? "unknown"}
      className={`mx-0.5 inline-block max-w-full rounded-r-md border-l-2 bg-[var(--glass-control-hover)] px-2 py-1 align-baseline break-words whitespace-pre-wrap ${rule}`}
    >
      <bdi className="font-medium">{shown}</bdi>
      <span className="hy-meta block">{t(origin)}</span>
      {part.altered ? <span className="hy-meta block text-warning">{t("partAltered")}</span> : null}
      {long ? (
        <button
          type="button"
          className="hy-meta mt-1 block min-h-11 underline underline-offset-4 lg:min-h-0"
          aria-expanded={full}
          onClick={() => setFull(!full)}
        >
          {full ? t("showLess") : t("showFull")}
        </button>
      ) : null}
    </span>
  )
}

/**
 * A card's preview: the parts the server wrote, in order, at reading size, because this is what the
 * owner decides on. Fixed parts are the app's own words; a quoted part came from somewhere else, so
 * it is set apart with where it came from. The server never cuts a quoted part, so a long one is
 * folded here and always offers "Show full". Text nodes only.
 */
export function PreviewParts({ parts, id }: { parts: PreviewPart[]; id?: string }) {
  const { t } = useI18n()
  return (
    <p id={id} className="text-base leading-relaxed break-words text-ink" data-testid="preview">
      {parts.map((part, index) =>
        part.t === "quoted" ? (
          <Quoted key={index} part={part} />
        ) : (
          <span key={index} className="whitespace-pre-wrap">
            <bdi>{part.text}</bdi>
            {part.altered ? <span className="hy-meta text-warning"> {t("partAltered")}</span> : null}
          </span>
        ),
      )}
    </p>
  )
}
