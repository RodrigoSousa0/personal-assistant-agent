import { Square, Volume2 } from "lucide-react"
import { useEffect, useState } from "react"
import { useI18n, type T } from "@/i18n"

/** At most this many titles are spoken: it is a glance, not the whole list. */
export const MAX_SPOKEN = 10

/**
 * What is read: the greeting, how many things need the owner, and the titles already on screen.
 * Built from the screen's own text and the string tables, so it is in the app's language.
 */
export function spokenToday(t: T, greeting: string, needs: number, titles: string[]): string {
  const count = needs === 0 ? t("speakNone") : needs === 1 ? t("speakOne") : t("speakMany", { n: needs })
  const shown = [...new Set(titles)].slice(0, MAX_SPOKEN)
  return [greeting + ".", count, ...(shown.length > 0 ? [t("speakDue"), ...shown.map((title) => title + ".")] : [])].join(" ")
}

/** Reads Today aloud with the device's own voice (nothing is sent anywhere). Not drawn where the
 * browser has no speech synthesis. */
export function ReadAloud(props: { text: string }) {
  const { t, language } = useI18n()
  const [speaking, setSpeaking] = useState(false)
  const supported = typeof window !== "undefined" && "speechSynthesis" in window && typeof SpeechSynthesisUtterance !== "undefined"
  useEffect(
    () => () => {
      if (supported) window.speechSynthesis?.cancel() // gone only when a test removed it
    },
    [supported],
  )
  if (!supported) return null

  const toggle = () => {
    window.speechSynthesis.cancel()
    if (speaking) {
      setSpeaking(false)
      return
    }
    const utterance = new SpeechSynthesisUtterance(props.text)
    utterance.lang = language === "pt" ? "pt-PT" : "en"
    utterance.onend = () => setSpeaking(false)
    utterance.onerror = () => setSpeaking(false)
    setSpeaking(true)
    window.speechSynthesis.speak(utterance)
  }
  const Icon = speaking ? Square : Volume2
  return (
    <button type="button" className="hy-btn hy-btn--ghost hy-btn--sm min-h-12 md:min-h-8" onClick={toggle}>
      <Icon aria-hidden="true" />
      {speaking ? t("stopReading") : t("readAloud")}
    </button>
  )
}
