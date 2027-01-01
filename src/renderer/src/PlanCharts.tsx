import { useEffect, useRef, useState } from 'react'
import type { PDFDocumentProxy } from 'pdfjs-dist'
import type { ChartAirport, ChartPage, Charts, Command, FaaChart } from '../../shared/protocol'
import { chartGroups, chartSearch, cycleNote, findChart, noCharts, type Shown } from './charts'
import { openPdf } from './pdf'

const ZOOMS = [1, 1.25, 1.5, 2, 2.5, 3, 4]
const MAX_PIXELS = 16_000_000 // a tablet's browser draws nothing on a larger canvas
const NIGHT_KEY = 'proatc.charts.night'

function readNight(): boolean {
  try {
    return localStorage.getItem(NIGHT_KEY) === '1'
  } catch {
    return false
  }
}

/** One page of a PDF, as wide as the space it has times the zoom. */
function Page({ pdf, number, zoom, turn }: { pdf: PDFDocumentProxy; number: number; zoom: number; turn: number }) {
  const holder = useRef<HTMLDivElement | null>(null)
  const [width, setWidth] = useState(0)
  const [failed, setFailed] = useState(false)
  useEffect(() => {
    const element = holder.current?.parentElement
    if (!element) return
    const observer = new ResizeObserver(() => setWidth(element.clientWidth))
    observer.observe(element)
    return () => observer.disconnect()
  }, [])
  useEffect(() => {
    if (!width) return
    let ended = false
    let cancel = (): void => undefined
    const draw = async (): Promise<void> => {
      const page = await pdf.getPage(number)
      if (ended) return
      const rotation = (page.rotate + turn) % 360
      const size = page.getViewport({ scale: 1, rotation })
      const shown = (width / size.width) * zoom
      const most = Math.sqrt(MAX_PIXELS / (size.width * size.height))
      const viewport = page.getViewport({
        scale: Math.min(shown * (window.devicePixelRatio || 1), most),
        rotation
      })
      // Drawn on a canvas of its own, and shown when it is done: the page before stays until then.
      const canvas = document.createElement('canvas')
      canvas.width = Math.floor(viewport.width)
      canvas.height = Math.floor(viewport.height)
      canvas.style.width = `${Math.floor(size.width * shown)}px`
      const drawing = page.render({ canvas, viewport })
      cancel = () => drawing.cancel()
      await drawing.promise
      // eslint-disable-next-line @typescript-eslint/no-unnecessary-condition -- ended while it was drawn
      if (!ended) holder.current?.replaceChildren(canvas)
    }
    draw().then(
      () => !ended && setFailed(false),
      () => !ended && setFailed(true)
    )
    return () => {
      ended = true
      cancel()
    }
  }, [pdf, number, zoom, turn, width])
  return (
    <>
      {failed && <p>This page could not be drawn.</p>}
      <div ref={holder} className="chart-page" />
    </>
  )
}

function Viewer({
  chart,
  shown,
  page,
  send,
  onSheet,
  onBack
}: {
  chart: FaaChart
  shown: Shown
  /** The file the engine sent last: this chart's, or still another one's. */
  page: ChartPage | null
  send: (command: Command) => void
  onSheet: (sheet: number) => void
  onBack: () => void
}) {
  const file = chart.files[Math.min(shown.sheet, chart.files.length - 1)] ?? ''
  const here = page?.file === file ? page : null
  const data = here?.pdf
  const [opened, setOpened] = useState<{ data: string; pdf: PDFDocumentProxy } | null>(null)
  const [broken, setBroken] = useState<string | null>(null)
  const [number, setNumber] = useState(1)
  const [zoom, setZoom] = useState(0)
  const [turn, setTurn] = useState(0)
  const [night, setNight] = useState(readNight)
  const have = Boolean(data)
  useEffect(() => {
    setNumber(1)
    if (!have) send({ cmd: 'chart_page', ident: shown.ident, file })
    // Asked for once for each file: an answer that is a refusal is asked again by hand.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [file, shown.ident])
  useEffect(() => {
    if (!data) return
    let ended = false
    let close = (): void => undefined
    openPdf(data).then(
      ({ task, pdf }) => {
        close = () => void task.destroy()
        if (ended) close()
        else setOpened({ data, pdf })
      },
      () => !ended && setBroken(data)
    )
    return () => {
      ended = true
      close()
    }
  }, [data])
  const pdf = opened && opened.data === data ? opened.pdf : null
  const pages = pdf?.numPages ?? 1
  const sheets = chart.files.length
  const back = (): void => (number > 1 ? setNumber(number - 1) : onSheet(shown.sheet - 1))
  const on = (): void => (number < pages ? setNumber(number + 1) : onSheet(shown.sheet + 1))
  const toggleNight = (): void => {
    setNight(!night)
    try {
      localStorage.setItem(NIGHT_KEY, night ? '0' : '1')
    } catch {
      // Without storage the choice lasts until the window closes.
    }
  }
  return (
    <div className="chart-viewer">
      <div className="chart-bar">
        <button className="ghost chart-back" onClick={onBack}>
          Charts
        </button>
        <strong>
          {shown.ident} · {chart.name}
        </strong>
        {(sheets > 1 || pages > 1) && (
          <span className="chart-sheets">
            <button
              className="ghost"
              aria-label="Page before"
              disabled={shown.sheet === 0 && number === 1}
              onClick={back}
            >
              ‹
            </button>
            {sheets > 1 ? `${shown.sheet + 1} of ${sheets}` : `${number} of ${pages}`}
            <button
              className="ghost"
              aria-label="Next page"
              disabled={shown.sheet >= sheets - 1 && number >= pages}
              onClick={on}
            >
              ›
            </button>
          </span>
        )}
        <button className="ghost" title="A quarter turn" onClick={() => setTurn((turn + 90) % 360)}>
          Turn
        </button>
        <button className="ghost" aria-pressed={night} title="White on black" onClick={toggleNight}>
          Night
        </button>
        <button className="ghost" aria-label="Smaller" disabled={zoom === 0} onClick={() => setZoom(zoom - 1)}>
          −
        </button>
        <button
          className="ghost"
          aria-label="Larger"
          disabled={zoom === ZOOMS.length - 1}
          onClick={() => setZoom(zoom + 1)}
        >
          +
        </button>
      </div>
      <div className={`chart-paper${night ? ' night' : ''}`}>
        {here?.error ? (
          <p>
            {here.error}{' '}
            <button className="link" onClick={() => send({ cmd: 'chart_page', ident: shown.ident, file })}>
              Try again
            </button>
          </p>
        ) : broken !== null && broken === data ? (
          <p>This chart could not be opened.</p>
        ) : pdf ? (
          <Page pdf={pdf} number={number} zoom={ZOOMS[zoom] ?? 1} turn={turn} />
        ) : (
          <p>Loading the chart…</p>
        )}
      </div>
    </div>
  )
}

function Airport({
  airport,
  shown,
  searching,
  filter,
  onShow
}: {
  airport: ChartAirport
  shown: Shown | null
  searching: boolean
  /** The words looked for in the titles: none, when only an airport is. */
  filter: string
  onShow: (shown: Shown) => void
}) {
  const [all, setAll] = useState(false)
  const none = noCharts(airport)
  const entry = (chart: FaaChart, key: string, note?: string) => (
    <button
      key={key}
      className="chart-entry"
      aria-current={shown?.ident === airport.ident && shown.name === chart.name}
      onClick={() => onShow({ ident: airport.ident, name: chart.name, sheet: 0 })}
    >
      {chart.name}
      {note && <small>{note}</small>}
    </button>
  )
  const groups = searching || all ? chartGroups(airport, filter) : []
  return (
    <section>
      <h3>
        {airport.role} · <span className="mono">{airport.ident}</span>
      </h3>
      {none && <p>{none}</p>}
      {!none &&
        !searching &&
        airport.needed.map((need, index) => {
          const listed = need.chart === undefined ? undefined : airport.charts[need.chart]
          return listed ? entry(listed, `needed${index}`, need.note) : <p key={index}>{need.note}</p>
        })}
      {groups.map(([title, charts]) => (
        <div key={title}>
          <h4>{title}</h4>
          {charts.map((chart) => entry(chart, `${chart.kind}${chart.name}`))}
        </div>
      ))}
      {!none && !searching && (
        <button className="link" onClick={() => setAll(!all)}>
          {all ? 'Only those of this flight' : `All ${airport.charts.length} charts`}
        </button>
      )}
    </section>
  )
}

/** The FAA's charts of the flight's airports in the United States: those the flight needs first, and all of them. */
export function PlanCharts({
  chartsId,
  charts,
  page,
  connected,
  send
}: {
  /** Names what the flight needs charts for: they are asked for again when it changes. */
  chartsId: string
  charts: Charts | null
  page: ChartPage | null
  connected: boolean
  send: (command: Command) => void
}) {
  const [shown, setShown] = useState<Shown | null>(null)
  const [filter, setFilter] = useState('')
  const [refused, setRefused] = useState<Charts | null>(null) // the refusal "Try again" was pressed on
  const ask = connected && charts?.id !== chartsId
  useEffect(() => {
    if (ask) send({ cmd: 'charts' })
  }, [ask, chartsId, send])
  if (charts?.error && charts !== refused)
    return (
      <p>
        {charts.error}{' '}
        <button
          className="link"
          onClick={() => {
            setRefused(charts)
            send({ cmd: 'charts' })
          }}
        >
          Try again
        </button>
      </p>
    )
  if (!charts?.airports) return <p>Loading the charts…</p>
  const chart = findChart(charts, shown)
  const note = cycleNote(charts)
  const searching = filter.trim() !== ''
  const found = chartSearch(charts.airports, filter)
  // An airport looked for by its code is listed even with no charts: it says why it has none.
  const listed = found.airports.filter((airport) => !found.title || chartGroups(airport, found.title).length > 0)
  return (
    <div className={`charts${chart ? ' viewing' : ''}`}>
      <div className="chart-list">
        <input
          type="search"
          placeholder="Find a chart, e.g. ILS RWY 16"
          aria-label="Find a chart"
          value={filter}
          onChange={(event) => setFilter(event.target.value)}
        />
        {note && (
          <div className="plan-warning" role="note">
            {note}
          </div>
        )}
        {!listed.length && (
          <p>
            No chart of that name. The charts here are those of the airports of this flight:{' '}
            {charts.airports.map((airport) => airport.ident).join(', ')}.
          </p>
        )}
        {listed.map((airport) => (
          <Airport
            key={`${airport.role}${airport.ident}`}
            airport={airport}
            shown={shown}
            searching={searching}
            filter={found.title}
            onShow={setShown}
          />
        ))}
        <p className="chart-source">
          Charts of the FAA, cycle {charts.cycle}. For flight simulation only, not for real navigation.
        </p>
      </div>
      {chart && shown ? (
        <Viewer
          key={`${shown.ident}${shown.name}`}
          chart={chart}
          shown={shown}
          page={page}
          send={send}
          onSheet={(sheet) => setShown({ ...shown, sheet })}
          onBack={() => setShown(null)}
        />
      ) : (
        <div className="chart-viewer chart-none">Choose a chart from the list.</div>
      )}
    </div>
  )
}
