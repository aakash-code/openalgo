import { describe, expect, it } from 'vitest'
import { syncPrimitiveVisibility } from './primitiveVisibility'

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
