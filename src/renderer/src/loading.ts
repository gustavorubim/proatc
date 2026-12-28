// How far start-up has got, for the window's loading bar. Two parts, both measured, never timed:
// - the set-up before the engine runs (the app's own step: `uv sync`), which on a first run or after an update
//   downloads Python and the speech libraries. uv prints a line when each large download starts, with its size,
//   and another when it has finished;
// - the engine's own steps, which it sends as `loading` messages (startup.py).
// The lines themselves are never shown: they are in the engine's log.

export interface Loading {
  /** Large downloads uv has announced and not yet finished: name -> bytes. */
  pending: Record<string, number>
  /** Those finished: the window is passed every line again when it opens. */
  finished: string[]
  /** Bytes of every download announced, and of those finished. */
  total: number
  done: number
  /** The engine's own percentage, once it has sent one. */
  engine: number | null
  /** What the engine's own step downloads, in MB; 0 when it downloads nothing. */
  downloadMb: number
  /** What the bar shows. It never goes back, though more downloads may be announced. */
  percent: number
}

export const initialLoading: Loading = {
  pending: {},
  finished: [],
  total: 0,
  done: 0,
  engine: null,
  downloadMb: 0,
  percent: 0
}

/** The share of the bar the set-up's downloads take, when there are any. */
export const SETUP_SHARE = 40

const UNITS: Record<string, number> = { B: 1, KiB: 1024, MiB: 1024 ** 2, GiB: 1024 ** 3 }
const STARTED = /^Downloading (.+) \(([\d.]+)\s?(B|KiB|MiB|GiB)\)$/
const FINISHED = /^Downloaded (.+)$/

function percentOf(loading: Loading): number {
  const engine = loading.engine ?? 0
  if (!loading.total) return engine
  // Once the engine runs, the set-up is over, whatever uv did not say.
  const setup = loading.engine !== null ? 1 : loading.done / loading.total
  return SETUP_SHARE * setup + ((100 - SETUP_SHARE) * engine) / 100
}

function settled(loading: Loading): Loading {
  const percent = Math.min(100, Math.max(loading.percent, Math.floor(percentOf(loading))))
  return { ...loading, percent }
}

/** One line of the engine's output, as the app's main process passes it on. */
export function withLine(loading: Loading, line: string): Loading {
  const text = line.trim()
  const started = STARTED.exec(text)
  if (started) {
    const [, name = '', size, unit = ''] = started
    if (name in loading.pending || loading.finished.includes(name)) return loading
    const bytes = Number(size) * (UNITS[unit] ?? 1)
    return settled({ ...loading, pending: { ...loading.pending, [name]: bytes }, total: loading.total + bytes })
  }
  const finished = FINISHED.exec(text)
  if (finished) {
    const name = finished[1] ?? ''
    // uv may name a download a little differently when it ends ("cpython-3.12.8 (download)").
    const key = Object.keys(loading.pending).find(
      (pending) => pending === name || pending.startsWith(name) || name.startsWith(pending)
    )
    if (key === undefined) return loading
    const { [key]: bytes = 0, ...pending } = loading.pending
    return settled({ ...loading, pending, finished: [...loading.finished, key], done: loading.done + bytes })
  }
  return loading
}

/** The engine's own percentage (a `loading` message). */
export function withEngine(loading: Loading, percent: number, downloadMb = 0): Loading {
  const engine = Math.min(100, Math.max(loading.engine ?? 0, percent))
  return settled({ ...loading, engine, downloadMb })
}

/** What is being downloaded now, in MB, for the line under the bar: the set-up's libraries, then the engine's models. */
export function downloadMb(loading: Loading): number {
  if (loading.engine !== null) return loading.downloadMb
  return Object.keys(loading.pending).length ? loading.total / 1e6 : 0
}
