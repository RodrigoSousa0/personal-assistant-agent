import { Volume2 } from "lucide-react"
import { useEffect, useState } from "react"
import { useI18n, type Language, type T } from "@/i18n"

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
export function ReadAloud(props: { text: string }) {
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
  return (
    <button type="button" className="hy-btn hy-btn--sm min-h-12 md:min-h-8" onClick={toggle}>
      <Volume2 aria-hidden="true" />
      {speaking ? t("stopReading") : t("readAloud")}
    </button>
  )
}
