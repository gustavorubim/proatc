import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import type { Datalink } from '../../shared/protocol'
import { DatalinkAircraft } from './Settings'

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
    expect(page({ toliss: 'on', secure: true })).toContain('secure connection')
  })
})
