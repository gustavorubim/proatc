import { useState } from 'react'
import type { FlightReview } from '../../shared/protocol'

/** "2026-11-17 10:00 · EGLL to LFPG": one flight, as the list of flights names it. */
export function flightName(flight: { started: string; origin: string; destination: string }): string {
  // A plan typed in names no departure airport.
  const route = flight.destination ? `${flight.origin} to ${flight.destination}`.trim() : 'no flight plan'
  return `${flight.started} · ${route}`
}

/** How long the answers took, as the engine measured them (flightreview.py). */
export function responseText(wait: NonNullable<FlightReview['response']>): string {
  const calls = `${wait.calls} ${wait.spoken ? 'spoken' : 'clicked or typed'} call${wait.calls === 1 ? '' : 's'}`
  return `Time to the answer: usually ${wait.typical} s, ${wait.slowest} s at the slowest (${calls})`
}

/**
 * "Review my flight": what a reader of the flight's journal would stop at, in plain words; and an anonymous copy of
 * the flight to attach to an issue, so that an odd flight can become a test.
 */
export function ReviewDialog({
  review,
  shared,
  onPick,
  onShare,
  onClose
}: {
  review: FlightReview
  shared: { path: string; issue: string } | null
  onPick: (journal: string) => void
  onShare: (journal: string) => void
  onClose: () => void
}) {
  const [writing, setWriting] = useState('')
  const none = !review.journal
  return (
    <div className="scrim" onClick={onClose}>
      <div className="dialog debrief" onClick={(event) => event.stopPropagation()}>
        <div className="settings-head">
          <h2>Review my flight</h2>
          <button className="ghost" onClick={onClose}>
            Done
          </button>
        </div>
        {none ? (
          <p className="muted">There is no flight to review yet.</p>
        ) : (
          <>
            {review.flights.length > 1 && (
              <select
                className="review-pick"
                value={review.journal}
                onChange={(event) => onPick(event.target.value)}
                title="The flight to review"
              >
                {review.flights.map((flight) => (
                  <option key={flight.journal} value={flight.journal}>
                    {flightName(flight)}
                  </option>
                ))}
              </select>
            )}
            <div className="muted">
              {flightName(review)} · {review.minutes} min, {review.airborne_minutes} in the air · {review.calls} calls
            </div>
            {review.response && <div className="muted">{responseText(review.response)}</div>}
            {review.findings.length === 0 ? (
              <p className="muted">
                Nothing to look at: no frequency went silent, no hand-off was lost, and nothing was said or left unsaid
                that a reader of this flight would stop at.
              </p>
            ) : (
              <ul className="findings">
                {review.findings.map((finding, index) => (
                  <li key={index} className="finding finding-health" title={finding.detail}>
                    <span className="mono">{finding.time}</span>
                    <span>
                      <strong>{finding.title}.</strong> {finding.text}
                    </span>
                  </li>
                ))}
              </ul>
            )}
            <h3 className="health-head">Share this flight</h3>
            {shared ? (
              <>
                <p>The copy is saved. Its folder is open:</p>
                <p className="mono report-path">{shared.path}</p>
                <p>Nothing was sent. To share it, open an issue, say what looked wrong, and attach this file.</p>
                <div className="row">
                  <a className="button" href={shared.issue} target="_blank" rel="noreferrer">
                    Open an issue
                  </a>
                </div>
              </>
            ) : (
              <>
                <p className="muted">
                  An odd flight is the best bug report: replayed, it becomes a test that keeps the fault from coming
                  back. Pro ATC can write an anonymous copy of this flight for you to attach to an issue: your callsign
                  is replaced, and your key, SimBrief ID and pairing code are never in it. It does hold the route, where
                  the aircraft was in the simulator, and your radio calls as the app heard them. Nothing is sent
                  anywhere.
                </p>
                <div className="row">
                  <button
                    className="primary"
                    disabled={writing === review.journal}
                    onClick={() => {
                      setWriting(review.journal)
                      onShare(review.journal)
                    }}
                  >
                    {writing === review.journal ? 'Writing…' : 'Save an anonymous copy'}
                  </button>
                </div>
              </>
            )}
          </>
        )}
      </div>
    </div>
  )
}
