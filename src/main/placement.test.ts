import { describe, expect, it } from 'vitest'
import { type Area, BAR_HEIGHT, BAR_MIN_WIDTH, BAR_WIDTH, barPlace, readKept, withHeight, withSide } from './placement'

const MAIN: Area = { x: 0, y: 0, width: 1920, height: 1040 }
const SECOND: Area = { x: 1920, y: 0, width: 1280, height: 984 }
const near = (bar: Area): Area => (bar.x >= SECOND.x ? SECOND : MAIN)

describe('what is kept of the windows', () => {
  it('is the full window when nothing was kept, or it cannot be read', () => {
    for (const text of ['', 'null', '{', '[]', '{"view":"other"}']) expect(readKept(text)).toEqual({ view: 'full' })
  })

  it('is the window shown last and where the bar was', () => {
    const bar = { x: 10, y: 20, width: 600, height: 90 }
    expect(readKept(JSON.stringify({ view: 'bar', bar }))).toEqual({ view: 'bar', bar })
    expect(readKept('{"view":"bar","bar":{"x":1,"y":null}}')).toEqual({ view: 'bar' })
  })
})

describe('where the bar goes', () => {
  it('opens at the top of the main screen, in the middle', () => {
    expect(barPlace(undefined, near, MAIN)).toEqual({ x: 560, y: 12, width: BAR_WIDTH, height: BAR_HEIGHT })
  })

  it('opens where it was, on the screen it was on', () => {
    const bar = { x: 2000, y: 300, width: 600, height: 90 }
    expect(barPlace(bar, near, MAIN)).toEqual(bar)
  })

  it('comes back onto a screen when the one it was on has gone', () => {
    expect(barPlace({ x: 2000, y: 1200, width: 600, height: 90 }, () => MAIN, MAIN)).toEqual({
      x: 1320,
      y: 950,
      width: 600,
      height: 90
    })
  })

  it('grows down at the top of the screen, and up at the bottom, where its buttons stay in place', () => {
    const top = withHeight({ x: 0, y: 12, width: 700, height: 100 }, 140, MAIN)
    expect(top).toMatchObject({ y: 12, height: 140 })
    const bottom = withHeight({ x: 0, y: 940, width: 700, height: 100 }, 140, MAIN)
    expect(bottom).toMatchObject({ y: 900, height: 140 })
  })
})

describe('the bar pulled by a side', () => {
  const bar = { x: 500, y: 12, width: 700, height: 100 }

  it('moves that side only', () => {
    expect(withSide(bar, 'right', 80, MAIN)).toEqual({ ...bar, width: 780 })
    expect(withSide(bar, 'right', -80, MAIN)).toEqual({ ...bar, width: 620 })
    expect(withSide(bar, 'left', -80, MAIN)).toEqual({ ...bar, x: 420, width: 780 })
    expect(withSide(bar, 'left', 80, MAIN)).toEqual({ ...bar, x: 580, width: 620 })
  })

  it('stops at the least width, with the other side where it was', () => {
    expect(withSide(bar, 'right', -900, MAIN)).toEqual({ ...bar, width: BAR_MIN_WIDTH })
    expect(withSide(bar, 'left', 900, MAIN)).toEqual({ ...bar, x: 1200 - BAR_MIN_WIDTH, width: BAR_MIN_WIDTH })
  })

  it('stops at the edge of the screen', () => {
    expect(withSide(bar, 'right', 5000, MAIN)).toEqual({ ...bar, width: 1420 })
    expect(withSide(bar, 'left', -5000, MAIN)).toEqual({ ...bar, x: 0, width: 1200 })
  })
})
