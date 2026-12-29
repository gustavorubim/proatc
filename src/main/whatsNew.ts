// What a new version brings, shown once after an upgrade: the notes of the releases on GitHub, those of every version
// since the one used last. Kept apart from the windows, so that it can be tested.

import { existsSync, readFileSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import type { ReleaseNote, WhatsNew } from '../shared/protocol'

const RELEASES = 'https://api.github.com/repos/gustavorubim/proatc/releases?per_page=50'
const WAIT_MS = 15000
/** After a long time without an update, the newest ones: the rest are a click away on GitHub. */
const MOST = 10
/** Asked for in the settings: this version and the few before it. */
const RECENT = 5

/** The project's own pictures, the only ones the notes may show. */
const PICTURES = 'https://raw.githubusercontent.com/gustavorubim/proatc/'
const PICTURE_TYPES = new Set(['image/png', 'image/jpeg', 'image/gif', 'image/webp'])
const PICTURE_MOST = 8_000_000

type Fetch = (url: string, init: RequestInit) => Promise<Response>

const VERSION = /^v?(\d+)\.(\d+)\.(\d+)$/

/** Below 0 when `a` is the older version, above 0 when it is the newer. */
export function compareVersions(a: string, b: string): number {
  const [one, other] = [a, b].map((version) => (VERSION.exec(version) ?? []).slice(1).map(Number))
  for (let part = 0; part < 3; part += 1) {
    const difference = (one?.[part] ?? 0) - (other?.[part] ?? 0)
    if (difference) return difference
  }
  return 0
}

/** The published releases in what GitHub answered, the newest first. What is not a release is left out. */
export function readReleases(found: unknown): ReleaseNote[] {
  if (!Array.isArray(found)) throw new Error('not a list of releases')
  return found
    .flatMap((entry: unknown) => {
      const { tag_name, body, published_at, draft, prerelease } = (entry ?? {}) as Record<string, unknown>
      if (draft || prerelease || typeof tag_name !== 'string' || !VERSION.test(tag_name)) return []
      if (typeof body !== 'string' || !body.trim()) return []
      const date = typeof published_at === 'string' ? published_at.slice(0, 10) : ''
      return [{ version: tag_name.replace(/^v/, ''), date, body }]
    })
    .sort((a, b) => compareVersions(b.version, a.version))
}

/** A picture of the notes as a `data:` address, or null: the page itself may load nothing from outside. */
export async function readPicture(address: unknown, fetch: Fetch): Promise<string | null> {
  try {
    const url = new URL(String(address)).href // with every ".." worked out
    if (!url.startsWith(PICTURES)) return null
    const answer = await fetch(url, { redirect: 'error', signal: AbortSignal.timeout(WAIT_MS) })
    const type = answer.headers.get('content-type')?.split(';')[0]?.trim() ?? ''
    if (!answer.ok || !PICTURE_TYPES.has(type)) return null
    const bytes = Buffer.from(await answer.arrayBuffer())
    return bytes.length > PICTURE_MOST ? null : `data:${type};base64,${bytes.toString('base64')}`
  } catch {
    return null
  }
}

export interface News {
  /** What to show without being asked: null when nothing is new, or when it cannot be read now. */
  afterUpgrade: () => Promise<WhatsNew | null>
  /** This version and the ones before it, whenever it is asked for: null when it cannot be read. */
  recent: () => Promise<WhatsNew | null>
  /** The person has closed the window: it does not come back until the next version. */
  seen: () => void
}

/**
 * `folder` is the app's data folder, looked at before the engine makes its own in it: a computer the app has never run
 * on is told nothing, one that had a version from before this window is told of this version. `installed` is false from
 * source and in the tests, which may share the folder of the installed app: nothing opens by itself or is written then.
 */
export function createNews(folder: string, version: string, fetch: Fetch, installed = true): News {
  const file = join(folder, 'version.json')
  const usedBefore = existsSync(join(folder, 'engine'))
  let last: string | null = null
  try {
    const kept = (JSON.parse(readFileSync(file, 'utf8')) as { seen?: unknown } | null)?.seen
    if (typeof kept === 'string' && VERSION.test(kept)) last = kept
  } catch {
    // None kept, or not to be read: taken for a version from before this window.
  }

  const seen = (): void => {
    last = version
    if (!installed) return
    try {
      writeFileSync(file, JSON.stringify({ seen: version }))
    } catch {
      // Not kept: it is shown once more next time.
    }
  }
  // The first version here, or an older one put back: nothing is new, and the next upgrade counts from this one.
  if (last ? compareVersions(version, last) < 0 : !usedBefore) seen()

  const read = async (): Promise<ReleaseNote[]> => {
    const answer = await fetch(RELEASES, {
      headers: { Accept: 'application/vnd.github+json' },
      signal: AbortSignal.timeout(WAIT_MS)
    })
    if (!answer.ok) throw new Error(`GitHub answered ${answer.status}`)
    return readReleases(await answer.json()).filter((note) => compareVersions(note.version, version) <= 0)
  }

  return {
    seen,
    afterUpgrade: async () => {
      const since = last
      if (!installed || since === version) return null
      try {
        const notes = (await read()).filter((note) =>
          since ? compareVersions(note.version, since) > 0 : note.version === version
        )
        // Until its own are out, the older ones alone would pass for what is new in it.
        return notes[0]?.version === version ? { version, since, notes: notes.slice(0, MOST) } : null
      } catch (error) {
        console.error('release notes not read:', error) // offline: asked for again at the next start
        return null
      }
    },
    recent: async () => {
      try {
        return { version, since: null, notes: (await read()).slice(0, RECENT) }
      } catch (error) {
        console.error('release notes not read:', error)
        return null
      }
    }
  }
}
