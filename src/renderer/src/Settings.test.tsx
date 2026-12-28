import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import type { Datalink } from '../../shared/protocol'
import { DatalinkAircraft, LayoutChoice, NumbersChoice } from './Settings'

const datalink: Datalink = {
  on: true,
  secure: false,
  zibo: 'off',
  toliss: 'off',
  codes: ['KZJX', 'KTPA'],
  unit: '',
  heard: false
}

const page = (over: Partial<Datalink> = {}) =>
  renderToStaticMarkup(<DatalinkAircraft datalink={{ ...datalink, ...over }} send={() => undefined} />)

describe('the datalink in the settings', () => {
  it('says which code to log on to, then that the aircraft is logged on', () => {
    expect(page()).toContain('log on to KZJX or KTPA')
    expect(page({ unit: 'KZJX' })).toContain('Logged on to KZJX')
    expect(page({ codes: [] })).toContain('Start a flight')
  })

  it('offers to connect each aircraft, or to disconnect it', () => {
    expect(page().match(/>Connect</g)).toHaveLength(2)
    expect(page({ zibo: 'on', toliss: 'on' }).match(/>Disconnect</g)).toHaveLength(2)
    expect(page({ zibo: 'no_xppython3', toliss: 'unavailable' }).match(/disabled/g)).toHaveLength(2)
  })

  it('can still disconnect the aircraft while the datalink is off', () => {
    const off = page({ on: false, toliss: 'on' })
    expect(off).toContain('>Disconnect<')
    expect(off).not.toContain('log on to')
  })

  it('says when the ToLiss cannot be answered', () => {
    expect(page({ toliss: 'on', secure: true })).toContain('could not be answered: connect again')
  })

  it('offers to connect again a ToLiss connected by an older Pro ATC, or to disconnect it', () => {
    const old = page({ toliss: 'old' })
    expect(old).toContain('connect again to add the certificate')
    expect(old).toContain('>Disconnect<')
    expect(old.match(/>Connect</g)).toHaveLength(2)
  })
})

describe('the layout in the settings', () => {
  it('marks the one in use and says what it is', () => {
    const panels = renderToStaticMarkup(<LayoutChoice layout="panels" onLayout={() => undefined} />)
    expect(panels).toMatch(/aria-checked="true"[^>]*>Panels</)
    expect(panels).toMatch(/aria-checked="false"[^>]*>Flight strip</)
    expect(panels).toContain('panels on the left')
    const strip = renderToStaticMarkup(<LayoutChoice layout="strip" onLayout={() => undefined} />)
    expect(strip).toMatch(/aria-checked="true"[^>]*>Flight strip</)
    expect(strip).toContain('strip across the top')
  })
})

describe('how the numbers of a call are written, in the settings', () => {
  it('marks the one in use and shows what it looks like', () => {
    const words = renderToStaticMarkup(<NumbersChoice numbers="words" onNumbers={() => undefined} />)
    expect(words).toMatch(/aria-checked="true"[^>]*>Words</)
    expect(words).toContain('one one niner decimal one')
    const figures = renderToStaticMarkup(<NumbersChoice numbers="figures" onNumbers={() => undefined} />)
    expect(figures).toMatch(/aria-checked="true"[^>]*>Figures</)
    expect(figures).toContain('119.1')
  })
})
