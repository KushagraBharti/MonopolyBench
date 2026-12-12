/** Defaults belong in the components CSS layer. Utilities override them without runtime class parsing. */
export function cn(...classes: (string | false | null | undefined)[]) {
  return classes.filter(Boolean).join(' ')
}
