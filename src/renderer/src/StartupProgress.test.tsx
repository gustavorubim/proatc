import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { StartupProgress } from './StartupProgress'

describe('the start-up view', () => {
  it('shows a bar and the percentage, and nothing about what is loading', () => {
    const page = renderToStaticMarkup(<StartupProgress percent={42} />)
    expect(page).toContain('role="progressbar"')
    expect(page).toContain('aria-valuenow="42"')
    expect(page).toContain('width:42%')
    expect(page).toContain('42%</div>')
    expect(page).toContain('Starting Pro ATC')
    expect(page).not.toMatch(/speech|model|CUDA|download/i)
  })

  it('keeps the bar between 0 and 100 and in whole numbers', () => {
    expect(renderToStaticMarkup(<StartupProgress percent={-3} />)).toContain('aria-valuenow="0"')
    expect(renderToStaticMarkup(<StartupProgress percent={140} />)).toContain('width:100%')
    expect(renderToStaticMarkup(<StartupProgress percent={33.6} />)).toContain('34%</div>')
  })
})
