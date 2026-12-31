import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import type { FlightReview } from '../../shared/protocol'
import { flightName, ReviewDialog } from './ReviewDialog'

const review: FlightReview = {
  type: 'flight_review',
  journal: 'session-20261117-100000.jsonl',
  started: '2026-11-17 10:00',
  origin: 'EGXX',
  destination: 'LFXX',
  minutes: 62,
  airborne_minutes: 48,
  calls: 31,
  findings: [
    {
      time: '10:42:30',
      kind: 'far_tower',
      title: 'Sent to the tower far too early',
      text: 'Sent to Eastfield Tower at 9,200 ft above the ground, 27 NM from the destination.',
      detail: 'by: Eastfield Approach'
    }
  ],
  flights: [
    { journal: 'session-20261117-100000.jsonl', started: '2026-11-17 10:00', origin: 'EGXX', destination: 'LFXX' },
    { journal: 'session-20261116-090000.jsonl', started: '2026-11-16 09:00', origin: '', destination: '' }
  ]
}

const nothing = () => undefined

function page(over: Partial<FlightReview> = {}, shared: { path: string; issue: string } | null = null): string {
  return renderToStaticMarkup(
    <ReviewDialog
      review={{ ...review, ...over }}
      shared={shared}
      onPick={nothing}
      onShare={nothing}
      onClose={nothing}
    />
  )
}

describe('Review my flight', () => {
  it('says how long the answers took, when there were any', () => {
    expect(page({ response: { typical: 2.1, slowest: 4.8, calls: 23, spoken: true } })).toContain(
      'usually 2.1 s, 4.8 s at the slowest (23 spoken calls)'
    )
    expect(page({ response: null })).not.toContain('Time to the answer')
  })

  it('names a flight by when it began and its route', () => {
    expect(flightName(review)).toBe('2026-11-17 10:00 · EGXX to LFXX')
    expect(flightName(review.flights[1]!)).toBe('2026-11-16 09:00 · no flight plan')
    expect(flightName({ ...review, origin: '' })).toBe('2026-11-17 10:00 · to LFXX') // typed in
  })

  it('lists what there is to look at, the flights to pick from, and the copy to share', () => {
    const shown = page()
    expect(shown).toContain('2026-11-17 10:00 · EGXX to LFXX · 62 min, 48 in the air · 31 calls')
    expect(shown).toContain('<strong>Sent to the tower far too early.</strong>')
    expect(shown).toContain('9,200 ft above the ground')
    expect(shown).toContain('title="by: Eastfield Approach"')
    expect(shown).toContain('<option value="session-20261116-090000.jsonl">2026-11-16 09:00 · no flight plan</option>')
    expect(shown).toContain('Save an anonymous copy')
    expect(shown).toContain('Nothing is sent anywhere.')
  })

  it('says so when a flight has nothing odd in it, and when there is no flight yet', () => {
    expect(page({ findings: [] })).toContain('Nothing to look at')
    const none = page({ journal: '', flights: [] })
    expect(none).toContain('There is no flight to review yet.')
    expect(none).not.toContain('Save an anonymous copy')
  })

  it('shows where the anonymous copy was saved and where to attach it', () => {
    const shown = page({}, { path: '/data/logs/shared/proatc-flight.zip', issue: 'https://example.org/new' })
    expect(shown).toContain('/data/logs/shared/proatc-flight.zip')
    expect(shown).toContain('href="https://example.org/new"')
    expect(shown).toContain('Nothing was sent.')
    expect(shown).not.toContain('Save an anonymous copy')
  })
})
