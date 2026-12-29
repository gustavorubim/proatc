// Radio calls as they are written on the screen: in the words that are said, or with their numbers in figures, so
// that "contact Tower one one niner decimal one" can be read as "contact Tower 119.1". Only what is shown: the voice,
// the text a button sends, the readback and the flight's log keep the words. Made here and not by the engine, because
// it is a choice of the screen it is read on.
//
// A number is written only when what it means is certain. Anything else stays as it was said: a wrong figure is worse
// than a long one. tests/figures.json holds the forms the engine says; a test on each side keeps the two together.

import { useSyncExternalStore } from 'react'

export type Numbers = 'words' | 'figures'

export const NUMBERS: { id: Numbers; label: string }[] = [
  { id: 'words', label: 'Words' },
  { id: 'figures', label: 'Figures' }
]

const DIGITS = ['zero', 'one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'niner']
const FIGURE: Record<string, string> = {
  ...Object.fromEntries(DIGITS.map((word, value) => [word, String(value)])),
  nine: '9'
}
const DIGIT = `(?:${Object.keys(FIGURE).join('|')})`
const SIGN: Record<string, string> = { thousand: 't', hundred: 'h', decimal: '.', point: '.' }
const SIDE: Record<string, string> = { left: 'L', right: 'R', center: 'C', centre: 'C' }

/** "one niner left", where the side is the runway's and not where to turn: "runway one niner left turn approved". */
const RUNWAY = `${DIGIT}(?: ${DIGIT})?(?: (?:left|right|cent(?:er|re))(?! (?:turn|downwind|base|traffic|pattern|circuit|closed|hand|onto|on|at|via)\\b))?\\b(?! ${DIGIT}\\b)`
const RUNWAYS = new RegExp(`\\b(runways? )(${RUNWAY}(?:(?:, | and |, and | or )${RUNWAY})*)`, 'gi')
const ONE_RUNWAY = new RegExp(RUNWAY, 'gi')

const RUN = new RegExp(
  `\\b(?:${DIGIT}|thousand|hundred|decimal|point)(?: (?:${DIGIT}|thousand|hundred|decimal|point))*\\b`,
  'gi'
)

/** What makes one digit alone a number and not a word: "one mile", but not "the one ahead" or "number one". */
const LETTERS =
  'Alfa|Bravo|Charlie|Delta|Echo|Foxtrot|Golf|Hotel|India|Juliett|Kilo|Lima|Mike|November|Oscar|Papa|Quebec|Romeo|Sierra|Tango|Uniform|Victor|Whiskey|X-ray|Yankee|Zulu'
const BEFORE_ONE = new RegExp(
  `(?:\\b(?:${LETTERS}|Link|cargo|stand|gate|spot|bay|ramp|apron|hangar|terminal|squawk|heading|minus|visibility|temperature|dewpoint|gust|gusting|variable at|(?:${DIGIT}|\\d) at)|\\d) $`,
  'i'
)
const AFTER_ONE = new RegExp(
  `^ (?:${LETTERS}|miles?|knots|degrees|feet|minutes?|hectopascals|kilomet(?:er|re)s|departure|arrival|o'clock)\\b`,
  'i'
)

const read = (words: string[]): string => words.map((word) => FIGURE[word.toLowerCase()] ?? '').join('')
const isDigit = (word: string): boolean => word.toLowerCase() in FIGURE

function runway(said: string): string {
  const words = said.split(' ')
  return read(words) + (SIDE[words.at(-1)?.toLowerCase() ?? ''] ?? '')
}

/** The figures of one number, or null when the words are not one: "six thousand one zero". */
function figures(words: string[], before: string, after: string): string | null {
  // One sign for each word: "one two thousand five hundred" is ##t#h, "one one niner decimal one" is ###.#
  const shape = words.map((word) => (isDigit(word) ? '#' : (SIGN[word.toLowerCase()] ?? '?'))).join('')
  if (/^#{1,3}\.#{1,3}$/.test(shape)) {
    const at = words.findIndex((word) => !isDigit(word))
    return `${read(words.slice(0, at))}.${read(words.slice(at + 1))}`
  }
  if (/^(#{1,2}t)?(#h)?$/.test(shape) && !/^zero/i.test(words[0] ?? '')) {
    const at = words.findIndex((word) => word.toLowerCase() === 'thousand')
    const thousands = at > 0 ? Number(read(words.slice(0, at))) * 1000 : 0
    const hundreds = shape.endsWith('h') ? Number(read(words.slice(-2))) * 100 : 0
    return (thousands + hundreds).toLocaleString('en-US')
  }
  if (!/^#+$/.test(shape)) return null
  const digits = read(words)
  if (/\bflight level $/i.test(before)) return null
  if (digits.length === 1) return BEFORE_ONE.test(before) || AFTER_ONE.test(after) ? digits : null
  if (/\baltimeter $/i.test(before) && /^[23]\d{3}$/.test(digits)) return `${digits.slice(0, 2)}.${digits.slice(2)}`
  // Longer than any number said in one breath (a callsign's or a code's): two numbers one after the other.
  return digits.length <= 5 ? digits : null
}

/** A call with its numbers in figures: 'descend and maintain one two thousand' -> 'descend and maintain 12,000'. */
export function inFigures(said: string): string {
  return said
    .replace(/\b[A-Z](?: [A-Z]){2,}\b/g, (letters) => letters.replace(/ /g, '')) // I L S, Q N H, V F R
    .replace(RUNWAYS, (_, word: string, names: string) => word + names.replace(ONE_RUNWAY, runway))
    .replace(
      new RegExp(`\\bflight level (${DIGIT} ${DIGIT}(?: ${DIGIT})?)\\b(?! ${DIGIT}\\b)`, 'gi'),
      (_, level: string) => `FL${read(level.split(' '))}`
    )
    .replace(RUN, (found, at: number, whole: string) => {
      const words = found.split(' ')
      // "holding point one two", "to the point": a point only between digits belongs to a number.
      let start = 0
      while (start < words.length && !isDigit(words[start] ?? '')) start++
      let end = words.length
      while (end > start && /^(?:decimal|point)$/i.test(words[end - 1] ?? '')) end--
      if (start === end) return found
      const lead = words
        .slice(0, start)
        .map((word) => `${word} `)
        .join('')
      const trail = words
        .slice(end)
        .map((word) => ` ${word}`)
        .join('')
      const before = whole.slice(0, at) + lead
      const after = trail + whole.slice(at + found.length)
      const name = /^[A-Z]/.test(words[start] ?? '') && /[\w,] $/.test(before) // a name's own word: "Three Rivers"
      if (name || /[-'’\w]$/.test(before) || /^[-'’]/.test(after)) {
        return found
      }
      const number = figures(words.slice(start, end), before, after)
      return number === null ? found : lead + number + trail
    })
}

export const shownAs = (numbers: Numbers, said: string): string => (numbers === 'figures' ? inFigures(said) : said)

const NUMBERS_KEY = 'proatc-numbers'
const CHANGED = 'proatc-numbers-changed'

export function savedNumbers(): Numbers {
  try {
    return localStorage.getItem(NUMBERS_KEY) === 'figures' ? 'figures' : 'words'
  } catch {
    return 'words'
  }
}

export function rememberNumbers(numbers: Numbers): void {
  try {
    localStorage.setItem(NUMBERS_KEY, numbers)
  } catch {
    // Without storage there is nothing to keep it in: the words stay.
  }
  window.dispatchEvent(new Event(CHANGED))
}

/** 'storage' is another window's change: the settings are in the full window, and the radio bar follows them. */
function onChange(tell: () => void): () => void {
  window.addEventListener('storage', tell)
  window.addEventListener(CHANGED, tell)
  return () => {
    window.removeEventListener('storage', tell)
    window.removeEventListener(CHANGED, tell)
  }
}

export const useNumbers = (): Numbers => useSyncExternalStore(onChange, savedNumbers, () => 'words')
