import { readdirSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
import { afterEach, describe, expect, it, vi } from 'vitest'
import { inFigures, rememberNumbers, savedNumbers, shownAs } from './figures'

const FORMS = JSON.parse(readFileSync(join('tests', 'figures.json'), 'utf8')) as {
  function: string
  said: string
  shown: string
}[]

describe('the numbers of a call in figures', () => {
  it.each(FORMS.map((form) => [form.said, form.shown]))('%s', (said, shown) => {
    expect(inFigures(said)).toBe(shown)
  })

  it.each([
    ['contact Approach one two niner point niner five', 'contact Approach 129.95'],
    [
      'Runways one niner left and one niner right in use. Altimeter two niner niner two.',
      'Runways 19L and 19R in use. Altimeter 29.92.'
    ],
    ['cleared I L S approach runway eight right', 'cleared ILS approach runway 8R'],
    ['runway two seven left turn approved', 'runway 27 left turn approved'],
    ['Bngos four departure, traffic two o’clock', 'Bngos 4 departure, traffic two o’clock'],
    ["traffic, two o'clock, five miles", "traffic, 2 o'clock, 5 miles"],
    ['taxi to holding point one two via Alfa', 'taxi to holding point 12 via Alfa'],
    ['taxi to ramp four via Alfa', 'taxi to ramp 4 via Alfa'],
    ['taxi to the F B O via Bravo two', 'taxi to the FBO via Bravo 2'],
    ['Broken two thousand five hundred, visibility one zero.', 'Broken 2,500, visibility 10.']
  ])('%s', (said, shown) => {
    expect(inFigures(said)).toBe(shown)
  })

  it.each([
    'number two, continue approach',
    'say again all after one of those',
    'there is one more ahead, follow the other one',
    'direct Three Rivers, then as filed',
    'a one-way taxiway, hold at the point',
    // Two numbers with nothing between them: which is which cannot be told.
    'maintain six thousand one zero',
    'flight level three three zero one zero',
    'one two three four five six',
    'three four five thousand'
  ])('are left in words when it is not certain what they are: %s', (said) => {
    expect(inFigures(said)).toBe(said)
  })

  it('leaves none in words in the recorded flights of the engine, but a place in the sequence', () => {
    const calls = readdirSync(join('tests', 'golden')).flatMap((name) =>
      readFileSync(join('tests', 'golden', name), 'utf8')
        .split('\n')
        .flatMap((line) => line.match(/^\s+ATC\*?\s+(.*)/)?.[1] ?? [])
    )
    expect(calls.length).toBeGreaterThan(50)
    const words = /(?:\w+ )?\b(?:zero|one|two|three|four|five|six|seven|eight|niner|thousand|hundred|decimal)\b/gi
    const left = calls.flatMap((call) => inFigures(call).match(words) ?? [])
    expect(left.filter((found) => !/^number /i.test(found))).toEqual([])
  })

  it('changes nothing that is in figures already', () => {
    const typed = 'Contact 118.505, FL240, runway 27R, squawk 0400, 12,000 feet at 14:33'
    expect(inFigures(typed)).toBe(typed)
    for (const form of FORMS) expect(inFigures(form.shown)).toBe(form.shown)
  })
})

describe('the choice of words or figures', () => {
  afterEach(() => vi.unstubAllGlobals())

  it('is words until figures are chosen, and where nothing can be kept', () => {
    expect(savedNumbers()).toBe('words')
    expect(shownAs('words', 'heading zero niner zero')).toBe('heading zero niner zero')
    expect(shownAs('figures', 'heading zero niner zero')).toBe('heading 090')
  })

  it('is kept, and told to what is on the screen', () => {
    const kept = new Map<string, string>()
    const told = vi.fn()
    vi.stubGlobal('localStorage', {
      getItem: (key: string) => kept.get(key) ?? null,
      setItem: (key: string, value: string) => kept.set(key, value)
    })
    vi.stubGlobal('window', { dispatchEvent: told })
    rememberNumbers('figures')
    expect(savedNumbers()).toBe('figures')
    expect(told).toHaveBeenCalledOnce()
    rememberNumbers('words')
    expect(savedNumbers()).toBe('words')
  })
})
