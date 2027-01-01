import { type IPrimitive, PaneLegend, type PaneLegendOptions } from 'openalgo-charts'
import { describe, expect, it } from 'vitest'
import { LEGEND_TOP_PX, shareLegendBottom, syncPrimitiveVisibility } from './primitiveVisibility'

function instance(visible: boolean, layers: object[]) {
  return { visible: () => visible, _attachedPrimitives: new Set(layers) }
}

describe('syncPrimitiveVisibility', () => {
  it('stops a hidden indicator drawing and hit-testing its own layers, and restores them when shown', () => {
    let drawn = 0
    const layer = {
      draw: () => {
        drawn++
      },
      hitTest: () => ({ externalId: 'x' }),
    }
    syncPrimitiveVisibility([instance(false, [layer])])
    layer.draw()
    expect(drawn).toBe(0)
    expect(layer.hitTest()).toBeNull()

    syncPrimitiveVisibility([instance(true, [layer])])
    layer.draw()
    expect(drawn).toBe(1)
    expect(layer.hitTest()).toEqual({ externalId: 'x' })
  })

  it('wraps a layer once however often it is synced', () => {
    const draw = () => undefined
    const layer: { draw: () => undefined } = { draw }
    syncPrimitiveVisibility([instance(true, [layer])])
    const wrapped = layer.draw
    syncPrimitiveVisibility([instance(false, [layer])])
    syncPrimitiveVisibility([instance(true, [layer])])
    expect(layer.draw).toBe(wrapped)
  })

  it('leaves a library without the private set alone', () => {
    expect(() => syncPrimitiveVisibility([{ visible: () => false }])).not.toThrow()
  })
})

describe('shareLegendBottom', () => {
  const row = (options: Partial<PaneLegendOptions>) =>
    new PaneLegend({ id: 'x', title: 'Study', ...options })
  const pane = (...primitives: object[]) => ({
    primitives: () => primitives as IPrimitive[],
    hasPrimitive: (p: object) => primitives.includes(p),
  })
  const layer = () => ({}) as IPrimitive & { legendBottom?: () => number }

  it('tells a layer where the rows of its own pane end, as they come and go', () => {
    const drawn = layer()
    const primitives: object[] = [drawn, row({ top: 80, row: 1 }), row({ top: 80, row: 2 })]
    const price = pane()
    price.primitives = () => primitives as IPrimitive[]
    price.hasPrimitive = (p) => primitives.includes(p)
    const other = pane(row({ top: 6, row: 9 }))
    shareLegendBottom([instance(true, [drawn])], [other, price])
    expect(drawn.legendBottom?.()).toBe(80 + 3 * 18)

    // A compared symbol's row, added later without the indicators changing.
    primitives.push(row({ top: 80, row: 3 }))
    expect(drawn.legendBottom?.()).toBe(80 + 4 * 18)
  })

  it('leaves out rows that are switched off, and never ends above the order buttons', () => {
    const drawn = layer()
    const price = pane(drawn, row({ top: 80, row: 4, visible: false }), row({ top: 6, row: 0 }))
    shareLegendBottom([instance(true, [drawn])], [price])
    expect(drawn.legendBottom?.()).toBe(LEGEND_TOP_PX)
  })

  it('tells nothing to a layer that is on no pane', () => {
    const drawn = layer()
    shareLegendBottom([instance(true, [drawn])], [pane()])
    expect(drawn.legendBottom).toBeUndefined()
  })
})
