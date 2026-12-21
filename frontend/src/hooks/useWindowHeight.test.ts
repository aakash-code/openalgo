import { describe, expect, it } from 'vitest'
import { fillHeight } from './useWindowHeight'

describe('fillHeight', () => {
  it('gives one chart what the window leaves', () => {
    expect(fillHeight(1080, 300)).toBe(780)
  })

  it('shares the space between stacked charts', () => {
    expect(fillHeight(1080, 380, 2, 300)).toBe(350)
  })

  it('never goes below the minimum on a short window', () => {
    expect(fillHeight(700, 380, 2, 300)).toBe(300)
    expect(fillHeight(600, 300, 1, 420)).toBe(420)
  })
})
