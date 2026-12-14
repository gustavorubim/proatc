// Where the radio bar goes on the screen, and what is kept of the windows between runs: worked out here, apart from
// the windows, so that it can be tested.

import type { Side, View } from '../shared/protocol'

export interface Area {
  x: number
  y: number
  width: number
  height: number
}

export interface Kept {
  view: View
  /** Where the bar was last, when it has been moved or widened. */
  bar?: Area
}

export const BAR_WIDTH = 800
export const BAR_MIN_WIDTH = 440
/** Before the bar has measured what it shows. */
export const BAR_HEIGHT = 104
const BAR_MIN_HEIGHT = 48
const BAR_MARGIN = 12

const isNumber = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value)

export function isView(value: unknown): value is View {
  return value === 'full' || value === 'bar'
}

export function isSide(value: unknown): value is Side {
  return value === 'left' || value === 'right'
}

/** What was kept, from the text of its file: the full window when there is none, or it cannot be read. */
export function readKept(text: string): Kept {
  try {
    const found = JSON.parse(text) as { view?: unknown; bar?: Partial<Area> } | null
    const bar = found?.bar
    const whole = bar && isNumber(bar.x) && isNumber(bar.y) && isNumber(bar.width) && isNumber(bar.height)
    return { view: isView(found?.view) ? found.view : 'full', ...(whole ? { bar: bar as Area } : {}) }
  } catch {
    return { view: 'full' }
  }
}

const clamp = (value: number, low: number, high: number): number => Math.max(low, Math.min(value, Math.max(low, high)))

/** The bar wholly inside a screen's work area, no wider or higher than it. */
function inside(bar: Area, area: Area): Area {
  const width = Math.round(clamp(bar.width, BAR_MIN_WIDTH, area.width))
  const height = Math.round(clamp(bar.height, BAR_MIN_HEIGHT, area.height))
  return {
    x: Math.round(clamp(bar.x, area.x, area.x + area.width - width)),
    y: Math.round(clamp(bar.y, area.y, area.y + area.height - height)),
    width,
    height
  }
}

/** Where the bar opens: where it was, on the screen nearest to that (one may have been unplugged since), or at the
 * top of the main screen, in the middle. */
export function barPlace(kept: Area | undefined, areaNear: (bar: Area) => Area, main: Area): Area {
  if (kept) return inside(kept, areaNear(kept))
  const x = main.x + (main.width - BAR_WIDTH) / 2
  return inside({ x, y: main.y + BAR_MARGIN, width: BAR_WIDTH, height: BAR_HEIGHT }, main)
}

/** The bar with a side pulled `by` pixels to the right (to the left when negative): the other side stays where it is,
 * and this one stops at the least width and at the edge of the screen. */
export function withSide(bar: Area, side: Side, by: number, area: Area): Area {
  if (side === 'right')
    return { ...bar, width: Math.round(clamp(bar.width + by, BAR_MIN_WIDTH, area.x + area.width - bar.x)) }
  const right = bar.x + bar.width
  const width = Math.round(clamp(bar.width - by, BAR_MIN_WIDTH, right - area.x))
  return { ...bar, x: right - width, width }
}

/** The bar with the height its contents need. It grows down from where it is; in the lower half of the screen it
 * grows up instead, so that its buttons stay where they are and nothing goes off the screen. */
export function withHeight(bar: Area, height: number, area: Area): Area {
  const low = bar.y + bar.height / 2 > area.y + area.height / 2
  return inside({ ...bar, y: low ? bar.y + bar.height - height : bar.y, height }, area)
}
