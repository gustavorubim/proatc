import { describe, expect, it } from 'vitest'
import { downloadMb, initialLoading, type Loading, SETUP_SHARE, withEngine, withLine } from './loading'

function lines(...text: string[]): Loading {
  return text.reduce(withLine, initialLoading)
}

describe('the loading bar', () => {
  it("is the engine's own percentage when nothing had to be downloaded first", () => {
    let loading = lines('Setting up the engine.', 'Resolved 120 packages in 3ms', 'Audited 118 packages in 1ms')
    expect(loading.percent).toBe(0)
    loading = withEngine(loading, 5)
    loading = withEngine(loading, 55)
    expect(loading.percent).toBe(55)
    expect(withEngine(loading, 100).percent).toBe(100)
  })

  it('moves through the set-up as each download uv announced finishes', () => {
    let loading = lines(
      'Downloading cpython-3.12.8-windows-x86_64-none (20.0MiB)',
      'Downloading torch (2.0GiB)',
      'Downloading nvidia-cublas-cu12 (1.5GiB)'
    )
    expect(loading.total).toBe(20 * 1024 ** 2 + 3.5 * 1024 ** 3)
    expect(loading.percent).toBe(0)
    loading = withLine(loading, ' Downloaded nvidia-cublas-cu12')
    expect(loading.percent).toBe(Math.floor((SETUP_SHARE * 1.5 * 1024 ** 3) / loading.total))
    loading = withLine(loading, 'Downloaded torch')
    expect(loading.percent).toBe(SETUP_SHARE - 1)
    // uv may name a download a little differently when it ends.
    loading = withLine(loading, 'Downloaded cpython-3.12.8-windows-x86_64-none (download)')
    expect(loading.pending).toEqual({})
    expect(loading.finished).toHaveLength(3)
    expect(loading.percent).toBe(SETUP_SHARE)
  })

  it('gives the engine the rest of the bar after a set-up', () => {
    let loading = lines('Downloading torch (2.0GiB)', 'Downloading numpy (12.2MiB)')
    // The set-up is over once the engine runs, whatever uv did not say it finished.
    loading = withEngine(loading, 50)
    expect(loading.percent).toBe(SETUP_SHARE + (100 - SETUP_SHARE) / 2)
    expect(withEngine(loading, 100).percent).toBe(100)
  })

  it('never goes back, though more downloads are announced or a message comes late', () => {
    let loading = lines('Downloading a (10MiB)', 'Downloaded a')
    expect(loading.percent).toBe(SETUP_SHARE)
    loading = withLine(loading, 'Downloading b (90MiB)')
    expect(loading.percent).toBe(SETUP_SHARE)
    loading = withEngine(withEngine(loading, 60), 20)
    expect(loading.engine).toBe(60)
    expect(loading.percent).toBe(SETUP_SHARE + 36)
  })

  it('counts a line passed on twice only once', () => {
    const once = lines('Downloading torch (2.0GiB)', 'Downloading numpy (100MiB)', 'Downloaded numpy')
    const twice = withLine(withLine(once, 'Downloading numpy (100MiB)'), 'Downloaded numpy')
    expect(twice.done).toBe(once.done)
    expect(withLine(once, 'Downloading torch (2.0GiB)')).toBe(once)
  })

  it('ignores every other line', () => {
    const loading = lines(
      'Loading speech models (first run downloads the speech-to-text model)...',
      'Speech-to-text on CUDA.',
      'Traceback (most recent call last):',
      'Downloading things'
    )
    expect(loading).toEqual(initialLoading)
  })

  it('tells what is being downloaded: the libraries first, then what the engine says', () => {
    expect(downloadMb(initialLoading)).toBe(0)
    const loading = lines('Downloading torch (1.0GiB)')
    expect(Math.round(downloadMb(loading))).toBe(1074)
    expect(downloadMb(withEngine(loading, 15, 484))).toBe(484)
    expect(downloadMb(withEngine(withEngine(loading, 15, 484), 55))).toBe(0)
  })
})
