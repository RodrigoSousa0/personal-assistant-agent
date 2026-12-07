import { clsx, type ClassValue } from "clsx"
import { twMerge } from "tailwind-merge"

/** shadcn's class joiner, which BigBrainUI (KokonutUI) components import: a later class wins a conflict. */
export function cn(...inputs: ClassValue[]): string {
  return twMerge(clsx(inputs))
}
