import { createContext, useContext, useMemo, type ReactNode } from "react"
import { en, type Strings } from "./en"
import { pt } from "./pt"

export type Language = "en" | "pt"
export type Key = keyof Strings
export type T = (key: Key, params?: Record<string, string | number>) => string

const tables: Record<Language, Strings> = { en, pt }

export function makeT(language: Language): T {
  const table = tables[language]
  return (key, params) => {
    const text: string = table[key]
    if (!params) return text
    // One pass over the template: a value that itself contains "{other}" is never expanded again.
    return text.replace(/\{(\w+)\}/g, (whole, name: string) =>
      Object.hasOwn(params, name) ? String(params[name]) : whole,
    )
  }
}

interface I18n {
  language: Language
  t: T
  zone: string
}

const Context = createContext<I18n>({ language: "en", t: makeT("en"), zone: "Europe/Brussels" })

/** The chrome follows `/me.language` (English when null); server text is shown as it comes. */
export function I18nProvider(props: {
  language: Language | null | undefined
  zone: string | undefined
  children: ReactNode
}) {
  const language: Language = props.language === "pt" ? "pt" : "en"
  const zone = props.zone ?? "Europe/Brussels"
  const value = useMemo(() => ({ language, t: makeT(language), zone }), [language, zone])
  return <Context.Provider value={value}>{props.children}</Context.Provider>
}

export function useI18n(): I18n {
  return useContext(Context)
}
