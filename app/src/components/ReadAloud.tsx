import { Volume2, VolumeX } from "lucide-react"
import { useEffect, useState } from "react"
import { useI18n, type Language, type T } from "@/i18n"
import { useApp } from "@/lib/app-context"
import { greetingKey, localHour } from "@/lib/dayTime"
import { failingSources, needsYou, nextExpiry, taskFor } from "@/lib/today"
import { useNow } from "@/lib/useNow"
import { Tip } from "./ui"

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

const supportsSpeech = () => typeof window !== "undefined" && "speechSynthesis" in window && typeof SpeechSynthesisUtterance !== "undefined"

/** An on-device voice for the language, or null. A network voice would send the text away, so it
 * is never used. Voices load late: the list is read again on `voiceschanged`. */
function useLocalVoice(language: Language): SpeechSynthesisVoice | null {
  const [voice, setVoice] = useState<SpeechSynthesisVoice | null>(null)
  useEffect(() => {
    if (!supportsSpeech()) return
    const synth = window.speechSynthesis
    const pick = () =>
      setVoice(synth.getVoices?.().find((v) => v.localService && v.lang.toLowerCase().startsWith(language)) ?? null)
    pick()
    synth.addEventListener?.("voiceschanged", pick)
    return () => synth.removeEventListener?.("voiceschanged", pick)
  }, [language])
  return voice
}

/** Reads Today aloud with a voice on this device (nothing is sent anywhere). Not drawn where the
 * browser has no speech synthesis or no on-device voice for the language. */
export function ReadAloud(props: { text: string; square: string }) {
  const { t, language } = useI18n()
  const [speaking, setSpeaking] = useState(false)
  const voice = useLocalVoice(language)
  useEffect(
    () => () => {
      if (supportsSpeech()) window.speechSynthesis?.cancel() // gone only when a test removed it
    },
    [],
  )
  if (!supportsSpeech() || voice === null) return null

  const toggle = () => {
    window.speechSynthesis.cancel()
    if (speaking) {
      setSpeaking(false)
      return
    }
    const utterance = new SpeechSynthesisUtterance(props.text)
    utterance.voice = voice
    utterance.lang = voice.lang
    utterance.onend = () => setSpeaking(false)
    utterance.onerror = () => setSpeaking(false)
    setSpeaking(true)
    window.speechSynthesis.speak(utterance)
  }
  const label = speaking ? t("stopReading") : t("readAloud")
  // A header tool: an icon with its name as the accessible label and as a tooltip.
  return (
    <Tip label={label} align="end">
      <button type="button" className={`hy-btn hy-btn--ghost hy-btn--icon ${props.square}`} aria-label={label} onClick={toggle}>
        {speaking ? <VolumeX aria-hidden="true" /> : <Volume2 aria-hidden="true" />}
      </button>
    </Tip>
  )
}

/** Today read aloud from the header: the greeting, how many things need the owner, then the titles
 * of what needs them and of what is due today, the same lists the Today screen shows. */
export function TodayReadAloud({ square }: { square: string }) {
  const { t, zone } = useI18n()
  const { today, tasks, inbox, sources, confirmations } = useApp()
  const now = useNow(15_000, nextExpiry(inbox.data)).getTime()
  const needs = needsYou(inbox.data, tasks.data, confirmations.data, failingSources(sources.data, today.data), now)
  const due = today.data?.sections.find((s) => s.kind === "due_today")?.items ?? []
  const titles = [
    ...needs.flatMap((n) => (n.kind === "approval" ? [n.approval.preview] : n.kind === "proposal" ? [n.task.title] : [])),
    ...due.map((item) => taskFor(tasks.data, item)?.title ?? item.text),
  ].filter((title): title is string => title !== null && title !== "")
  if (today.data === null) return null
  return <ReadAloud square={square} text={spokenToday(t, t(greetingKey(localHour(new Date(now), zone))), needs.length, titles)} />
}
