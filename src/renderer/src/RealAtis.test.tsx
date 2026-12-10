import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import type { RealAtis } from '../../shared/protocol'
import { RealAtisDialog, RealAtisLine } from './RealAtis'

const TAMPA: RealAtis = {
  broadcasts: [
    {
      kind: 'Arrival ATIS',
      letter: 'D',
      time: '1414Z',
      special: true,
      weather: 'Wind 250° at 9 kt, visibility 10 miles, altimeter 29.96',
      notes: [
        'ILS approach runway 1L GPS approach runway 1R in use',
        'Turbojet arrivals expect runway 1L for noise abatement'
      ],
      text: 'TPA ARR INFO D 1414Z SPECIAL. 25009KT 10SM A2996. ILS APCH RY 1L GPS APCH RY 1R IN USE.',
      old: false
    },
    {
      kind: 'Departure ATIS',
      letter: 'Q',
      time: '1414Z',
      special: true,
      weather: 'Wind 250° at 9 kt',
      notes: ['Departing runway 1R, runway 1L'],
      text: 'TPA DEP INFO Q 1414Z SPECIAL. DEPG RY 1R, RY 1L.',
      old: false
    }
  ],
  used: true,
  landing: [
    { runway: '1L', approach: 'ILS' },
    { runway: '1R', approach: 'RNAV (GPS)' }
  ],
  departing: ['1R', '1L'],
  expected: '1L (jets)',
  closed: []
}

const open = () => {}

describe('the real ATIS', () => {
  it('puts nothing on the airport card where there is none', () => {
    expect(renderToStaticMarkup(<RealAtisLine onOpen={open} />)).toBe('')
    expect(renderToStaticMarkup(<RealAtisLine real={{ ...TAMPA, broadcasts: [] }} onOpen={open} />)).toBe('')
  })

  it('puts its letters and the runways arriving and departing on the airport card', () => {
    const html = renderToStaticMarkup(<RealAtisLine real={TAMPA} onOpen={open} />)
    expect(html).toContain('Real ATIS')
    expect(html).toContain('D arrival')
    expect(html).toContain('Q departure')
    expect(html).toContain('<dt>Arriving</dt><dd>1L ILS · 1R RNAV (GPS)</dd>')
    expect(html).toContain('<dt>Departing</dt><dd>1R · 1L</dd>')
    expect(html).toContain('<dt>Expect</dt><dd>1L (jets)</dd>')
    expect(html).toContain('Read')
  })

  it('shows what the controllers take from it, each broadcast written out, and the text as broadcast', () => {
    const html = renderToStaticMarkup(<RealAtisDialog real={TAMPA} airport="KTPA" onClose={open} />)
    expect(html).toContain('KTPA · real ATIS')
    expect(html).toContain('1L ILS · 1R RNAV (GPS)')
    expect(html).toContain('1L (jets)')
    expect(html).toContain('Arrival ATIS')
    expect(html).toContain('Departure ATIS')
    expect(html).toContain('Turbojet arrivals expect runway 1L for noise abatement')
    expect(html).toContain('ILS APCH RY 1L GPS APCH RY 1R IN USE')
    expect(html).toContain('The controllers use')
  })

  it('says when the controllers do not use it', () => {
    const html = renderToStaticMarkup(<RealAtisDialog real={{ ...TAMPA, used: false }} airport="KTPA" onClose={open} />)
    expect(html).toContain('Shown only')
  })
})
