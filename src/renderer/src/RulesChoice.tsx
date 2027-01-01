import type { Command, EngineState, FlightRules } from '../../shared/protocol'

const RULES: { id: FlightRules; hint: string }[] = [
  { id: 'IFR', hint: 'Controllers bring the flight in: headings, levels and an approach' },
  { id: 'VFR', hint: 'The flight finds its own way: controllers give no headings and no levels unless asked' }
]

/** IFR or VFR, for a flight no controller has cleared yet. Once one has, it is what the clearance says. While a plan is
 * being typed (`planned`) it shows what the flight will be with it: IFR, unless the pilot has said otherwise. */
export function RulesChoice({
  engine,
  send,
  planned = false
}: {
  engine: EngineState | null
  send: (command: Command) => void
  planned?: boolean
}) {
  const flight = engine?.flight
  const taken = planned && flight?.rules_taken ? (flight.rules_said ?? 'IFR') : flight?.rules_taken
  const cleared = flight?.flight_rules
  if (!taken && !cleared) return null
  return (
    <div className="rules">
      <span>Flown as</span>
      {cleared ? (
        <span className="chip" title="As cleared. To change it, ask the controller.">
          {cleared}
        </span>
      ) : (
        <div className="segmented" role="radiogroup" aria-label="Flown as">
          {RULES.map((choice) => (
            <button
              key={choice.id}
              type="button" // it is among the fields of a plan being typed, and does not send it
              role="radio"
              aria-checked={taken === choice.id}
              className={taken === choice.id ? 'on' : ''}
              title={choice.hint}
              onClick={() => send({ cmd: 'rules', rules: choice.id })}
            >
              {choice.id}
            </button>
          ))}
        </div>
      )}
    </div>
  )
}
