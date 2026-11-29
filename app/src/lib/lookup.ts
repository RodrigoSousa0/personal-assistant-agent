/**
 * A table lookup for a key the server wrote. Only the table's own keys count, so a server string
 * such as "constructor" or "__proto__" finds nothing instead of a function from the prototype.
 */
export function lookup<T>(table: Readonly<Record<string, T>>, key: string | null | undefined): T | undefined {
  return typeof key === "string" && Object.hasOwn(table, key) ? table[key] : undefined
}
