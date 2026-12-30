import { useEffect, useState } from 'react'
import type {
  Command,
  ComputerCheck,
  Datalink,
  EngineState,
  HotkeyAction,
  SoundCheckAnswer,
  SoundCheckEvent
} from '../../shared/protocol'
import { type Numbers, NUMBERS, rememberNumbers, useNumbers } from './figures'
import { rememberOthersShown, useOthersShown } from './otherAircraft'
import { HotkeySettings } from './HotkeySettings'
import { LanguageModel } from './LanguageModel'
import { type Layout, LAYOUTS } from './layout'
import { Row, Toggle } from './Row'

type Send = (command: Command) => void

/** Said under a device that is chosen and not there. */
export function missing(chosen: string | null, devices: { name: string }[]): string | undefined {
  return chosen && !devices.some((device) => device.name === chosen)
    ? 'Not connected now: the system default is used until it is back'
    : undefined
}

/**
 * A microphone or a loudspeaker, by name. One that is not connected now stays chosen, and is used again when it is
 * back; the system's default stands in for it until then.
 */
export function DeviceChoice({
  chosen,
  devices,
  onChoose
}: {
  chosen: string | null
  devices: { name: string }[]
  onChoose: (name: string | null) => void
}) {
  const names = [...new Set(devices.map((device) => device.name))]
  return (
    <select value={chosen ?? ''} onChange={(event) => onChoose(event.target.value || null)}>
      <option value="">System default</option>
      {names.map((name) => (
        <option key={name} value={name}>
          {name}
        </option>
      ))}
      {chosen && !names.includes(chosen) && <option value={chosen}>{chosen}</option>}
    </select>
  )
}

const VOICE_REGION: Record<string, string> = { a: 'American', b: 'British' }

function voiceName(voice: string): string {
  const [code = '', name] = voice.split('_')
  if (!name) return voice // named some other way
  const who = code[1] === 'f' ? 'woman' : 'man'
  const region = code.charAt(0)
  return `${name.charAt(0).toUpperCase()}${name.slice(1)} (${VOICE_REGION[region] ?? region} ${who})`
}

const MARK = { ok: '✓', bad: '✗', unknown: '?' } as const

function mark(check: ComputerCheck): keyof typeof MARK {
  return check.ok === true ? 'ok' : check.ok === false ? 'bad' : 'unknown'
}

/** What could be checked about this computer without anyone: a sentence each, and the fix when it failed. */
function ComputerChecklist({ checks }: { checks: ComputerCheck[] }) {
  return (
    <ul className="checklist">
      {checks.map((check) => (
        <li key={check.id} className={`check check-${mark(check)}`}>
          <span className="check-mark" aria-hidden>
            {MARK[mark(check)]}
          </span>
          <div>
            <div className="setting-label">{check.label}</div>
            <div className="setting-hint">{check.text}</div>
            {check.fix && <div className="check-fix">{check.fix}</div>}
          </div>
        </li>
      ))}
    </ul>
  )
}

/** The seconds left of a recording, counted from when the engine said that the microphone is open. */
function Recording({ seconds }: { seconds: number }) {
  const [left, setLeft] = useState(seconds)
  useEffect(() => {
    const ends = Date.now() + seconds * 1000
    const timer = setInterval(() => setLeft(Math.max(0, Math.ceil((ends - Date.now()) / 1000))), 100)
    return () => clearInterval(timer)
  }, [seconds])
  return (
    <div className="recording" aria-hidden="true">
      <span className="recording-dot" />
      <span className="mono">{left} s</span>
      <span className="recording-bar">
        <span style={{ animationDuration: `${seconds}s` }} />
      </span>
    </div>
  )
}

/** The sound check as it goes: what is playing, the question to answer, and at the end the verdict. */
export function SoundCheckPanel({
  check,
  onAnswer,
  onClose
}: {
  check: SoundCheckEvent
  onAnswer: (heard: SoundCheckAnswer) => void
  onClose: () => void
}) {
  if (check.state === 'refused' || check.state === 'done') {
    return (
      <div className="sound-check">
        <div className="verdict">{check.state === 'refused' ? check.text : check.verdict}</div>
        {check.steps && (
          <ul className="findings">
            {check.steps.map((step, index) => (
              <li key={index} className={step.problems.length ? 'finding finding-runway' : 'finding'}>
                <span className="mono">{step.answer === null ? '–' : step.answer ? 'yes' : 'no'}</span>
                <div>
                  <div className="setting-label">{step.title}</div>
                  <div className="setting-hint">{step.text}</div>
                </div>
              </li>
            ))}
          </ul>
        )}
        <div className="row">
          <button className="ghost" onClick={onClose}>
            Close
          </button>
        </div>
      </div>
    )
  }
  return (
    <div className="sound-check" aria-live="polite">
      <div className="eyebrow">
        {check.step && check.total ? `Step ${check.step} of ${check.total} · ` : ''}
        {check.title}
      </div>
      <p>{check.text}</p>
      {check.state === 'running' && Boolean(check.seconds) && <Recording seconds={check.seconds ?? 0} />}
      {check.question && <div className="setting-label">{check.question}</div>}
      <div className="row">
        <button className="ghost" onClick={() => onAnswer(null)}>
          Stop
        </button>
        {check.state === 'record' && (
          <button className="primary" onClick={() => onAnswer('record')}>
            Record
          </button>
        )}
        {check.question && (
          <>
            {check.again && <button onClick={() => onAnswer('record')}>Record again</button>}
            <button onClick={() => onAnswer(false)}>No</button>
            <button className="primary" onClick={() => onAnswer(true)}>
              Yes
            </button>
          </>
        )}
      </div>
    </div>
  )
}

const ZIBO: Record<Datalink['zibo'], string> = {
  on: 'Connected to Pro ATC by its script in X-Plane',
  off: 'Adds a small script to X-Plane (it needs the free XPPython3 plugin). HoppieBridge, if you have it, is set aside and put back when you disconnect',
  old: 'The script in X-Plane is from another version of Pro ATC: connect again to update it',
  clash: 'HoppieBridge was installed again and takes the same messages: connect again to set it aside',
  no_xppython3: 'Needs the free XPPython3 plugin in X-Plane',
  no_xplane: "X-Plane's folder was not found"
}

const TOLISS: Record<Datalink['toliss'], string> = {
  on: 'Connected to Pro ATC: in its own settings (ISCS), enter any code as the Hoppie logon. Until you disconnect, no program on this computer reaches the real Hoppie network, even with Pro ATC closed: disconnect before you uninstall it',
  off: "The ToLiss only knows Hoppie's server, and asks it securely. Its address is led to this computer by a line in Windows' hosts file, and Windows is told to trust a certificate made on this computer for Hoppie's name only. Windows asks for an administrator's permission",
  old: 'Connected by an older Pro ATC, which could not answer the ToLiss: connect again to add the certificate it needs',
  unavailable: 'Only on Windows'
}

/** The aircraft whose datalink can be led to Pro ATC, and the code to log on to. */
export function DatalinkAircraft({ datalink, send }: { datalink: Datalink; send: Send }) {
  const lead = (aircraft: 'zibo' | 'toliss', on: boolean) => send({ cmd: 'lead_aircraft', aircraft, on })
  const joined = datalink.zibo === 'on' || datalink.zibo === 'clash' || datalink.zibo === 'old'
  return (
    <>
      {datalink.on && (
        <Row
          label={datalink.unit ? `Logged on to ${datalink.unit}` : 'Not logged on'}
          hint={
            datalink.unit
              ? undefined
              : datalink.codes.length
                ? `In the aircraft, log on to ${datalink.codes.join(' or ')}. ${datalink.heard ? 'The aircraft is connected' : 'No aircraft has connected yet'}`
                : 'Start a flight in X-Plane to see the code to log on to'
          }
        >
          {null}
        </Row>
      )}
      <Row label="Zibo 737" hint={ZIBO[datalink.zibo]}>
        {datalink.zibo !== 'on' && (
          <button
            disabled={datalink.zibo === 'no_xplane' || datalink.zibo === 'no_xppython3'}
            onClick={() => lead('zibo', true)}
          >
            Connect
          </button>
        )}
        {joined && (
          <button className="ghost" onClick={() => lead('zibo', false)}>
            Disconnect
          </button>
        )}
      </Row>
      <Row
        label="ToLiss Airbus"
        hint={
          datalink.secure
            ? 'The ToLiss asked securely and could not be answered: connect again. If it keeps happening, use Report a problem'
            : TOLISS[datalink.toliss]
        }
      >
        {datalink.toliss !== 'on' && (
          <button disabled={datalink.toliss === 'unavailable'} onClick={() => lead('toliss', true)}>
            Connect
          </button>
        )}
        {(datalink.toliss === 'on' || datalink.toliss === 'old') && (
          <button className="ghost" onClick={() => lead('toliss', false)}>
            Disconnect
          </button>
        )}
      </Row>
    </>
  )
}

/** Words or figures for the numbers of a call, here and in the radio bar. */
export function NumbersChoice({ numbers, onNumbers }: { numbers: Numbers; onNumbers: (numbers: Numbers) => void }) {
  return (
    <Row
      label="Numbers in radio calls"
      hint={
        numbers === 'figures'
          ? 'Written as 119.1, 12,000 and FL240, here and in the radio bar. What is spoken stays the same'
          : 'Written as they are spoken: one one niner decimal one'
      }
    >
      <div className="segmented" role="radiogroup" aria-label="Numbers in radio calls">
        {NUMBERS.map((choice) => (
          <button
            key={choice.id}
            role="radio"
            aria-checked={numbers === choice.id}
            className={numbers === choice.id ? 'on' : ''}
            onClick={() => onNumbers(choice.id)}
          >
            {choice.label}
          </button>
        ))}
      </div>
    </Row>
  )
}

/** The two arrangements of the window. Both show the same things; the choice is kept on this device. */
export function LayoutChoice({ layout, onLayout }: { layout: Layout; onLayout: (layout: Layout) => void }) {
  return (
    <Row
      label="Layout"
      hint={
        layout === 'strip'
          ? 'Your flight as a strip across the top, the radio in the middle, your controllers on the right'
          : 'The radio and the flight in panels on the left, your controllers across the top'
      }
    >
      <div className="segmented" role="radiogroup" aria-label="Layout">
        {LAYOUTS.map((choice) => (
          <button
            key={choice.id}
            role="radio"
            aria-checked={layout === choice.id}
            className={layout === choice.id ? 'on' : ''}
            onClick={() => onLayout(choice.id)}
          >
            {choice.label}
          </button>
        ))}
      </div>
    </Row>
  )
}

export function SettingsDialog({
  engine,
  send,
  onClose,
  onKey,
  inApp,
  soundCheck,
  onAnswer,
  onCloseCheck,
  onNews,
  layout,
  onLayout,
  hotkeyActions
}: {
  engine: EngineState
  hotkeyActions: HotkeyAction[]
  send: Send
  onClose: () => void
  onKey: () => void
  /** False in a browser on another device, where the key and the model cannot be changed. */
  inApp: boolean
  soundCheck: SoundCheckEvent | null
  onAnswer: (heard: SoundCheckAnswer) => void
  onCloseCheck: () => void
  onNews: () => void
  /** How the window is arranged: kept on this device, not by the engine. */
  layout: Layout
  onLayout: (layout: Layout) => void
}) {
  const { values, options, capturing } = engine.settings
  const remote = engine.remote
  const change = (section: string, key: string, value: unknown): void =>
    send({ cmd: 'settings', changes: { [section]: { [key]: value } } })
  const cost = engine.cost
  const numbers = useNumbers()
  const othersShown = useOthersShown()
  const checking = soundCheck !== null && ['running', 'question', 'record'].includes(soundCheck.state)

  return (
    <div className="scrim" onClick={onClose}>
      <div className="dialog settings" onClick={(event) => event.stopPropagation()}>
        <div className="settings-head">
          <h2>Settings</h2>
          <button className="ghost" onClick={onClose}>
            Done
          </button>
        </div>

        <div className="settings-body">
          <h3>Window</h3>
          {inApp && (
            <Row label="What’s new" hint="The release notes of this version and the ones before it">
              <button onClick={onNews}>Show</button>
            </Row>
          )}
          <LayoutChoice layout={layout} onLayout={onLayout} />
          <NumbersChoice numbers={numbers} onNumbers={rememberNumbers} />

          <h3>Audio</h3>
          <Row label="Microphone" hint={missing(values.audio.input_name, options.inputs)}>
            <DeviceChoice
              chosen={values.audio.input_name}
              devices={options.inputs}
              onChoose={(name) => change('audio', 'input_name', name)}
            />
          </Row>
          <Row label="Speakers or headset" hint={missing(values.audio.output_name, options.outputs)}>
            <DeviceChoice
              chosen={values.audio.output_name}
              devices={options.outputs}
              onChoose={(name) => change('audio', 'output_name', name)}
            />
          </Row>
          <Row label="Radio effect" hint="Makes controllers sound like a VHF radio">
            <Toggle on={values.radio.enabled} onChange={(on) => change('radio', 'enabled', on)} />
          </Row>
          <Row
            label="Sound check"
            hint={
              engine.sound_check?.last ||
              'Plays each sound in turn and asks whether you heard it. Parked on the ground, or with X-Plane closed'
            }
          >
            <button
              disabled={Boolean(engine.sound_check?.running) || checking}
              onClick={() => send({ cmd: 'sound_check' })}
            >
              {checking ? 'Checking…' : 'Sound check'}
            </button>
          </Row>
          {soundCheck && <SoundCheckPanel check={soundCheck} onAnswer={onAnswer} onClose={onCloseCheck} />}

          <h3>Push-to-talk</h3>
          <Row
            label="Key or button"
            hint={
              capturing
                ? 'Press the key or joystick button now. Esc cancels.'
                : (values.ptt.key === 'none' ? 'No keyboard key' : `Keyboard: ${values.ptt.key}`) +
                  (values.ptt.joystick
                    ? ` · ${values.ptt.joystick}, button ${(values.ptt.joystick_button ?? 0) + 1}`
                    : '')
            }
          >
            <button
              className={capturing ? 'primary' : ''}
              disabled={capturing}
              onClick={() => send({ cmd: 'capture_ptt' })}
            >
              {capturing ? 'Listening…' : 'Change…'}
            </button>
            {values.ptt.joystick && values.ptt.key !== 'none' && !capturing && (
              <button
                className="ghost"
                title="Only the joystick button talks: the keyboard key is left to X-Plane"
                onClick={() => change('ptt', 'key', 'none')}
              >
                Remove key
              </button>
            )}
            {values.ptt.joystick && !capturing && (
              <button className="ghost" onClick={() => send({ cmd: 'clear_joystick' })}>
                Remove joystick
              </button>
            )}
          </Row>
          {options.joysticks.length === 0 && <div className="setting-hint">No joystick or yoke detected.</div>}

          {inApp && engine.hotkeys && (
            <HotkeySettings
              hotkeys={engine.hotkeys}
              actions={hotkeyActions}
              ready={engine.ready && !capturing}
              unheard={(engine.computer ?? []).find((check) => check.id === 'keyboard' && check.ok === false)?.text}
              send={send}
            />
          )}

          <h3>Copilot</h3>
          <Row
            label="Copilot on the radio"
            hint="Reads instructions back for you, or also tunes hand-offs and checks in with the next controller"
          >
            <select value={values.atc.copilot} onChange={(e) => change('atc', 'copilot', e.target.value)}>
              <option value="off">Off</option>
              <option value="readbacks">Readbacks</option>
              <option value="full">Readbacks, tuning and check-ins</option>
            </select>
          </Row>
          <Row label="Tune hand-offs automatically" hint="After you read the frequency back">
            <Toggle on={values.sim.auto_tune} onChange={(on) => change('sim', 'auto_tune', on)} />
          </Row>
          <Row label="Let the app tune the radio" hint="Clicking a frequency sets it on your COM radio">
            <Toggle on={values.sim.allow_tuning} onChange={(on) => change('sim', 'allow_tuning', on)} />
          </Row>
          <Row
            label="Silence X-Plane's own ATIS"
            hint="Only Pro ATC's ATIS is heard. X-Plane's is switched back on when Pro ATC closes"
          >
            <Toggle on={values.sim.quiet_atis} onChange={(on) => change('sim', 'quiet_atis', on)} />
          </Row>

          <h3>Controllers</h3>
          <Row label="Holding before the approach" hint="You can always ask for a hold">
            <select value={values.atc.holding} onChange={(e) => change('atc', 'holding', e.target.value)}>
              <option value="never">Only on request</option>
              <option value="sometimes">Sometimes</option>
              <option value="always">Always</option>
            </select>
          </Row>
          <Row
            label="Listen to the second radio"
            hint="An ATIS on the COM you are not transmitting on is heard too, when the aircraft's audio panel has it on"
          >
            <Toggle on={values.atc.second_radio} onChange={(on) => change('atc', 'second_radio', on)} />
          </Row>
          <Row
            label="Radios need power"
            hint="A radio that is switched off or has no electrical power is silent. Switch this off if an aircraft's radios stay silent when they should not"
          >
            <Toggle on={values.atc.radio_power} onChange={(on) => change('atc', 'radio_power', on)} />
          </Row>
          <Row
            label="Real-world runways"
            hint="Use the runways the real airport is using now. On real weather, from its digital ATIS (about 75 US airports; only the airport's code is sent, to atis.info). With real-world traffic on, anywhere, from the real aircraft seen landing and departing there"
          >
            <Toggle on={values.atc.real_atis} onChange={(on) => change('atc', 'real_atis', on)} />
          </Row>
          <Row label="Other traffic" hint="Traffic calls and runway sequencing against X-Plane's AI aircraft">
            <Toggle on={values.atc.traffic} onChange={(on) => change('atc', 'traffic', on)} />
          </Row>
          <Row
            label="Real-world traffic"
            hint="Real aircraft around you on a live map, seen by the controllers, who fit you in among them. They are on the map and on the radio only: nothing is added to the sim. Off by default: your sim position, rounded to about six miles, is sent to adsb.lol every 15 to 60 seconds. With Real-world runways on and a flight plan loaded, so is the position of your destination airport, to read its runways from the aircraft landing there. Nothing else is sent. Without a key adsb.lol answers 500 times a day."
          >
            <Toggle on={values.atc.real_traffic} onChange={(on) => change('atc', 'real_traffic', on)} />
          </Row>
          <Row
            label="Chatter from other aircraft"
            hint="Other flights heard on the frequency. With Real-world traffic on they are the real aircraft around you, heard as each is seen to act; otherwise they are invented. Sound only: they are not in the sim"
          >
            <Toggle
              on={values.atc.chatter !== 'off'}
              onChange={(on) => change('atc', 'chatter', on ? 'some' : 'off')}
            />
          </Row>
          {values.atc.chatter !== 'off' && (
            <Row
              label="How much chatter"
              hint="Invented chatter comes twice as often on Busy. With Real-world traffic on, the real aircraft decide how many calls there are, and this sets how close together they can come: 20 seconds apart on Some, 8 on Busy. On a busy frequency, Busy lets you hear more of them"
            >
              <select value={values.atc.chatter} onChange={(e) => change('atc', 'chatter', e.target.value)}>
                <option value="some">Some</option>
                <option value="busy">Busy</option>
              </select>
            </Row>
          )}
          {values.atc.chatter !== 'off' && (
            <Row
              label="Other aircraft in the radio log"
              hint={
                othersShown
                  ? 'What they say is written in the log too, smaller and fainter than your own calls'
                  : 'They are heard, and not written: the log holds only your own conversation'
              }
            >
              <Toggle on={othersShown} onChange={rememberOthersShown} />
            </Row>
          )}

          <h3>Datalink (CPDLC)</h3>
          <Row
            label="Controllers by text"
            hint="The centre answers on the aircraft's own datalink screens, and writes levels and frequencies there instead of saying them. All on this computer: no account, and nothing is sent to a network"
          >
            <Toggle on={values.atc.datalink} onChange={(on) => change('atc', 'datalink', on)} />
          </Row>
          {inApp && engine.datalink && <DatalinkAircraft datalink={engine.datalink} send={send} />}

          <h3>Voices</h3>
          <Row
            label="Voice engine"
            hint="Phonon is on trial: the controller starts speaking sooner. Its voices are downloaded the first time"
          >
            <select value={values.tts.engine} onChange={(e) => change('tts', 'engine', e.target.value)}>
              <option value="kokoro">Kokoro</option>
              <option value="phonon">Phonon (trial)</option>
            </select>
          </Row>
          <Row
            label="A voice for each controller"
            hint="British voices in the UK, American in the US and Canada. Off: one voice for all"
          >
            <Toggle on={values.tts.vary_voices} onChange={(on) => change('tts', 'vary_voices', on)} />
          </Row>
          {values.tts.vary_voices && values.tts.engine === 'kokoro' && (
            <Row
              label="Local accents"
              hint="Controllers in France, Spain and Latin America, Portugal and Brazil, Italy, India, Japan and China speak English with the local accent"
            >
              <Toggle on={values.tts.local_accents} onChange={(on) => change('tts', 'local_accents', on)} />
            </Row>
          )}
          <Row
            label="Processor cores for speech"
            hint="Making a controller's voice takes the processor for a second or two at each sentence. Fewer cores leave more to X-Plane and take a little longer: with 4, about 0.8 seconds more than with all of 16"
          >
            <select value={values.tts.threads} onChange={(e) => change('tts', 'threads', Number(e.target.value))}>
              {[...new Set([1, 2, 4, 6, 8, values.tts.threads])]
                .filter((cores) => cores > 0)
                .sort((a, b) => a - b)
                .map((cores) => (
                  <option key={cores} value={cores}>
                    {cores}
                  </option>
                ))}
              <option value={0}>All</option>
            </select>
          </Row>
          {(
            [
              ['voice', values.tts.vary_voices ? 'Controllers (when not varied)' : 'Controllers'],
              ['atis_voice', 'ATIS'],
              ['pilot_voice', 'Copilot and typed calls']
            ] as const
          ).map(([key, label]) => (
            <Row key={key} label={label}>
              <select value={values.tts[key]} onChange={(e) => change('tts', key, e.target.value)}>
                {(options.voices.length ? options.voices : [values.tts[key]]).map((voice) => (
                  <option key={voice} value={voice}>
                    {voiceName(voice)}
                  </option>
                ))}
              </select>
            </Row>
          ))}
          <Row label="Speaking speed" hint={`${values.tts.speed.toFixed(2)}×`}>
            <input
              type="range"
              min="0.8"
              max="1.5"
              step="0.05"
              defaultValue={values.tts.speed}
              onMouseUp={(e) => change('tts', 'speed', Number((e.target as HTMLInputElement).value))}
              onKeyUp={(e) => change('tts', 'speed', Number((e.target as HTMLInputElement).value))}
            />
          </Row>
          <Row label="Read my typed and clicked calls aloud">
            <Toggle on={values.tts.speak_pilot_text} onChange={(on) => change('tts', 'speak_pilot_text', on)} />
          </Row>

          <h3>Language model</h3>
          {inApp && <LanguageModel engine={engine} send={send} onKey={onKey} />}
          <Row
            label="Spent this session"
            hint={`${cost.calls} requests · ${(cost.prompt_tokens + cost.completion_tokens).toLocaleString('en-US')} tokens`}
          >
            <span className="mono">${cost.cost.toFixed(4)}</span>
            <button className="ghost" onClick={() => send({ cmd: 'reset_cost' })}>
              Reset
            </button>
          </Row>

          {inApp && remote && (
            <>
              <h3>Phone or tablet</h3>
              <Row
                label="Show this screen on another device"
                hint={
                  remote.available
                    ? 'On the same network only. Windows may ask to allow the connection the first time'
                    : 'Available in the installed app'
                }
              >
                <Toggle on={values.remote.enabled} onChange={(on) => change('remote', 'enabled', on)} />
              </Row>
              {remote.enabled && remote.running && (
                <>
                  <Row
                    label="Open in the device's browser"
                    hint="Anyone on your network can see what this view shows, so it shows less than the app and cannot use this computer's microphone"
                  >
                    <span className="mono remote-url">{remote.url}</span>
                  </Row>
                  <Row
                    label="Pair a device"
                    hint={
                      remote.code
                        ? `Enter this code on the device. It works once, for ${Math.max(1, Math.ceil(remote.pairing_s / 60))} more minute${remote.pairing_s > 60 ? 's' : ''}`
                        : 'A new code, good for one device for five minutes'
                    }
                  >
                    {remote.code ? (
                      <span className="mono remote-code">{remote.code}</span>
                    ) : (
                      <button className="ghost" onClick={() => send({ cmd: 'pair_device' })}>
                        Pair a device
                      </button>
                    )}
                  </Row>
                  <Row
                    label="Paired devices"
                    hint="Each must pair again after 30 days. Forget them all if a device is lost or no longer yours"
                  >
                    <span className="mono">{remote.devices}</span>
                    <button
                      className="ghost"
                      disabled={remote.devices === 0}
                      onClick={() => send({ cmd: 'forget_devices' })}
                    >
                      Forget all
                    </button>
                  </Row>
                </>
              )}
            </>
          )}

          {engine.computer && engine.computer.length > 0 && (
            <>
              <h3>This computer</h3>
              <ComputerChecklist checks={engine.computer} />
            </>
          )}
        </div>
      </div>
    </div>
  )
}
