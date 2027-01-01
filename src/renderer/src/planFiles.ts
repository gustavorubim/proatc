// The plan files of the sim's folder (src/proatc/planfile.py), in the order and the words the window shows them.

import type { PlanFile, PlanFiles } from '../../shared/protocol'

/** Where the plan of a flight comes from. SimBrief is the standard, and what is shown until another was used. */
export type PlanFrom = 'simbrief' | 'file' | 'hand'

const HALF_A_YEAR_MS = 183 * 24 * 3600 * 1000
const FROM_KEY = 'proatc-plan-from'

export function savedPlanFrom(): PlanFrom {
  try {
    const saved = localStorage.getItem(FROM_KEY)
    return saved === 'file' || saved === 'hand' ? saved : 'simbrief'
  } catch {
    return 'simbrief'
  }
}

export function rememberPlanFrom(from: PlanFrom): void {
  try {
    localStorage.setItem(FROM_KEY, from)
  } catch {
    // Without storage the next plan starts at SimBrief again.
  }
}

/** "today 14:32", "yesterday 09:05", "28 Dec", and with the year once it is half a year ago, from a Unix time. */
export function whenSaved(saved: number, now: Date = new Date()): string {
  const then = new Date(saved * 1000)
  const clock = `${String(then.getHours()).padStart(2, '0')}:${String(then.getMinutes()).padStart(2, '0')}`
  const dayBefore = new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1)
  if (then.toDateString() === now.toDateString()) return `today ${clock}`
  if (then.toDateString() === dayBefore.toDateString()) return `yesterday ${clock}`
  const day = then.toLocaleDateString('en-GB', { day: 'numeric', month: 'short' })
  return now.getTime() - then.getTime() < HALF_A_YEAR_MS ? day : `${day} ${then.getFullYear()}`
}

/** "AIRAC 2610, older than the sim's": the cycle a plan was made on, and how it stands to the sim's. */
export function planCycle(airac: string | undefined, sim: string | undefined): string {
  if (!airac) return ''
  if (!sim || sim === airac) return `AIRAC ${airac}`
  return `AIRAC ${airac}, ${Number(airac) < Number(sim) ? 'older' : 'newer'} than the sim’s`
}

/** The files that match what was typed, those leaving from where the aircraft is first. */
export function planGroups(files: PlanFiles | null, typed: string): { title: string; files: PlanFile[] }[] {
  const words = typed.toUpperCase().split(/\s+/).filter(Boolean)
  const found = (files?.files ?? []).filter((file) => {
    const said = `${file.origin ?? ''} ${file.destination ?? ''} ${file.name}`.toUpperCase()
    return words.every((word) => said.includes(word))
  })
  const here = found.filter((file) => file.here)
  const others = found.filter((file) => !file.here)
  return [
    { title: `From ${files?.at ?? 'here'}, where the aircraft is`, files: here },
    { title: here.length ? 'Other plans' : '', files: others }
  ].filter((group) => group.files.length)
}

/** The route between the departure and the arrival, which are shown on lines of their own. */
export function enRoute(file: PlanFile): string {
  const words = (file.route ?? '').split(' ').filter(Boolean)
  if (file.sid && words[0] === file.sid) words.shift()
  if (file.star && words.at(-1) === file.star) words.pop()
  return words.join(' ') || 'direct'
}
