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

function Quoted({ part }: { part: PreviewPart }) {
  const { t } = useI18n()
  const [full, setFull] = useState(false)
  const long = part.text.length > FOLD_AT
  const shown = long && !full ? `${part.text.slice(0, FOLD_AT)}…` : part.text
  // An origin the app does not know (or none) is said to be unknown, never left unlabeled.
  const origin = lookup(originKeys, part.origin) ?? "originUnknown"
  return (
    <span
      data-part="quoted"
      data-origin={part.origin ?? "unknown"}
      className="mx-0.5 inline-block max-w-full rounded-md border border-line-strong bg-accent-soft px-2 py-1 align-baseline break-words whitespace-pre-wrap"
    >
      <span className="hy-meta block">{t(origin)}</span>
      <bdi>{shown}</bdi>
      {part.altered ? <span className="hy-meta block text-warning">{t("partAltered")}</span> : null}
      {long ? (
        <button
          type="button"
          className="hy-meta mt-1 block underline underline-offset-4"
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
 * A card's preview: the parts the server wrote, in order. Fixed parts are the app's own words;
 * a quoted part came from somewhere else, so it is boxed with where it came from. The server never
 * cuts a quoted part, so a long one is folded here and always offers "Show full". Text nodes only.
 */
export function PreviewParts({ parts }: { parts: PreviewPart[] }) {
  const { t } = useI18n()
  return (
    <p className="hy-secondary text-ink break-words" data-testid="preview">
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
