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
 *
 * A layer is also told where the chart's own rows end (`shareLegendBottom`),
 * which it cannot ask the chart, so that text it puts in the top left corner
 * starts under them (OI Profile's table).
 */

import { type Pane, PaneLegend } from 'openalgo-charts'

interface IndicatorLike {
  visible(): boolean
}

type PaneLike = Pick<Pane, 'hasPrimitive' | 'primitives'>

type Fn = (...args: unknown[]) => unknown

interface GuardedPrimitive {
  __oaHidden?: boolean
  __oaGuarded?: boolean
  legendBottom?: () => number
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

/** The layers an indicator attached itself. */
function layersOf(inst: IndicatorLike): GuardedPrimitive[] {
  const layers = (inst as unknown as { _attachedPrimitives?: unknown })._attachedPrimitives
  if (!(layers instanceof Set)) return []
  return [...layers].filter((layer) => layer && typeof layer === 'object')
}

/** Mark every attached layer of every indicator hidden or shown, as its indicator is. */
export function syncPrimitiveVisibility(indicators: readonly IndicatorLike[]): void {
  for (const inst of indicators) {
    const layers = layersOf(inst)
    if (!layers.length) continue
    let hidden: boolean
    try {
      hidden = !inst.visible()
    } catch {
      continue
    }
    for (const p of layers) {
      guard(p)
      p.__oaHidden = hidden
    }
  }
}

/** Where the rows for studies and compared symbols start: under the prices, lot line and order buttons. */
export const LEGEND_TOP_PX = 80
// The engine's height for a row at its default button size.
const LEGEND_ROW_PX = 18

/** Where the chart's own rows end in a pane, in CSS pixels from its top. */
export function legendBottom(pane: PaneLike): number {
  let bottom = LEGEND_TOP_PX
  for (const primitive of pane.primitives()) {
    if (!(primitive instanceof PaneLegend)) continue
    const { visible, top = 0, row = 0 } = primitive.options()
    if (visible !== false) bottom = Math.max(bottom, top + (row + 1) * LEGEND_ROW_PX)
  }
  return bottom
}

/** Give every attached layer a `legendBottom()` for its own pane, read as it draws. */
export function shareLegendBottom(
  indicators: readonly IndicatorLike[],
  panes: readonly PaneLike[]
): void {
  for (const layer of indicators.flatMap(layersOf)) {
    const pane = panes.find((candidate) => candidate.hasPrimitive(layer as never))
    layer.legendBottom = pane && (() => legendBottom(pane))
  }
}
