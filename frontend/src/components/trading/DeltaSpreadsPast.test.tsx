import { render } from '@testing-library/react'
import { describe, expect, it } from 'vitest'
import { PnlLine } from './DeltaSpreadsPast'

describe('PnlLine', () => {
  it('gives each chart its own clip paths, so a second card shades against its own zero', () => {
    const pts = [
      { t: 1764131400, pnl: -100 },
      { t: 1764131460, pnl: 200 },
    ]
    const { container } = render(
      <>
        <PnlLine points={pts} />
        <PnlLine points={pts} />
      </>
    )
    const ids = [...container.querySelectorAll('clipPath')].map((c) => c.id)
    expect(ids).toHaveLength(4)
    expect(new Set(ids).size).toBe(4)
    for (const path of container.querySelectorAll('path[clip-path]')) {
      const ref = path.getAttribute('clip-path') ?? ''
      expect(ids.some((id) => ref === `url(#${CSS.escape(id)})`)).toBe(true)
    }
  })
})
