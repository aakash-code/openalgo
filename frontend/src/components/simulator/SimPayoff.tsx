import { useMemo, useState } from 'react'
import type { DayBlock } from '@/api/simulator'
import { PayoffChart } from '@/components/strategy-builder/PayoffChart'
import { clockTime, type SimLeg } from '@/lib/simulator/replay'
import {
  computePayoff,
  daysToYears,
  payoffPriceRange,
  probabilityOfProfit,
  type ScenarioState,
  type StrategyLeg,
} from '@/lib/strategyMath'

interface Props {
  block: DayBlock
  legs: SimLeg[]
  minute: number
  atmIv: number
  ivOf: (leg: SimLeg) => number | null
  money: (n: number) => string
}

function Stat({ label, value }: { label: string; value: string }) {
  return (
    <div>
      <div className="text-[11px] text-muted-foreground">{label}</div>
      <div className="text-sm font-medium tabular-nums">{value}</div>
    </div>
  )
}

function WhatIf({
  label,
  value,
  step,
  min,
  max,
  onChange,
}: {
  label: string
  value: number
  step: number
  min?: number
  max?: number
  onChange: (v: number) => void
}) {
  const clamp = (v: number) =>
    Math.min(max ?? Number.POSITIVE_INFINITY, Math.max(min ?? Number.NEGATIVE_INFINITY, v))
  return (
    <span className="inline-flex items-center gap-1">
      {label}
      <button
        type="button"
        aria-label={`Lower ${label}`}
        onClick={() => onChange(clamp(value - step))}
        className="h-5 w-5 rounded border"
      >
        -
      </button>
      <span className="w-10 text-center tabular-nums">{value}</span>
      <button
        type="button"
        aria-label={`Raise ${label}`}
        onClick={() => onChange(clamp(value + step))}
        className="h-5 w-5 rounded border"
      >
        +
      </button>
    </span>
  )
}

export function SimPayoff({ block, legs, minute, atmIv, ivOf, money }: Props) {
  const at = new Date(clockTime(block.start, minute) * 1000)
  const spot = block.spot[minute]
  const strategyLegs = useMemo<StrategyLeg[]>(
    () =>
      legs.map((l) => ({
        id: l.id,
        segment: 'OPTION',
        side: l.action,
        lots: l.lots,
        lotSize: l.lotSize,
        expiry: l.expiry,
        strike: l.strike,
        optionType: l.kind,
        price: l.entryPrice,
        iv: ivOf(l) ?? atmIv,
        active: true,
        symbol: `NIFTY${l.expiry}${l.strike}${l.kind}`,
        exchange: 'NFO',
        expiryTs: l.expiryTs,
        exitPrice: l.exitPrice,
      })),
    [legs, ivOf, atmIv]
  )
  const open = legs.filter((l) => l.exitPrice === undefined)
  const nearestTs = open.length
    ? Math.min(...open.map((l) => l.expiryTs))
    : block.expiries[0].expiry_ts
  const days = Math.max((nearestTs * 1000 - at.getTime()) / 86400000, 0)
  const years = daysToYears(days)

  const [ivShift, setIvShift] = useState(0)
  const [spotShift, setSpotShift] = useState(0)
  const [ahead, setAhead] = useState(0)
  const daysAhead = Math.min(ahead, Math.floor(days))
  const atMs = at.getTime()
  const whatSpot = spot + spotShift
  const whatIv = Math.max(0, atmIv * (1 + ivShift / 100))
  const scenario = useMemo<ScenarioState>(
    () => ({ spot: whatSpot, iv: whatIv, daysElapsed: daysAhead, valuationTime: new Date(atMs) }),
    [whatSpot, whatIv, daysAhead, atMs]
  )
  const payoff = useMemo(
    () =>
      computePayoff(
        strategyLegs,
        whatSpot,
        days,
        daysAhead,
        payoffPriceRange(whatSpot, strategyLegs, atmIv, years),
        240,
        ivShift,
        atmIv,
        scenario.valuationTime
      ),
    [strategyLegs, whatSpot, days, daysAhead, atmIv, years, ivShift, scenario.valuationTime]
  )
  const pop = probabilityOfProfit(payoff.samples, spot, atmIv, years)
  const fmtLimit = (v: number) => (Number.isFinite(v) ? money(v) : 'Unlimited')

  return (
    <div className="space-y-2">
      <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
        <Stat label="Max profit" value={fmtLimit(payoff.maxProfit)} />
        <Stat label="Max loss" value={fmtLimit(payoff.maxLoss)} />
        <Stat
          label="Break-even"
          value={payoff.breakevens.map((b) => b.toFixed(0)).join(' / ') || '-'}
        />
        <Stat label="Chance of profit" value={pop === null ? '-' : `${(pop * 100).toFixed(0)}%`} />
      </div>
      <div className="flex flex-wrap items-center gap-3 text-xs">
        <span className="text-muted-foreground">What if:</span>
        <WhatIf label="IV change %" value={ivShift} step={5} onChange={setIvShift} />
        <WhatIf label="Spot change" value={spotShift} step={50} onChange={setSpotShift} />
        <WhatIf
          label={`Days ahead (of ${Math.floor(days)})`}
          value={daysAhead}
          step={1}
          min={0}
          max={Math.floor(days)}
          onChange={setAhead}
        />
        {(ivShift !== 0 || spotShift !== 0 || daysAhead !== 0) && (
          <button
            type="button"
            className="text-primary hover:underline"
            onClick={() => {
              setIvShift(0)
              setSpotShift(0)
              setAhead(0)
            }}
          >
            Reset
          </button>
        )}
      </div>
      <PayoffChart
        title={`NIFTY ${block.date}`}
        chartIdentity={`sim-${block.date}`}
        scenario={scenario}
        remainingYears={years}
        payoff={payoff}
        formatCurrency={money}
        height={340}
      />
    </div>
  )
}
