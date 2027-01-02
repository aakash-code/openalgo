/**
 * The unit Writer Flow shows open interest in, from the server's `oi_unit`.
 *
 * NSE and BSE options quote quantity, always a whole number of lots, shown in
 * lakh. MCX quotes lots, shown as they are. Never "contracts": the exchange
 * counts one lot as one contract, so quantity called contracts reads a lot
 * size times too high (65 for NIFTY).
 */
export function oiScale(unit: string | undefined): { divisor: number; word: string } {
  return unit === 'lots' ? { divisor: 1, word: 'lots' } : { divisor: 1e5, word: 'lakh qty' }
}

/**
 * The open interest move that gets the heatmap's full colour: the 95th
 * percentile, so one huge minute does not wash the rest out. Never under half a
 * lakh, or one lot on MCX, so a quiet day is not drawn as a busy one.
 */
export function heatMax(moves: (number | null)[], unit: string | undefined): number {
  const sizes = moves
    .filter((v): v is number => v != null)
    .map(Math.abs)
    .sort((a, b) => a - b)
  return Math.max(unit === 'lots' ? 1 : 5e4, sizes[Math.floor(sizes.length * 0.95)] ?? 0)
}

/** Points between two strike names on an axis: each strike, or every second when there are many. */
export function strikeTick(strikes: number[]): number | undefined {
  const gaps = strikes.slice(1).map((k, i) => Math.abs(k - strikes[i]))
  const gap = gaps.sort((a, b) => a - b)[Math.floor(gaps.length / 2)]
  return gap ? gap * (strikes.length > 20 ? 2 : 1) : undefined
}
