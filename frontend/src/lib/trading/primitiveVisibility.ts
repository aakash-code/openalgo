/**
 * Hide an indicator's own drawing layers when the indicator is hidden.
 *
 * The chart's hide (the eye on a legend row) hides an indicator's plots, fills,
 * tables, markers, backgrounds and legend, but not the layers the indicator
 * attached itself with `ctx.addPrimitive`. Custom indicators that draw that
 * way (heatmaps, profiles, level labels, hover tooltips) stayed on screen
 * after Hide and went away only when removed.
 *
 * On every `objects:change` the terminal hands the chart's indicators here.
 * Each attached layer is wrapped once so that its `draw`, `drawBackground` and
 * `hitTest` do nothing while its indicator is hidden; showing it again lets
 * them through. The layers are read from the instance's `_attachedPrimitives`
 * set, which is not public: when a library version no longer has it, nothing
 * here runs and the chart behaves as it did before.
 */

interface IndicatorLike {
  visible(): boolean
}

type Fn = (...args: unknown[]) => unknown

interface GuardedPrimitive {
  __oaHidden?: boolean
  __oaGuarded?: boolean
  draw?: Fn
  drawBackground?: Fn
  hitTest?: Fn
}

function guard(p: GuardedPrimitive): void {
  if (p.__oaGuarded) return
  p.__oaGuarded = true
  for (const key of ['draw', 'drawBackground'] as const) {
    const original = p[key]
    if (typeof original !== 'function') continue
    p[key] = function (this: unknown, ...args: unknown[]) {
      if (p.__oaHidden) return undefined
      return original.apply(this, args)
    }
  }
  const hit = p.hitTest
  if (typeof hit === 'function') {
    p.hitTest = function (this: unknown, ...args: unknown[]) {
      if (p.__oaHidden) return null
      return hit.apply(this, args)
    }
  }
}

/** Mark every attached layer of every indicator hidden or shown, as its indicator is. */
export function syncPrimitiveVisibility(indicators: readonly IndicatorLike[]): void {
  for (const inst of indicators) {
    const layers = (inst as unknown as { _attachedPrimitives?: unknown })._attachedPrimitives
    if (!(layers instanceof Set)) continue
    let hidden: boolean
    try {
      hidden = !inst.visible()
    } catch {
      continue
    }
    for (const layer of layers) {
      if (!layer || typeof layer !== 'object') continue
      const p = layer as GuardedPrimitive
      guard(p)
      p.__oaHidden = hidden
    }
  }
}
