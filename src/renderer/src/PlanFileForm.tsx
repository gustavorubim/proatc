import { type KeyboardEvent, useEffect, useId, useRef, useState } from 'react'
import type { Command, EngineState, PlanFile, PlanFiles } from '../../shared/protocol'
import { formatLevel } from './layout'
import { enRoute, planCycle, planGroups, whenSaved } from './planFiles'
import { RulesChoice } from './RulesChoice'

/** How often the list is asked for while it is on the screen: a plan just exported appears by itself. */
const LOOK_AGAIN_MS = 5000

interface Props {
  engine: EngineState | null
  files: PlanFiles | null
  send: (command: Command) => void
  /** The system's file picker; none on a phone or tablet, which has the list only. */
  onElsewhere?: () => Promise<string | null>
  onLoad: () => void
}

const Ends = ({ file }: { file: PlanFile }) => (
  <span className="mono plan-ends">
    {file.origin ?? '····'} <span className="arrow">→</span> {file.destination}
  </span>
)

/** The plans of the sim's folder in a drop-down; the one chosen is shown as it would be flown before it is loaded. */
export function PlanFileForm({ engine, files, send, onElsewhere, onLoad }: Props) {
  const [chosen, setChosen] = useState('')
  const [open, setOpen] = useState(false)
  const [typed, setTyped] = useState('')
  const [at, setAt] = useState(0)
  const [cruise, setCruise] = useState<string | null>(null) // null: as the file has it
  const [handled, setHandled] = useState(files)
  const box = useRef<HTMLDivElement>(null)
  const button = useRef<HTMLButtonElement>(null)
  const list = useId()
  const ready = Boolean(engine?.ready)

  useEffect(() => {
    if (!ready) return
    const ask = (): void => {
      if (!document.hidden) send({ cmd: 'plan_files' })
    }
    ask()
    const again = setInterval(ask, LOOK_AGAIN_MS)
    return () => clearInterval(again)
  }, [ready, send])

  useEffect(() => {
    if (!open) return
    const away = (event: PointerEvent): void => {
      if (!box.current?.contains(event.target as Node)) setOpen(false)
    }
    document.addEventListener('pointerdown', away)
    return () => document.removeEventListener('pointerdown', away)
  }, [open])

  const take = (file: string): void => {
    if (file !== chosen) setCruise(null)
    setChosen(file)
    setOpen(false)
  }
  if (files !== handled) {
    setHandled(files)
    if (files?.chosen) take(files.chosen) // picked from another folder just now
  }

  const groups = planGroups(files, typed)
  const rows = groups.flatMap((group) => group.files)
  const marked = Math.min(at, rows.length - 1)
  const plan = files?.files.find((file) => file.file === chosen)
  const level = cruise ?? (plan?.cruise_ft ? formatLevel(plan.cruise_ft) : '')
  const visual = engine?.flight?.rules_said === 'VFR' || engine?.flight?.flight_rules === 'VFR'
  const usable = ready && plan && !plan.error && (visual || level.trim() !== '')
  const cycle = planCycle(plan?.airac, engine?.navdata?.cycle)

  const move = (to: number): void => {
    const next = Math.max(0, Math.min(rows.length - 1, to))
    setAt(next)
    document.getElementById(`${list}-${next}`)?.scrollIntoView({ block: 'nearest' })
  }
  const close = (): void => {
    setOpen(false)
    button.current?.focus()
  }
  const onKey = (event: KeyboardEvent): void => {
    const row = rows[marked]
    if (event.key === 'ArrowDown') move(marked + 1)
    else if (event.key === 'ArrowUp') move(marked - 1)
    else if (event.key === 'Escape') close()
    else if (event.key === 'Enter') {
      if (row && !row.error) {
        take(row.file)
        button.current?.focus()
      }
    } else return
    event.preventDefault()
    event.stopPropagation()
  }

  return (
    <form
      className="plan-form"
      onSubmit={(event) => {
        event.preventDefault()
        if (!usable) return
        send({ cmd: 'plan_file', file: plan.file, cruise: cruise ?? '' })
        onLoad()
      }}
    >
      <div ref={box} className="plan-pick">
        <button
          ref={button}
          type="button"
          className="plan-chosen"
          aria-haspopup="listbox"
          aria-expanded={open}
          disabled={!files?.files.length}
          onClick={() => {
            setTyped('')
            setAt(0)
            setOpen(!open)
          }}
        >
          {plan?.destination ? (
            <Ends file={plan} />
          ) : (
            <span>
              {files && !files.files.length ? 'No plans yet' : files ? 'Choose a plan…' : 'Looking for plans…'}
            </span>
          )}
          <span className="muted">
            {plan ? whenSaved(plan.saved) : ''} {open ? '▴' : '▾'}
          </span>
        </button>
        {open && (
          <div className="plan-list">
            <input
              autoFocus
              role="combobox"
              aria-label="Find a plan"
              aria-expanded
              aria-controls={list}
              aria-activedescendant={rows.length ? `${list}-${marked}` : undefined}
              placeholder="Find, e.g. KMIA"
              value={typed}
              onChange={(event) => {
                setTyped(event.target.value)
                setAt(0)
              }}
              onKeyDown={onKey}
            />
            <div id={list} role="listbox" aria-label="Flight plans" className="plan-rows">
              {groups.map((group) => (
                <div key={group.title} role="group" aria-label={group.title || 'Plans'}>
                  {group.title && <div className="plan-group">{group.title}</div>}
                  {group.files.map((file) => {
                    const row = rows.indexOf(file)
                    return (
                      <button
                        key={file.file}
                        id={`${list}-${row}`}
                        type="button"
                        role="option"
                        tabIndex={-1}
                        aria-selected={row === marked}
                        className={row === marked ? 'plan-row on' : 'plan-row'}
                        disabled={Boolean(file.error)}
                        onClick={() => take(file.file)}
                      >
                        <span className="plan-row-top">
                          {file.error ? <span className="mono">{file.name}</span> : <Ends file={file} />}
                          <span className="muted">{whenSaved(file.saved)}</span>
                        </span>
                        <small>
                          {file.error
                            ? `Cannot be used: ${file.error}`
                            : [file.name, planCycle(file.airac, engine?.navdata?.cycle)].filter(Boolean).join(' · ')}
                        </small>
                      </button>
                    )
                  })}
                </div>
              ))}
              {!rows.length && <div className="plan-group">No plan matches “{typed.trim()}”.</div>}
              {files?.more ? <div className="plan-group">{files.more} older plans are not listed.</div> : null}
            </div>
          </div>
        )}
      </div>
      {files && !files.files.length && (
        <div className="plan-hint">
          Plans saved in X-Plane’s <b>Output/FMS plans</b> folder appear here. In Navigraph Charts: Flight, Export
          flight plan, X-Plane 11/12, and save it in that folder.
        </div>
      )}
      {plan && !plan.error && (
        <>
          <dl className="plan-read">
            <dt>Departure</dt>
            <dd>
              {[plan.departure_runway && `runway ${plan.departure_runway}`, plan.sid].filter(Boolean).join(' · ') ||
                '–'}
            </dd>
            <dt>Route</dt>
            <dd>{enRoute(plan)}</dd>
            <dt>Arrival</dt>
            <dd>
              {[plan.star, plan.arrival_runway && `runway ${plan.arrival_runway}`].filter(Boolean).join(' · ') || '–'}
            </dd>
            {cycle && (
              <>
                <dt>Made on</dt>
                <dd>{cycle}</dd>
              </>
            )}
          </dl>
          {files?.at && plan.origin && !plan.here && (
            <div className="plan-warning" role="note">
              This plan leaves from {plan.origin}. The aircraft is at {files.at}.
            </div>
          )}
          <input
            aria-label="Cruise level"
            placeholder="Cruise, e.g. FL360"
            value={level}
            className={usable ? undefined : 'wanted'}
            onChange={(event) => setCruise(event.target.value)}
          />
          {!plan.cruise_ft && !visual && (
            <div className="plan-hint">
              The file does not say how high the flight is planned. The controllers need it to give the right levels.
            </div>
          )}
          <RulesChoice engine={engine} send={send} planned />
        </>
      )}
      <div className="row">
        {onElsewhere ? (
          <button
            type="button"
            className="link"
            disabled={!ready}
            onClick={() => {
              void onElsewhere().then((path) => {
                if (path) send({ cmd: 'choose_plan_file', path })
              })
            }}
          >
            choose another file…
          </button>
        ) : (
          <span />
        )}
        <button type="submit" className="primary" disabled={!usable}>
          Load plan
        </button>
      </div>
    </form>
  )
}
