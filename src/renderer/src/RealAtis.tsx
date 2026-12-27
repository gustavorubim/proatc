import type { RealAtis, RealAtisBroadcast } from '../../shared/protocol'

/** What the controllers take from the real ATIS: the runways arriving (with the approach to each), departing, the
 * runway arrivals are told to expect, and the ones closed. */
function Taken({ real, className }: { real: RealAtis; className?: string }) {
  const rows: [string, string][] = []
  if (real.landing.length)
    rows.push([
      'Arriving',
      real.landing.map((each) => (each.approach ? `${each.runway} ${each.approach}` : each.runway)).join(' · ')
    ])
  if (real.departing.length) rows.push(['Departing', real.departing.join(' · ')])
  if (real.expected) rows.push(['Expect', real.expected])
  if (real.closed.length) rows.push(['Closed', real.closed.join(' · ')])
  if (!rows.length) return null
  return (
    <dl className={`atis real-atis-taken ${className ?? ''}`}>
      {rows.map(([label, value]) => (
        <div key={label}>
          <dt>{label}</dt>
          <dd>{value}</dd>
        </div>
      ))}
    </dl>
  )
}

function Broadcast({ broadcast }: { broadcast: RealAtisBroadcast }) {
  return (
    <section className="real-atis-broadcast">
      <div className="real-atis-heading">
        <span className="chip chip-atis">{broadcast.letter}</span>
        <strong>{broadcast.kind}</strong>
        <span className="mono muted">{broadcast.time}</span>
        {broadcast.special && <span className="chip">SPECIAL</span>}
        {broadcast.old && <span className="chip chip-alert">OLD</span>}
      </div>
      {broadcast.weather && <p className="real-atis-weather">{broadcast.weather}</p>}
      {broadcast.notes.length > 0 && (
        <ul className="real-atis-notes">
          {broadcast.notes.map((note, index) => (
            <li key={index}>{note}</li>
          ))}
        </ul>
      )}
      <details className="real-atis-text">
        <summary>As broadcast</summary>
        <p className="mono">{broadcast.text}</p>
      </details>
    </section>
  )
}

/** On the airport card: the real ATIS letters, the runways arriving (with the approach to each) and departing,
 * and a button to read it all. */
export function RealAtisLine({ real, onOpen }: { real?: RealAtis; onOpen: () => void }) {
  if (!real || !real.broadcasts.length) return null
  const letters = real.broadcasts.map((each) => `${each.letter} ${each.kind.replace(/ .*/, '').toLowerCase()}`)
  return (
    <div className="real-atis-card" title="The real airport's digital ATIS, from atis.info">
      <div className="real-atis-line">
        <span className="label">Real ATIS</span>
        {letters.map((letter) => (
          <span key={letter} className="chip chip-atis">
            {letter}
          </span>
        ))}
        <button className="ghost" onClick={onOpen}>
          Read
        </button>
      </div>
      <Taken real={real} className="compact" />
    </div>
  )
}

/** The airport's real digital ATIS, written out: what the controllers take from it, then each broadcast. */
export function RealAtisDialog({ real, airport, onClose }: { real: RealAtis; airport: string; onClose: () => void }) {
  return (
    <div className="scrim" onClick={onClose}>
      <div className="dialog real-atis-dialog" onClick={(event) => event.stopPropagation()}>
        <div className="settings-head">
          <h2>{airport} · real ATIS</h2>
          <button className="ghost" onClick={onClose}>
            Done
          </button>
        </div>
        <div className="real-atis-body">
          <p className="real-atis-source">
            {real.used
              ? 'The controllers use the runways and approaches below.'
              : 'Shown only: the sim is not on real weather, so the controllers choose the runways from the sim’s wind.'}{' '}
            From the airport’s digital ATIS, by atis.info.
          </p>
          <Taken real={real} />
          <div className="real-atis-broadcasts">
            {real.broadcasts.map((broadcast) => (
              <Broadcast key={`${broadcast.kind}${broadcast.letter}`} broadcast={broadcast} />
            ))}
          </div>
        </div>
      </div>
    </div>
  )
}
