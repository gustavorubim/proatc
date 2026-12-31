import { type SubmitEvent, type UIEvent, useEffect, useRef, useState } from 'react'
import type { Command, Debrief, EngineState, Suggestion, UpdateState, WhatsNew } from '../../shared/protocol'
import { ReviewDialog } from './ReviewDialog'
import { AirportMap } from './AirportMap'
import logo from './assets/logo.svg'
import { ControllerRail, ControllerTimeline } from './Controllers'
import { CallsignForm } from './CallsignForm'
import { CopilotSwitch } from './CopilotSwitch'
import { FlightStrip } from './FlightStrip'
import { RulesChoice } from './RulesChoice'
import { FolderDialog } from './FolderDialog'
import { KeyDialog } from './KeyDialog'
import { builtinLight } from './LanguageModel'
import { type Numbers, shownAs, useNumbers } from './figures'
import { useOthersShown } from './otherAircraft'
import { keyFor, shortKey } from './hotkeys'
import { controllers, formatLevel, KIND_LABEL, type Layout, rememberLayout, savedLayout } from './layout'
import { downloadMb } from './loading'
import { PlanCycle, PlanWarning } from './PlanAirac'
import { PlanDialog, type PlanTab } from './PlanDialog'
import { RealAtisDialog, RealAtisLine } from './RealAtis'
import { SettingsDialog } from './Settings'
import { StartupProgress } from './StartupProgress'
import { Talk, talkHint } from './Talk'
import { ACTIVITY_LABEL, approachLabel, clearanceItems, xplaneLight } from './status'
import { type Activity, askFor, filled, isSpoken, type Line, stillOffered } from './store'
import { TrafficMap } from './TrafficMap'
import { updateView } from './updates'
import { WhatsNewDialog } from './WhatsNewDialog'
import { inApp, useEngine } from './useEngine'
import { useViewKey } from './viewKey'

const AIRSPACE_LABEL: Record<string, string> = {
  CTR: 'CTR',
  B: 'CLASS B',
  C: 'CLASS C',
  D: 'CLASS D',
  R: 'RESTRICTED',
  P: 'PROHIBITED',
  Q: 'DANGER'
}

/** "Report a problem": one file to attach to an issue, optionally without the callsign and positions. */
function ReportDialog({
  report,
  onWrite,
  onClose
}: {
  report: { path: string; issue: string } | null
  onWrite: (hide: boolean) => void
  onClose: () => void
}) {
  const [hide, setHide] = useState(false)
  const [writing, setWriting] = useState(false)
  return (
    <div className="scrim" onClick={onClose}>
      <div className="dialog" onClick={(event) => event.stopPropagation()}>
        <h2>Report a problem</h2>
        {report ? (
          <>
            <p>The report is saved. Its folder is open:</p>
            <p className="mono report-path">{report.path}</p>
            <p>Open an issue, say what happened and what you expected, and attach this file.</p>
            <div className="row">
              <button className="ghost" onClick={onClose}>
                Done
              </button>
              <a className="button" href={report.issue} target="_blank" rel="noreferrer">
                Open an issue
              </a>
            </div>
          </>
        ) : (
          <>
            <p>
              Pro ATC writes one file to attach to an issue: the record of this run of the app (and of the one before,
              if you have just restarted it), the version, your settings, the last sound check and the checks of this
              computer.
            </p>
            <p>
              It holds the flight's callsign, its positions and what was said on the radio. It never holds your
              OpenRouter key, your SimBrief ID or the pairing code.
            </p>
            <label className="check-row">
              <input type="checkbox" checked={hide} onChange={(event) => setHide(event.target.checked)} />
              Hide my callsign and positions
            </label>
            <div className="row">
              <button className="ghost" onClick={onClose}>
                Cancel
              </button>
              <button
                className="primary"
                disabled={writing}
                onClick={() => {
                  setWriting(true)
                  onWrite(hide)
                }}
              >
                {writing ? 'Writing…' : 'Write the report'}
              </button>
            </div>
          </>
        )}
      </div>
    </div>
  )
}

function PairDialog({ wrong, onPair }: { wrong: boolean; onPair: (code: string) => void }) {
  const [code, setCode] = useState('')
  return (
    <div className="scrim">
      <form
        className="dialog"
        onSubmit={(event) => {
          event.preventDefault()
          if (code.trim()) onPair(code)
        }}
      >
        <h2>Connect to Pro ATC</h2>
        <p>
          {wrong ? 'That code was not accepted. ' : ''}
          On your computer, open Settings, Phone or tablet, and click Pair a device. Then enter the code it shows.
        </p>
        <input
          autoFocus
          className="mono"
          placeholder="8 characters"
          value={code}
          autoCapitalize="characters"
          autoComplete="off"
          spellCheck={false}
          onChange={(event) => setCode(event.target.value)}
        />
        <div className="row">
          <button type="submit" className="primary" disabled={!code.trim()}>
            Connect
          </button>
        </div>
      </form>
    </div>
  )
}

function DebriefDialog({ debrief, onClose }: { debrief: Debrief; onClose: () => void }) {
  const { readbacks } = debrief
  return (
    <div className="scrim" onClick={onClose}>
      <div className="dialog debrief" onClick={(event) => event.stopPropagation()}>
        <div className="settings-head">
          <h2>Debrief</h2>
          <button className="ghost" onClick={onClose}>
            Done
          </button>
        </div>
        <div className="debrief-top">
          {debrief.score !== null && (
            <div className="score">
              {debrief.score}
              <small>of 100</small>
            </div>
          )}
          <div>
            <div className="verdict">{debrief.verdict}</div>
            <div className="muted">
              {debrief.transmissions} transmissions in {debrief.minutes} min · {debrief.stations.length} stations ·
              readbacks: {readbacks.given} given, {readbacks.corrected} corrected, {readbacks.missed} missed
            </div>
          </div>
        </div>
        {debrief.notes && <p className="debrief-notes">{debrief.notes}</p>}
        {debrief.findings.length > 0 && (
          <ul className="findings">
            {debrief.findings.map((finding, index) => (
              <li key={index} className={`finding finding-${finding.kind}`} title={finding.said}>
                <span className="mono">{finding.time}</span>
                {finding.text}
              </li>
            ))}
          </ul>
        )}
        <h3 className="health-head">Flight health</h3>
        {debrief.health.length === 0 ? (
          <p className="muted">Nothing to report: every frequency answered and every hand-off was followed.</p>
        ) : (
          <ul className="findings">
            {debrief.health.map((finding, index) => (
              <li key={index} className="finding finding-health" title={finding.detail}>
                <span className="mono">{finding.time}</span>
                <span>
                  <strong>{finding.title}.</strong> {finding.text}
                </span>
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  )
}

function UpdatePill() {
  const [update, setUpdate] = useState<UpdateState>({ state: 'none' })
  const [version, setVersion] = useState('')
  useEffect(() => {
    void window.proatc?.version().then(setVersion)
    void window.proatc?.updateState().then(setUpdate)
    window.proatc?.onUpdateState(setUpdate)
  }, [])
  const view = updateView(update, version)
  const click = (): void => {
    if (view.action === 'install') void window.proatc?.installUpdate()
    else if (view.action === 'open') void window.proatc?.openReleases()
    else if (view.action === 'check') void window.proatc?.checkForUpdates().then(setUpdate)
  }
  return (
    <button className={`update update-${view.tone}`} title={view.hint} disabled={view.action === null} onClick={click}>
      {view.label}
    </button>
  )
}

function Pill({ ok, label, detail }: { ok: boolean | 'wait'; label: string; detail?: string }) {
  const tone = ok === 'wait' ? 'wait' : ok ? 'ok' : 'bad'
  return (
    <span className={`pill pill-${tone}`} title={detail}>
      <span className="dot" />
      {label}
    </span>
  )
}

/** Where the plan shown came from, after its title. */
const PLAN_SOURCE: Record<string, string> = { simbrief: ' · SimBrief', clearance: ' · from the clearance' }

function PlanCard({ engine, send, onOpen }: CardProps & { onOpen: (tab: PlanTab) => void }) {
  const plan = engine?.plan
  const [user, setUser] = useState('')
  const [destination, setDestination] = useState('')
  const [cruise, setCruise] = useState('')
  const [route, setRoute] = useState('')
  const [manual, setManual] = useState(false)
  const saved = engine?.simbrief_user ?? ''
  const ready = Boolean(engine?.ready)

  if (plan) {
    return (
      <section className="card">
        <div className="eyebrow">
          Flight plan{PLAN_SOURCE[plan.source ?? ''] ?? ''}
          <button className="link" onClick={() => send({ cmd: 'clear_plan' })}>
            clear
          </button>
        </div>
        <div className="route-ends">
          <span className="mono">{plan.origin ?? '····'}</span>
          <span className="arrow">→</span>
          <span className="mono">{plan.destination}</span>
          {plan.cruise_ft ? <span className="chip">{formatLevel(plan.cruise_ft)}</span> : null}
        </div>
        {plan.route && <div className="route mono">{plan.route}</div>}
        <RulesChoice engine={engine} send={send} />
        <PlanCycle engine={engine} />
        <PlanWarning engine={engine} />
        {plan.not_found?.length ? (
          <div className="plan-warning" role="note">
            Not found in the sim’s navigation data and left out of the route: {plan.not_found.join(', ')}
          </div>
        ) : null}
        {(plan.briefing || plan.charts) && (
          <div className="plan-open">
            {plan.briefing && (
              <button
                className="ghost"
                title="Times, fuel, waypoints and weather, from SimBrief"
                onClick={() => onOpen('overview')}
              >
                Open plan
              </button>
            )}
            {plan.charts && (
              <button
                className="ghost"
                title="The FAA's charts of the airports of this flight in the United States"
                onClick={() => onOpen('charts')}
              >
                Charts
              </button>
            )}
          </div>
        )}
      </section>
    )
  }
  return (
    <section className="card">
      <div className="eyebrow">Flight plan</div>
      {manual ? (
        <form
          className="plan-form"
          onSubmit={(event) => {
            event.preventDefault()
            if (destination.trim()) send({ cmd: 'plan', destination, cruise, route })
          }}
        >
          <input
            placeholder="Destination, e.g. LFPG"
            value={destination}
            onChange={(e) => setDestination(e.target.value)}
          />
          <input placeholder="Cruise, e.g. FL360" value={cruise} onChange={(e) => setCruise(e.target.value)} />
          <input
            placeholder="Route, e.g. WLDKT4.HOTTT J50 PXR (optional)"
            value={route}
            onChange={(e) => setRoute(e.target.value)}
          />
          <RulesChoice engine={engine} send={send} planned={Boolean(destination.trim())} />
          <div className="row">
            <button type="button" className="link" onClick={() => setManual(false)}>
              use SimBrief
            </button>
            <button type="submit" className="primary" disabled={!ready || !destination.trim()}>
              Set
            </button>
          </div>
        </form>
      ) : (
        <form
          className="plan-form"
          onSubmit={(event) => {
            event.preventDefault()
            send({ cmd: 'simbrief', user: user.trim() || saved })
          }}
        >
          <input
            placeholder={saved ? `SimBrief user (${saved})` : 'SimBrief username or pilot ID'}
            value={user}
            onChange={(e) => setUser(e.target.value)}
          />
          <div className="row">
            <button type="button" className="link" onClick={() => setManual(true)}>
              enter by hand
            </button>
            <button type="submit" className="primary" disabled={!ready || !(user.trim() || saved)}>
              Load from SimBrief
            </button>
          </div>
        </form>
      )}
      {!manual && <RulesChoice engine={engine} send={send} />}
    </section>
  )
}

interface CardProps {
  engine: EngineState | null
  send: (command: Command) => void
}

function TunedCard({ engine, send }: CardProps) {
  const radio = engine?.radio
  const station = radio?.station
  return (
    <section className="card tuned">
      <div className="eyebrow">Tuned</div>
      <div className="freq">{radio?.mhz ?? '---.---'}</div>
      <div className="station">
        {station
          ? station.callsign
          : radio?.off
            ? `COM${radio.off} is off or has no power`
            : engine?.status.sim
              ? 'No station in range'
              : xplaneLight(engine).label}
      </div>
      {station?.airport && (
        <div className="muted">
          {station.airport} · {station.distance_nm} NM
        </div>
      )}
      {station && !station.airport && <div className="muted">En-route centre</div>}
      {radio?.second && (
        <div
          className={radio.second.listening && radio.second.station ? 'second listening' : 'second'}
          title={
            radio.second.listening
              ? `COM${radio.second.radio} is on in the aircraft's audio panel: an ATIS on it is heard under the first radio`
              : `COM${radio.second.radio} is not being listened to: turn its reception on in the aircraft's audio panel`
          }
        >
          <span className="tag">COM{radio.second.radio}</span>
          <span className="mono">{radio.second.mhz}</span>
          <span className="name">
            {radio.second.station ?? 'no station'}
            {radio.second.listening ? '' : ' · off'}
          </span>
        </div>
      )}
      <RadioHelpers engine={engine} send={send} />
    </section>
  )
}

/** Who else is on the radio with the pilot: the aircraft's datalink and the copilot, with what each is doing. */
function RadioHelpers({ engine, send }: CardProps) {
  const datalink = engine?.datalink
  const helpers: { key: string; label: string; on: boolean; title: string }[] = []
  if (datalink?.on) {
    helpers.push({
      key: 'cpdlc',
      label: datalink.unit ? `CPDLC · ${datalink.unit}` : 'CPDLC · not logged on',
      on: Boolean(datalink.unit),
      title: datalink.unit
        ? `The aircraft is logged on to ${datalink.unit}: instructions from it may come in writing`
        : datalink.codes.length
          ? `Log on to ${datalink.codes.join(' or ')} in the aircraft to receive instructions in writing`
          : 'No controller here takes a datalink logon'
    })
  }
  if (!engine) return null
  return (
    <div className="helpers">
      <CopilotSwitch engine={engine} send={send} className="chip chip-switch" />
      {helpers.map((helper) => (
        <span key={helper.key} className={helper.on ? 'chip chip-atis' : 'chip'} title={helper.title}>
          {helper.label}
        </span>
      ))}
    </div>
  )
}

/** The clearance in force, across the conversation: what to fly now, whatever has been said since. */
function ClearanceBar({ engine }: { engine: EngineState | null }) {
  const items = clearanceItems(engine)
  if (!items.length) return null
  return (
    <div className="clearance" aria-label="Clearance in force">
      {items.map((item) => (
        <span key={`${item.label}-${item.value}`} className={item.tone ? `item ${item.tone}` : 'item'}>
          <label>{item.label}</label>
          <span className="mono">{item.value}</span>
        </span>
      ))}
    </div>
  )
}

/** The flight's clearances. `brief`: without what the strip across the top already has. */
function FlightCard({ engine, send, brief }: CardProps & { brief?: boolean }) {
  const flight = engine?.flight
  const [naming, setNaming] = useState(false)
  return (
    <section className="card">
      <div className="eyebrow">
        Flight
        {flight?.phase && (
          <button
            className="link"
            title="Forget every clearance and start again, for a new flight or after moving the aircraft"
            onClick={() => send({ cmd: 'new_flight' })}
          >
            new flight
          </button>
        )}
        <button
          className="link"
          title="What the controllers call you, with a flight plan or without"
          disabled={!engine?.ready}
          aria-expanded={naming}
          onClick={() => setNaming(!naming)}
        >
          change callsign
        </button>
      </div>
      {naming && <CallsignForm engine={engine} send={send} onClose={() => setNaming(false)} />}
      {!brief && (
        <div className="strip">
          <div>
            <label>Callsign</label>
            <span>{engine?.aircraft?.callsign || engine?.callsign_set || '—'}</span>
          </div>
          <div>
            <label>Type</label>
            <span>{engine?.aircraft?.aircraft_type ?? '—'}</span>
          </div>
          <div>
            <label>Squawk</label>
            <span className="mono">{flight?.assigned_squawk ?? '—'}</span>
          </div>
          <div>
            <label>Runway</label>
            <span className="mono">{flight?.assigned_runway ?? '—'}</span>
          </div>
        </div>
      )}
      <div className={brief ? 'phase phase-brief' : 'phase'}>
        {flight?.phase ?? 'no flight'}
        {flight?.destination ? ` · ${flight.flight_rules ?? ''} to ${flight.destination}` : ''}
      </div>
      {(flight?.sid ||
        flight?.star ||
        flight?.cleared_altitude_ft ||
        flight?.approach ||
        flight?.hold_short ||
        flight?.service ||
        flight?.emergency ||
        flight?.minimum_fuel ||
        flight?.radio_failure ||
        flight?.stand) && (
        <div className="chips ifr">
          {!brief && flight.cleared_altitude_ft ? (
            <span className="chip chip-atis" title="Last level you were cleared to">
              {flight.cleared_level ?? formatLevel(flight.cleared_altitude_ft)}
            </span>
          ) : null}
          {!brief && flight.sid && <span className="chip">SID {flight.sid}</span>}
          {!brief && flight.star && <span className="chip">STAR {flight.star}</span>}
          {!brief && flight.approach && <span className="chip">{approachLabel(flight.approach)}</span>}
          {flight.heading ? <span className="chip">HDG {String(flight.heading).padStart(3, '0')}</span> : null}
          {flight.speed_kt ? <span className="chip">{flight.speed_kt} kt</span> : null}
          {flight.direct_to && <span className="chip">DCT {flight.direct_to}</span>}
          {flight.holding && <span className="chip chip-atis">HOLD {flight.holding}</span>}
          {flight.hold_short && <span className="chip chip-alert">HOLD SHORT {flight.hold_short}</span>}
          {flight.stand && <span className="chip">{flight.stand.toUpperCase()}</span>}
          {flight.service && <span className="chip chip-atis">{flight.service.toUpperCase()}</span>}
          {flight.emergency && (
            <span className="chip chip-alert" title={flight.trouble}>
              {flight.emergency.toUpperCase()}
            </span>
          )}
          {flight.minimum_fuel && <span className="chip chip-alert">MINIMUM FUEL</span>}
          {flight.radio_failure && <span className="chip chip-alert">RADIO FAILURE</span>}
        </div>
      )}
      {flight?.sid_note && (
        <div className="plan-warning" role="note">
          {flight.sid_note}
        </div>
      )}
      {(engine?.airspace ?? []).map((space) => (
        <div className="airspace" key={space.name} title="Airspace you are in">
          <span className={`chip ${'RPQ'.includes(space.kind) ? 'chip-alert' : 'chip-atis'}`}>
            {AIRSPACE_LABEL[space.kind] ?? space.kind}
          </span>
          {space.name} · {space.floor_ft ? `${space.floor_ft.toLocaleString('en-US')} ft` : 'surface'} to{' '}
          {space.ceiling_ft ? `${space.ceiling_ft.toLocaleString('en-US')} ft` : 'unlimited'}
        </div>
      ))}
    </section>
  )
}

function CentreCard({ engine, send }: CardProps) {
  const canTune = Boolean(engine?.status.can_tune && engine.status.sim)
  const centre = engine?.centre
  if (!centre) return null
  return (
    <section className="card">
      <div className="eyebrow">En-route centre here</div>
      <ul className="freqs">
        <li
          className={centre.tuned ? 'on' : ''}
          title={canTune ? 'Click to tune this frequency on your COM radio' : 'Click to copy'}
          onClick={() =>
            canTune ? send({ cmd: 'tune', mhz: centre.mhz }) : void navigator.clipboard.writeText(centre.mhz)
          }
        >
          <span className="mono">{centre.mhz}</span>
          <span className="name">{centre.callsign}</span>
        </li>
      </ul>
    </section>
  )
}

function AirportCard({ engine, send, onAtis }: CardProps & { onAtis: (airport: string) => void }) {
  const radio = engine?.radio
  const airport = engine?.airport
  const canTune = Boolean(engine?.status.can_tune && engine.status.sim)
  if (!airport) return null
  return (
    <section className="card grow">
      <div className="eyebrow">
        {airport.ident} · {airport.name}
      </div>
      {airport.atis_letter && airport.atis ? (
        <dl className="atis" title="The current ATIS, written down">
          {airport.atis.map((row, index) => (
            <div key={row.label} className={row.alert ? 'alert' : ''}>
              <dt>{row.label}</dt>
              <dd>
                {index === 0 ? <span className="chip chip-atis">{airport.atis_name}</span> : null}
                {index === 0 ? row.value.split(' · ')[1] : row.value}
              </dd>
            </div>
          ))}
        </dl>
      ) : (
        airport.atis_letter && (
          <div className="chips">
            <span className="chip chip-atis" title="Current ATIS information">
              {airport.atis_name}
            </span>
            {airport.runways_in_use?.map((runway) => (
              <span className="chip" key={runway} title="Runway in use">
                RWY {runway}
              </span>
            ))}
            <span className="chip">{airport.wind}</span>
            <span className="chip">{airport.pressure}</span>
            <span className="chip">{airport.temperature}</span>
          </div>
        )
      )}
      <RealAtisLine real={airport.real_atis} onOpen={() => onAtis(airport.ident)} />
      <ul className="freqs">
        {airport.frequencies.map((frequency) => (
          <li
            key={`${frequency.kind}${frequency.mhz}`}
            className={frequency.tuned ? 'on' : ''}
            title={canTune ? 'Click to tune this frequency on your COM radio' : 'Click to copy'}
            onClick={() =>
              canTune ? send({ cmd: 'tune', mhz: frequency.mhz }) : void navigator.clipboard.writeText(frequency.mhz)
            }
          >
            <span className="mono">{frequency.mhz}</span>
            <span className="name">{frequency.label || KIND_LABEL[frequency.kind] || frequency.kind}</span>
            {canTune && radio?.second && (
              <button
                className="other"
                title={`Tune COM${radio.second.radio}, the radio you are not transmitting on, to listen`}
                onClick={(event) => {
                  event.stopPropagation()
                  send({ cmd: 'tune', mhz: frequency.mhz, radio: 'other' })
                }}
              >
                {radio.second.radio}
              </button>
            )}
          </li>
        ))}
      </ul>
    </section>
  )
}

export function LogLine({ line, numbers }: { line: Line; numbers: Numbers }) {
  if (line.kind === 'chatter') {
    // Two voices in one block, one after the other: the other aircraft take as little of the log as they can.
    return (
      <div className="line line-chatter">
        <span className="who">{line.who}</span> {shownAs(numbers, line.text)}
        {line.reply && (
          <>
            {' '}
            <span className="who">{line.reply.who}</span> {shownAs(numbers, line.reply.text)}
          </>
        )}
      </div>
    )
  }
  return (
    <div className={`line line-${line.kind}`}>
      {line.who && (
        <div className="who">
          {line.who}
          {line.meta && <span className="meta">{line.meta}</span>}
        </div>
      )}
      <div className="text">{isSpoken(line.kind) ? shownAs(numbers, line.text) : line.text}</div>
    </div>
  )
}

const MAP_KEY = 'proatc-map'
const MAP_KIND_KEY = 'proatc-map-kind'

type MapKind = 'airport' | 'traffic'

function savedMapChoice(): boolean {
  try {
    return localStorage.getItem(MAP_KEY) !== 'off'
  } catch {
    return true
  }
}

/** Which map is shown on the ground, where there are two: the airport's, until the traffic map is chosen. */
function savedMapKind(): MapKind {
  try {
    return localStorage.getItem(MAP_KIND_KEY) === 'traffic' ? 'traffic' : 'airport'
  } catch {
    return 'airport'
  }
}

export function App() {
  const {
    store,
    send,
    pair,
    answerSoundCheck,
    closeDebrief,
    closeSoundCheck,
    closeReport,
    closeReview,
    forgetKeyCheck
  } = useEngine()
  const engine = store.engine
  const [draft, setDraft] = useState('')
  const [asking, setAsking] = useState<Suggestion | null>(null)
  const [destination, setDestination] = useState('')
  const [keyOpen, setKeyOpen] = useState(false)
  const [settingsOpen, setSettingsOpen] = useState(false)
  const [reportOpen, setReportOpen] = useState(false)
  /** The window with the release notes: undefined while it is closed, null when they could not be read. */
  const [news, setNews] = useState<WhatsNew | null | undefined>(undefined)
  useEffect(() => {
    void window.proatc?.whatsNew().then((found) => {
      if (found) setNews(found)
    })
  }, [])
  const [planOpen, setPlanOpen] = useState<PlanTab | null>(null)
  const [atisOpen, setAtisOpen] = useState<string | null>(null)
  const [mapOpen, setMapOpen] = useState(savedMapChoice)
  const [mapKind, setMapKind] = useState<MapKind>(savedMapKind)
  const [layout, setLayout] = useState<Layout>(savedLayout)
  const chooseLayout = (next: Layout): void => {
    setLayout(next)
    rememberLayout(next)
  }
  const viewKey = useViewKey()
  const [wording, setWording] = useState(false)
  // The proper call the engine worded: sent with its intent while the box still holds it unchanged.
  const [worded, setWorded] = useState<{ text: string; intent: Record<string, unknown> | null } | null>(null)
  const phrase = store.phrase
  useEffect(() => {
    if (!phrase) return
    setWording(false)
    if (phrase.text) {
      setDraft(phrase.text)
      setWorded({ text: phrase.text, intent: phrase.intent })
    }
  }, [phrase])
  useEffect(() => {
    if (!wording) return
    const giveUp = setTimeout(() => setWording(false), 20000)
    return () => clearTimeout(giveUp)
  }, [wording])
  const askWording = (): void => {
    if (!draft.trim()) return
    setWording(true)
    send({ cmd: 'phrase', text: draft.trim() })
  }
  const numbers = useNumbers()
  const askedChart = useRef('')
  const logEnd = useRef<HTMLDivElement | null>(null)

  // The map of the airport the aircraft stands on is asked for once, when it is first needed.
  const mapIdent = engine?.map?.ident ?? ''
  const chartIdent = store.chart?.ident ?? ''
  const link = store.link
  useEffect(() => {
    if (link !== 'open') askedChart.current = ''
    else if (mapIdent && mapIdent !== chartIdent && askedChart.current !== mapIdent) {
      askedChart.current = mapIdent
      send({ cmd: 'chart', ident: mapIdent })
    }
  }, [mapIdent, chartIdent, link, send])
  const map = engine?.map && store.chart?.ident === engine.map.ident ? engine.map : null
  // The map of what is around the aircraft, with the flight plan: the only one in the air, a choice on the ground.
  // With real-world traffic off it has no real aircraft on it, and says so.
  const traffic = engine?.traffic ?? null
  const shownMap: MapKind | null = map && traffic ? mapKind : map ? 'airport' : traffic ? 'traffic' : null
  const chooseMap = (kind: MapKind): void => {
    setMapKind(kind)
    try {
      localStorage.setItem(MAP_KIND_KEY, kind)
    } catch {
      // Without storage the choice lasts until the window closes.
    }
  }
  // The plan's briefing is asked for when it is opened, and again when another plan is loaded while it is open.
  const briefingId = engine?.plan?.briefing ?? ''
  const briefing = briefingId && store.briefing?.id === briefingId ? store.briefing : null
  const askBriefing = planOpen !== null && briefingId !== '' && !briefing && link === 'open'
  useEffect(() => {
    if (askBriefing) send({ cmd: 'briefing' })
  }, [askBriefing, briefingId, send])
  if (planOpen && engine && !briefingId && !engine.plan?.charts) setPlanOpen(null) // the plan was cleared
  // The real ATIS is open for one airport: at another, or once it has none, it is closed and stays closed.
  const readable = atisOpen && engine?.airport?.ident === atisOpen ? engine.airport.real_atis : undefined
  const atis = readable?.broadcasts.length ? readable : undefined
  if (atisOpen && engine && !atis) setAtisOpen(null)
  const runwaysInUse = [...(engine?.airport?.runways_in_use ?? []), engine?.flight?.assigned_runway ?? ''].filter(
    Boolean
  )
  const toggleMap = (): void => {
    setMapOpen((open) => {
      try {
        localStorage.setItem(MAP_KEY, open ? 'off' : 'on')
      } catch {
        // Without storage the choice lasts until the window closes.
      }
      return !open
    })
  }

  // The conversation follows new lines only while it is scrolled to its end: someone reading back up is not pulled
  // down, and is told that lines have come instead. The last line's id, not the count: the count stops changing
  // once the oldest lines are let go (MAX_LINES).
  const othersShown = useOthersShown()
  const log = othersShown ? store.log : store.log.filter((line) => line.kind !== 'chatter')
  const lastId = log.at(-1)?.id ?? 0
  const [unread, setUnread] = useState(0)
  const atEnd = useRef(true)
  const seenId = useRef(lastId)
  useEffect(() => {
    const added = log.filter((line) => line.id > seenId.current).length
    seenId.current = lastId
    if (atEnd.current) logEnd.current?.scrollIntoView({ block: 'end' })
    else if (added) setUnread((count) => count + added)
  }, [lastId]) // eslint-disable-line react-hooks/exhaustive-deps
  const onLogScroll = (event: UIEvent<HTMLDivElement>): void => {
    const box = event.currentTarget
    atEnd.current = box.scrollHeight - box.scrollTop - box.clientHeight < 48
    if (atEnd.current) setUnread(0)
  }
  const toEnd = (): void => {
    atEnd.current = true
    setUnread(0)
    logEnd.current?.scrollIntoView({ block: 'end', behavior: 'smooth' })
  }

  // The indicator of the call under way goes after a while even if no answer ever comes to end it.
  const [shownActivity, setShownActivity] = useState<Activity>('idle')
  useEffect(() => {
    setShownActivity(store.activity)
    if (store.activity === 'idle' || store.activity === 'listening') return
    const giveUp = setTimeout(() => setShownActivity('idle'), 30000)
    return () => clearTimeout(giveUp)
  }, [store.activity])

  useEffect(() => {
    if (store.savedLog) void window.proatc?.reveal(store.savedLog)
  }, [store.savedLog])

  const reportPath = store.report?.path
  useEffect(() => {
    if (reportPath) void window.proatc?.reveal(reportPath)
  }, [reportPath])

  const sharedPath = store.shared?.path
  useEffect(() => {
    if (sharedPath) void window.proatc?.reveal(sharedPath)
  }, [sharedPath])

  const ready = Boolean(engine?.ready) && store.link === 'open'
  const steps = controllers(store.contacts, engine)
  if (asking && !stillOffered(asking, engine?.suggestions)) {
    // The plan gave the destination or the clearance came: the box would hide the calls that are offered now.
    setAsking(null)
    setDestination('')
  }
  const click = (suggestion: Suggestion): void => {
    if (suggestion.needs) {
      setAsking(suggestion)
      return
    }
    send({ cmd: 'click', text: suggestion.text, intent: suggestion.intent, label: suggestion.label })
  }
  const nextFrequency = engine?.flight?.next_frequency
  const submitDestination = (event: SubmitEvent): void => {
    event.preventDefault()
    if (!asking || !destination.trim()) return
    send({ cmd: 'click', ...filled(asking, destination), label: asking.label })
    setAsking(null)
    setDestination('')
  }
  const submitDraft = (event: SubmitEvent): void => {
    event.preventDefault()
    if (!draft.trim()) return
    if (worded?.intent && draft.trim() === worded.text) send({ cmd: 'click', text: worded.text, intent: worded.intent })
    else send({ cmd: 'say', text: draft.trim() })
    setWorded(null)
    setDraft('')
  }

  return (
    <div className="app" data-link={store.link} data-layout={layout}>
      <header className="top">
        <div className="brand">
          <img src={logo} alt="" />
          Pro ATC
          <small>VOICE ATC</small>
        </div>
        <div className="pills">
          {inApp && <UpdatePill />}
          {engine && engine.cost.calls > 0 && (
            <span
              className="cost mono"
              title={`OpenRouter this session: ${engine.cost.calls} requests, ${(
                engine.cost.prompt_tokens + engine.cost.completion_tokens
              ).toLocaleString('en-US')} tokens`}
            >
              ${engine.cost.cost.toFixed(engine.cost.cost < 1 ? 4 : 2)}
            </span>
          )}
          <div className="actions">
            {shownMap && (
              <button
                className="quiet"
                title={shownMap === 'traffic' ? 'The aircraft around you' : 'The airport map, with your taxi route'}
                onClick={toggleMap}
              >
                {mapOpen ? 'Hide map' : 'Map'}
              </button>
            )}
            {inApp && (
              <button
                className="quiet"
                title={`Only the radio and its buttons, in a small window above the sim${viewKey ? ` (${viewKey})` : ''}`}
                onClick={() => void window.proatc?.showView('bar')}
              >
                Radio bar
              </button>
            )}
            {inApp && (
              <button
                className="quiet"
                disabled={!ready}
                title="Save this flight's radio log"
                onClick={() => send({ cmd: 'save_log' })}
              >
                Save log
              </button>
            )}
            <button
              className="quiet"
              disabled={!ready}
              title="Review this flight's radio work"
              onClick={() => send({ cmd: 'debrief' })}
            >
              Debrief
            </button>
            {inApp && (
              <button
                className="quiet"
                disabled={store.link !== 'open'}
                title="Read this flight, or an earlier one, for anything odd: a controller that went quiet, a hand-off too early, a clearance that never came"
                onClick={() => send({ cmd: 'review_flight' })}
              >
                Review flight
              </button>
            )}
            {inApp && (
              <button className="quiet" disabled={!engine} onClick={() => setSettingsOpen(true)}>
                Settings
              </button>
            )}
            {inApp && (
              <button
                className="quiet"
                disabled={store.link !== 'open'}
                title="Write one file to attach to a bug report"
                onClick={() => {
                  closeReport()
                  setReportOpen(true)
                }}
              >
                Report a problem
              </button>
            )}
          </div>
          <div className="lights">
            <Pill ok={ready ? true : store.fatal ? false : 'wait'} label={ready ? 'Engine ready' : 'Engine starting'} />
            <Pill {...xplaneLight(engine)} />
            {engine?.status.provider === 'local' ? (
              <Pill ok label="Local model" detail={engine.status.model} />
            ) : engine?.status.provider === 'builtin' ? (
              <Pill {...builtinLight(engine)} />
            ) : (
              inApp && (
                <button className="pill-button" onClick={() => setKeyOpen(true)}>
                  <Pill
                    ok={Boolean(engine?.status.has_key)}
                    label={engine?.status.has_key ? 'OpenRouter key set' : 'Add OpenRouter key'}
                    detail={engine?.status.model}
                  />
                </button>
              )
            )}
          </div>
        </div>
      </header>

      {layout === 'strip' ? <FlightStrip engine={engine} /> : <ControllerRail steps={steps} />}

      <div className="body">
        {layout === 'strip' ? (
          <aside className="side">
            <TunedCard engine={engine} send={send} />
            <CentreCard engine={engine} send={send} />
            <AirportCard engine={engine} send={send} onAtis={setAtisOpen} />
          </aside>
        ) : (
          <aside className="side">
            <TunedCard engine={engine} send={send} />
            <FlightCard engine={engine} send={send} />
            <PlanCard engine={engine} send={send} onOpen={setPlanOpen} />
            <CentreCard engine={engine} send={send} />
            <AirportCard engine={engine} send={send} onAtis={setAtisOpen} />
          </aside>
        )}

        <main className="main">
          {layout !== 'strip' && <ClearanceBar engine={engine} />}
          {store.lastInstruction && (
            <div className="instruction">
              <div className="eyebrow">
                Now · {store.lastInstruction.station}
                <button className="link" disabled={!ready} onClick={() => send({ cmd: 'explain' })}>
                  explain
                </button>
              </div>
              <div>{shownAs(numbers, store.lastInstruction.text)}</div>
            </div>
          )}

          {mapOpen && shownMap === 'airport' && map && store.chart && (
            <AirportMap chart={store.chart} view={map} onTraffic={traffic ? () => chooseMap('traffic') : undefined} />
          )}
          {mapOpen && shownMap === 'traffic' && traffic && (
            <TrafficMap
              view={traffic}
              airport={engine?.airport?.ident}
              runways={runwaysInUse}
              onAirport={map ? () => chooseMap('airport') : undefined}
              tiles={store.mapTiles}
              lines={store.mapLines}
              route={store.mapRoute}
              onAsk={send}
            />
          )}

          <div className="log" onScroll={onLogScroll}>
            {store.fatal && <div className="line line-error">{store.fatal}</div>}
            {!ready && !store.fatal && (
              <StartupProgress percent={store.loading.percent} downloadMb={downloadMb(store.loading)} />
            )}
            {ready && log.length === 0 && (
              <div className="empty">
                {inApp ? (
                  <>
                    Hold {engine?.status.ptt_key ? <kbd>{engine.status.ptt_key}</kbd> : 'the talk button'} and speak,
                    click a call below, or type one.
                  </>
                ) : (
                  'Click a call below, or type one.'
                )}
                {!engine?.status.sim &&
                  ` ${engine?.status.xplane?.problem?.text ?? 'Start X-Plane and load a flight for real airports and frequencies.'}`}
              </div>
            )}
            {log.map((line) => (
              <LogLine key={line.id} line={line} numbers={numbers} />
            ))}
            <div ref={logEnd} />
          </div>
          {unread > 0 && (
            <button className="unread" onClick={toEnd}>
              {unread === 1 ? '1 new line' : `${unread} new lines`} ↓
            </button>
          )}

          <div className="composer">
            {shownActivity !== 'idle' && (
              <div className={`activity activity-${shownActivity}`} aria-live="polite">
                {ACTIVITY_LABEL[shownActivity]}
              </div>
            )}
            {asking ? (
              <form className="ask" onSubmit={submitDestination}>
                <span>{askFor(asking).label}</span>
                <input
                  autoFocus
                  placeholder={askFor(asking).placeholder}
                  value={destination}
                  onChange={(event) => setDestination(event.target.value)}
                />
                <button type="button" className="ghost" onClick={() => setAsking(null)}>
                  Cancel
                </button>
                <button type="submit" className="primary" disabled={!destination.trim()}>
                  Transmit
                </button>
              </form>
            ) : (
              <div className="calls">
                <button
                  className="call hint"
                  disabled={!ready}
                  title="The instructor tells you what to say now"
                  onClick={() => send({ cmd: 'what_next' })}
                >
                  What do I say?
                  {keyFor(engine?.hotkeys, 'what_next') && <kbd>{keyFor(engine?.hotkeys, 'what_next')}</kbd>}
                </button>
                {nextFrequency && engine.status.can_tune && (
                  <button
                    className="call tune"
                    title="Tune the frequency you were just given on your COM radio"
                    onClick={() => send({ cmd: 'tune', mhz: nextFrequency })}
                  >
                    Tune {nextFrequency}
                    {keyFor(engine.hotkeys, 'tune') && <kbd>{keyFor(engine.hotkeys, 'tune')}</kbd>}
                  </button>
                )}
                {(engine?.suggestions ?? []).map((suggestion) => (
                  <button
                    key={suggestion.label}
                    className={suggestion.primary ? 'call primary' : 'call'}
                    title={shownAs(numbers, suggestion.text)}
                    disabled={!ready || store.calling.includes(suggestion.label)}
                    onClick={() => click(suggestion)}
                  >
                    {suggestion.label}
                    {suggestion.hotkey && <kbd>{shortKey(suggestion.hotkey)}</kbd>}
                  </button>
                ))}
                {ready && engine?.status.sim && engine.suggestions.length === 0 && (
                  <span className="muted">Tune a controller's frequency to see the calls you can make.</span>
                )}
              </div>
            )}

            <form className="entry" onSubmit={submitDraft}>
              {/* The computer's microphone is keyed from the computer only, not from a phone or tablet. */}
              {inApp && <Talk live={store.transmitting} ready={ready} hint={talkHint(engine)} send={send} />}
              <input
                placeholder="Type a call, or what you want in your own words"
                value={draft}
                disabled={!ready}
                onChange={(event) => setDraft(event.target.value)}
              />
              <button
                type="button"
                className="word"
                disabled={!ready || !draft.trim() || wording || draft.trim() === worded?.text}
                title="Turn what you typed into the proper radio call. Nothing is sent until you press Send or say it"
                onClick={askWording}
              >
                {wording ? 'Wording…' : 'Phraseology'}
              </button>
              <button type="submit" className="primary" disabled={!ready || !draft.trim()}>
                Send
              </button>
            </form>
          </div>
        </main>

        {layout === 'strip' && (
          <aside className="side side-right">
            <ControllerTimeline steps={steps} />
            <FlightCard engine={engine} send={send} brief />
            <PlanCard engine={engine} send={send} onOpen={setPlanOpen} />
          </aside>
        )}
      </div>

      {settingsOpen && engine?.settings && (
        <SettingsDialog
          engine={{ ...engine, settings: engine.settings }}
          hotkeyActions={store.hotkeyActions}
          layout={layout}
          onLayout={chooseLayout}
          send={send}
          onClose={() => setSettingsOpen(false)}
          onKey={() => setKeyOpen(true)}
          onNews={() => void window.proatc?.recentNotes().then(setNews)}
          inApp={inApp}
          soundCheck={store.soundCheck}
          onAnswer={answerSoundCheck}
          onCloseCheck={closeSoundCheck}
        />
      )}
      {reportOpen && (
        <ReportDialog
          report={store.report}
          onWrite={(hide) => send({ cmd: 'report', hide })}
          onClose={() => setReportOpen(false)}
        />
      )}
      {planOpen && (
        <PlanDialog
          plan={briefing}
          engine={engine}
          now={Date.now()}
          tab={planOpen}
          charts={store.charts}
          chartPage={store.chartPage}
          connected={link === 'open'}
          send={send}
          onClose={() => setPlanOpen(null)}
        />
      )}
      {atis && atisOpen && <RealAtisDialog real={atis} airport={atisOpen} onClose={() => setAtisOpen(null)} />}
      {store.debrief && <DebriefDialog debrief={store.debrief} onClose={closeDebrief} />}
      {store.review && (
        <ReviewDialog
          review={store.review}
          shared={store.shared}
          onPick={(journal) => send({ cmd: 'review_flight', journal })}
          onShare={(journal) => send({ cmd: 'share_flight', journal })}
          onClose={closeReview}
        />
      )}
      {store.pairing !== 'no' && <PairDialog wrong={store.pairing === 'wrong'} onPair={pair} />}
      {keyOpen && (
        <KeyDialog
          hasKey={Boolean(engine?.status.has_key)}
          checked={store.keyChecked}
          onSave={(key) => {
            forgetKeyCheck()
            send({ cmd: 'set_key', key })
          }}
          onClose={() => {
            setKeyOpen(false)
            forgetKeyCheck()
          }}
        />
      )}
      {inApp && store.folderWanted && (
        <FolderDialog
          problem={store.folderProblem}
          onChoose={() => window.proatc?.chooseFolder() ?? Promise.resolve(null)}
          onFolder={(path) => send({ cmd: 'xplane_folder', path })}
        />
      )}
      {news !== undefined && (
        <WhatsNewDialog
          news={news}
          onClose={() => {
            if (news) void window.proatc?.notesSeen()
            setNews(undefined)
          }}
        />
      )}
    </div>
  )
}
