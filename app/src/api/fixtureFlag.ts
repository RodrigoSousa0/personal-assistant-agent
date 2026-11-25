/** True when the address asks for fixtures (`?fixtures`). Only honoured in a dev build. */
export function hasFixtureFlag(search: string): boolean {
  return new URLSearchParams(search).has("fixtures")
}
