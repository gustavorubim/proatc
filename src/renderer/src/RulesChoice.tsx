import type { Command, EngineState, FlightRules } from '../../shared/protocol'

const RULES: { id: FlightRules; hint: string }[] = [
  { id: 'IFR', hint: 'Controllers bring the flight in: headings, levels and an approach' },
  { id: 'VFR', hint: 'The flight finds its own way: controllers give no headings and no levels unless asked' }
]

/** IFR or VFR, for a flight no controller has cleared yet. Once one has, it is what the clearance says. */
export function RulesChoice({ engine, send }: { engine: EngineState | null; send: (command: Command) => void }) {
  const taken = engine?.flight?.rules_taken
  const cleared = engine?.flight?.flight_rules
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
