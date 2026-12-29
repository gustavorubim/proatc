// The window with the release notes: once after an upgrade, never on a first run, and again when it could not be read.

import { mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { compareVersions, createNews, type News, readPicture, readReleases } from './whatsNew'

const release = (version: string, more: Record<string, unknown> = {}): Record<string, unknown> => ({
  tag_name: `v${version}`,
  published_at: '2026-12-29T14:43:40Z',
  body: `Notes of ${version}`,
  draft: false,
  prerelease: false,
  ...more
})
// Not in order, as nobody promises that they are.
const PUBLISHED = [
  release('0.9.1'),
  release('0.11.0'),
  release('0.10.0'),
  release('0.12.0'),
  release('0.13.0', { draft: true }),
  release('0.9.2', { prerelease: true }),
  release('0.9.0')
]

let folder: string
let asked: string[]
const github = (url: string): Promise<Response> => {
  asked.push(url)
  return Promise.resolve(Response.json(PUBLISHED))
}
const offline = (): Promise<Response> => Promise.reject(new Error('offline'))
const start = (version: string, fetch = github): News => createNews(folder, version, fetch)
const shown = async (news: News): Promise<string[] | undefined> =>
  (await news.afterUpgrade())?.notes.map((note) => note.version)
const usedBefore = (): void => mkdirSync(join(folder, 'engine'))

beforeEach(() => {
  folder = mkdtempSync(join(tmpdir(), 'proatc-news-'))
  asked = []
  vi.spyOn(console, 'error').mockImplementation(() => undefined)
})
afterEach(() => {
  rmSync(folder, { recursive: true, force: true })
  vi.restoreAllMocks()
})

describe('after an upgrade', () => {
  it('shows every version since the last one used, the newest first, and only once', async () => {
    start('0.9.1') // the first run
    const news = start('0.12.0')
    expect(await shown(news)).toEqual(['0.12.0', '0.11.0', '0.10.0'])
    expect((await news.afterUpgrade())?.since).toBe('0.9.1')
    news.seen()
    expect(await shown(news)).toBeUndefined()
    expect(await shown(start('0.12.0'))).toBeUndefined()
  })

  it('comes back at the next start until the window has been closed', async () => {
    start('0.11.0')
    expect(await shown(start('0.12.0'))).toEqual(['0.12.0'])
    expect(await shown(start('0.12.0'))).toEqual(['0.12.0'])
  })

  it('shows this version alone to someone who had one from before this window', async () => {
    usedBefore()
    const news = start('0.12.0')
    expect(await shown(news)).toEqual(['0.12.0'])
    expect((await news.afterUpgrade())?.since).toBeNull()
  })

  it('shows nothing on the first run, and asks nobody', async () => {
    expect(await shown(start('0.12.0'))).toBeUndefined()
    usedBefore() // the engine has made its folder since
    expect(await shown(start('0.12.0'))).toBeUndefined()
    expect(asked).toEqual([])
  })

  it('shows nothing when an older version is put back, and the next upgrade again', async () => {
    start('0.12.0')
    expect(await shown(start('0.11.0'))).toBeUndefined()
    expect(await shown(start('0.12.0'))).toEqual(['0.12.0'])
  })

  it.each([
    ['offline', offline],
    ['refused', () => Promise.resolve(new Response('slow down', { status: 403 }))],
    ['not a list', () => Promise.resolve(Response.json({ message: 'moved' }))],
    ['this version not out yet', () => Promise.resolve(Response.json([release('0.11.1'), release('0.11.0')]))]
  ])('stays quiet when the notes cannot be had (%s), and shows them the next time', async (_name, fetch) => {
    start('0.11.0')
    expect(await shown(start('0.12.0', fetch))).toBeUndefined()
    expect(await shown(start('0.12.0'))).toEqual(['0.12.0'])
  })

  it.each(['', '{', 'null', '{"seen": 7}', '{"seen": "../x"}'])(
    'reads nothing into a damaged file: %s',
    async (text) => {
      usedBefore()
      writeFileSync(join(folder, 'version.json'), text)
      const news = start('0.12.0')
      expect(await shown(news)).toEqual(['0.12.0'])
      news.seen()
      expect(JSON.parse(readFileSync(join(folder, 'version.json'), 'utf8'))).toEqual({ seen: '0.12.0' })
    }
  )

  it('opens nothing and writes nothing from source, which may share the folder of the installed app', async () => {
    start('0.11.0')
    const kept = readFileSync(join(folder, 'version.json'), 'utf8')
    for (const version of ['0.10.0', '0.12.0']) {
      const news = createNews(folder, version, github, false)
      expect(await shown(news)).toBeUndefined()
      news.seen()
      expect(readFileSync(join(folder, 'version.json'), 'utf8')).toBe(kept)
      expect((await news.recent())?.notes[0]?.version).toBe(version)
    }
  })

  it('shows no more than ten after a long time', async () => {
    start('0.1.0')
    const many = Array.from({ length: 30 }, (_, at) => release(`0.${at + 1}.0`))
    const found = await shown(start('0.30.0', () => Promise.resolve(Response.json(many))))
    expect(found).toHaveLength(10)
    expect(found?.[0]).toBe('0.30.0')
  })
})

describe('asked for in the settings', () => {
  it('gives this version and the ones before it, none that is newer', async () => {
    expect((await start('0.11.0').recent())?.notes.map((note) => note.version)).toEqual([
      '0.11.0',
      '0.10.0',
      '0.9.1',
      '0.9.0'
    ])
    expect(await start('0.11.0', offline).recent()).toBeNull()
  })
})

describe('what GitHub says', () => {
  it('compares versions as numbers', () => {
    expect(['0.10.0', '0.9.1', '1.0.0', '0.9.10'].sort(compareVersions)).toEqual(['0.9.1', '0.9.10', '0.10.0', '1.0.0'])
    expect(compareVersions('v0.9.1', '0.9.1')).toBe(0)
  })

  it('leaves out what is not a release with notes', () => {
    const odd = [
      null,
      7,
      {},
      release('0.1.0', { body: null }),
      release('0.1.0', { body: '  ' }),
      { tag_name: 'nightly' }
    ]
    expect(readReleases([...odd, release('0.2.0', { published_at: null })])).toEqual([
      { version: '0.2.0', date: '', body: 'Notes of 0.2.0' }
    ])
  })
})

describe('a picture of the notes', () => {
  const OURS = 'https://raw.githubusercontent.com/gustavorubim/proatc/v0.63.0/docs/scroll-bars.png'
  const png = (type = 'image/png', size = 3): Response =>
    new Response(new Uint8Array(size), { headers: { 'content-type': type } })

  it('is given to the page as data', async () => {
    expect(await readPicture(OURS, () => Promise.resolve(png()))).toBe('data:image/png;base64,AAAA')
  })

  it.each([
    'https://example.com/a.png',
    'http://raw.githubusercontent.com/gustavorubim/proatc/v1/a.png',
    'https://raw.githubusercontent.com/gustavorubim/proatc/../../someone/else/a.png',
    'https://raw.githubusercontent.com/gustavorubim/proatc-else/a.png',
    'https://raw.githubusercontent.com@example.com/gustavorubim/proatc/a.png',
    'file:///C:/secret.png',
    '',
    null
  ])('is never fetched from anywhere else: %s', async (address) => {
    const fetch = vi.fn(() => Promise.resolve(png()))
    expect(await readPicture(address, fetch)).toBeNull()
    expect(fetch).not.toHaveBeenCalled()
  })

  it('is left out when it is no picture, too large or not there', async () => {
    expect(await readPicture(OURS, () => Promise.resolve(png('text/html')))).toBeNull()
    expect(await readPicture(OURS, () => Promise.resolve(png('image/svg+xml')))).toBeNull()
    expect(await readPicture(OURS, () => Promise.resolve(png('image/png', 9_000_000)))).toBeNull()
    expect(await readPicture(OURS, offline)).toBeNull()
  })
})
