import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { describe, expect, it } from 'vitest'

const css = readFileSync(join('src', 'renderer', 'src', 'styles.css'), 'utf8').replace(/\r\n/g, '\n')

const colour = (name: string): number[] => {
  const hex = new RegExp(`--${name}: #([0-9a-f]{6})`).exec(css)?.[1] ?? ''
  return [0, 2, 4].map((at) => parseInt(hex.slice(at, at + 2), 16))
}

/** Relative luminance and contrast as WCAG 2 defines them. */
const light = (rgb: number[]): number => {
  const [r = 0, g = 0, b = 0] = rgb.map((value) => {
    const part = value / 255
    return part <= 0.04045 ? part / 12.92 : ((part + 0.055) / 1.055) ** 2.4
  })
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}
const contrast = (one: number[], other: number[]): number => {
  const [low = 0, high = 0] = [light(one), light(other)].sort((a, b) => a - b)
  return (high + 0.05) / (low + 0.05)
}

/** The width of a scroll bar in the rule that follows `head`. */
const width = (head: string): number => Number(css.split(head)[1]?.match(/--scrollbar: (\d+)px/)?.[1])

// A user with a 13" touchscreen could neither see the bars nor take hold of them: 10 px, dark gray on black.
describe('scroll bars', () => {
  it.each(['bg', 'panel', 'panel-2'])('stand out from the background: %s', (background) => {
    // The track lightens what is under it by 5%.
    const track = colour(background).map((value) => value + (255 - value) * 0.05)
    expect(contrast(colour('scroll-thumb'), track)).toBeGreaterThanOrEqual(3)
  })

  it('can be taken hold of, and more easily on a touchscreen', () => {
    expect(width('found: 3:1')).toBeGreaterThanOrEqual(14)
    expect(width('@media (any-pointer: coarse) {')).toBeGreaterThanOrEqual(20)
    expect(css).toMatch(/::-webkit-scrollbar-thumb \{\n\s+min-width: 48px;\n\s+min-height: 48px;/)
  })

  it('are as thick lying down as standing up', () => {
    expect(css).toMatch(/::-webkit-scrollbar \{\n\s+width: var\(--scrollbar\);\n\s+height: var\(--scrollbar\);/)
  })
})

// The real ATIS was opened from the airport's card, and the map, which comes later in the page, lay over it (0.66.0).
describe('a window over the page', () => {
  it('is in front of everything else in it', () => {
    const inFront = Number(/\.scrim \{[^}]*z-index: (\d+)/.exec(css)?.[1])
    const others = [...css.replace(/\.scrim \{[^}]*\}/, '').matchAll(/z-index: (-?\d+)/g)].map((found) =>
      Number(found[1])
    )
    expect(others.length).toBeGreaterThan(0)
    expect(inFront).toBeGreaterThan(Math.max(...others))
  })
})
