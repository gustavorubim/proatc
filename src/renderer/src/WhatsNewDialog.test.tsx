import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import type { WhatsNew } from '../../shared/protocol'
import { ReleaseText } from './ReleaseText'
import { releaseDay, WhatsNewDialog } from './WhatsNewDialog'

const html = (text: string): string => renderToStaticMarkup(<ReleaseText text={text} />)
const page = (news: WhatsNew | null): string =>
  renderToStaticMarkup(<WhatsNewDialog news={news} onClose={() => undefined} />)
const note = (version: string) => ({ version, date: '2026-12-29', body: `Notes of ${version}` })

describe('the window', () => {
  it('names the versions when there are several, and says since when', () => {
    const several = page({ version: '0.64.0', since: '0.62.1', notes: [note('0.64.0'), note('0.63.1')] })
    expect(several).toContain('What’s new in Pro ATC 0.64.0')
    expect(several).toContain('Everything new since 0.62.1')
    expect(several).toContain('0.63.1 <small>29 December 2026</small>')
    const one = page({ version: '0.64.0', since: '0.63.1', notes: [note('0.64.0')] })
    expect(one).not.toContain('Everything new')
    expect(one).not.toContain('<h3>')
  })

  it('says so when the notes cannot be read, and where they are', () => {
    expect(page(null)).toContain('could not be read')
    expect(page(null)).toContain('href="https://github.com/gustavorubim/proatc/releases"')
  })

  it('leaves out a day it does not know', () => {
    expect(releaseDay('')).toBe('')
    expect(releaseDay('soon')).toBe('')
  })
})

describe('the text of the notes', () => {
  it('shows headings, lists and paragraphs', () => {
    expect(html('Intro\r\non two lines.\r\n\r\n## Part\r\n- **One.** Text\r\n  - below\r\n- Two\r\n\r\nEnd')).toBe(
      '<p>Intro on two lines.</p><h4>Part</h4><ul><li><strong>One.</strong> Text<ul><li>below</li></ul></li><li>Two</li></ul><p>End</p>'
    )
    expect(html('3. three\n4. four')).toBe('<ol start="3"><li>three</li><li>four</li></ol>')
  })

  it('shows tables, quotes and code', () => {
    expect(html('| A | B |\n|---|---|\n| 1 | `x` |')).toBe(
      '<table><thead><tr><th>A</th><th>B</th></tr></thead><tbody><tr><td>1</td><td><code>x</code></td></tr></tbody></table>'
    )
    expect(html('> said\n> so')).toBe('<blockquote>said so</blockquote>')
    expect(html('```\n# not a heading\n```\nafter')).toBe('<pre># not a heading</pre><p>after</p>')
    expect(html('```\nnever closed')).toBe('<pre>never closed</pre>')
  })

  it('opens links outside, and leaves names with underscores alone', () => {
    expect(html('See [the guide](https://github.com/gustavorubim/proatc).')).toBe(
      '<p>See <a href="https://github.com/gustavorubim/proatc" target="_blank" rel="noreferrer">the guide</a>.</p>'
    )
    expect(html('_Slanted_, not settings_copy_file')).toBe('<p><em>Slanted</em>, not settings_copy_file</p>')
    expect(html('[a](javascript:alert(1))')).not.toContain('<a')
  })

  it('tells a picture in its words until the app has it', () => {
    expect(html('![The charts](https://example.com/a.png)')).toBe('<p class="muted">The charts</p>')
  })

  it('makes no markup of what it is given', () => {
    expect(html('<img src=x onerror=alert(1)> **<b>**')).toBe(
      '<p>&lt;img src=x onerror=alert(1)&gt; <strong>&lt;b&gt;</strong></p>'
    )
  })

  it('takes no notice of spaces at the end of a line', () => {
    expect(html('| a | \nafter')).toBe(html('| a |\nafter'))
    expect(html('- one  \n- two ')).toBe(html('- one\n- two'))
  })

  it('ends, whatever it is given', () => {
    const pieces = '#|##  |- |  - |1. |> |```|![|](|)|**|_|`|x|\n|\n| '.split('|').concat('|', '|a|', '|--|')
    let seed = 7
    const next = (below: number): number => (seed = (seed * 48271) % 2147483647) % below
    for (let run = 0; run < 3000; run += 1) {
      const text = Array.from({ length: next(14) }, () => pieces[next(pieces.length)]).join('')
      expect(typeof html(text)).toBe('string')
    }
  })
})
