import { MessageCircle, Send } from "lucide-react"
import { PageTitle } from "@/components/ui"
import { useI18n } from "@/i18n"

/** The chat layout and composer; sending is switched off until APP-3 wires it to the chat turn. */
export function ChatScreen() {
  const { t } = useI18n()
  return (
    <>
      <PageTitle>{t("chatTitle")}</PageTitle>
      <section className="hy-glass hy-glass--card flex min-h-[60dvh] flex-col" aria-label={t("chatTitle")}>
        <header className="hy-cell border-b border-line px-4 py-3">
          <span className="hy-msg__mark" aria-hidden="true">
            <MessageCircle />
          </span>
          <div className="hy-grow">
            <p className="hy-label">{t("appName")}</p>
            <p className="hy-meta">{t("chatStatus")}</p>
          </div>
        </header>
        <div className="flex flex-1 flex-col justify-center gap-3 p-4">
          <p className="hy-secondary text-center">{t("chatEmpty")}</p>
          <p id="chat-disabled-note" className="hy-banner hy-banner--warning mx-auto max-w-lg" role="status">
            <span className="hy-banner__body">{t("chatDisabled")}</span>
          </p>
        </div>
        <div className="p-3">
          <div className="hy-glass hy-glass--2 hy-composer rounded-xl p-2">
            <div className="hy-composer__bar">
              <textarea
                aria-label={t("chatInput")}
                placeholder={t("chatPlaceholder")}
                rows={1}
                disabled
                aria-describedby="chat-disabled-note"
                className="min-h-12 flex-1"
              />
              <button type="button" className="hy-btn hy-btn--primary hy-btn--icon size-12" disabled aria-label={t("send")}>
                <Send aria-hidden="true" />
              </button>
            </div>
          </div>
        </div>
      </section>
    </>
  )
}
