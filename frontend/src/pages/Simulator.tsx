import { FolderOpen, Trash2 } from 'lucide-react'
import { useCallback, useEffect, useMemo, useState } from 'react'
import { ChainTable } from '@/components/simulator/ChainTable'
import { ClockBar } from '@/components/simulator/ClockBar'
import { MtmChart } from '@/components/simulator/MtmChart'
import { PositionsTable } from '@/components/simulator/PositionsTable'
import { QuickStrategies } from '@/components/simulator/QuickStrategies'
import { SimPayoff } from '@/components/simulator/SimPayoff'
import { StrategyFinder } from '@/components/simulator/StrategyFinder'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs'
import { useSimulator } from '@/hooks/useSimulator'
import {
  atmStrike,
  clockTime,
  forwardAt,
  minuteLabel,
  mtmSeries,
  quoteAt,
  rollingStraddle,
  type SimLeg,
} from '@/lib/simulator/replay'
import { makeFormatCurrency } from '@/lib/utils'
import { showToast } from '@/utils/toast'

const money = makeFormatCurrency()

function Info({ label, value, tone }: { label: string; value: string; tone?: number }) {
  return (
    <span className="text-xs">
      <span className="text-muted-foreground">{label} </span>
      <b
        className="tabular-nums"
        style={{
          color:
            tone === undefined || tone === 0
              ? undefined
              : tone > 0
                ? 'var(--color-green-500)'
                : 'var(--color-red-500)',
        }}
      >
        {value}
      </b>
    </span>
  )
}

function Sessions({ sim }: { sim: ReturnType<typeof useSimulator> }) {
  const [name, setName] = useState('')
  return (
    <Popover onOpenChange={(o) => o && void sim.refreshSessions()}>
      <PopoverTrigger asChild>
        <Button size="sm" variant="outline" className="h-7 gap-1">
          <FolderOpen className="h-3.5 w-3.5" /> Sessions
        </Button>
      </PopoverTrigger>
      <PopoverContent className="w-80" align="end">
        <div className="mb-2 flex gap-1">
          <Input
            value={name}
            onChange={(e) => setName(e.target.value)}
            placeholder={`NIFTY ${sim.date}`}
            className="h-7 text-xs"
            aria-label="Session name"
          />
          <Button
            size="sm"
            className="h-7"
            disabled={!sim.legs.length}
            onClick={() => void sim.save(name)}
          >
            Save
          </Button>
        </div>
        {sim.sessions.length === 0 ? (
          <div className="py-2 text-xs text-muted-foreground">No saved sessions yet.</div>
        ) : (
          <ul className="max-h-64 space-y-0.5 overflow-y-auto">
            {sim.sessions.map((s) => (
              <li key={s.id} className="flex items-center gap-1 text-xs">
                <button
                  type="button"
                  onClick={() => void sim.open(s.id)}
                  className="flex-1 truncate rounded px-1 py-0.5 text-left hover:bg-accent"
                >
                  {s.name}{' '}
                  <span className="text-muted-foreground">
                    · {s.legs_count} legs · {money(s.pnl)}
                  </span>
                </button>
                <button
                  type="button"
                  aria-label={`Delete ${s.name}`}
                  onClick={() =>
                    window.confirm(`Delete "${s.name}"?`) && void sim.removeSession(s.id)
                  }
                  className="rounded p-0.5 text-muted-foreground hover:text-foreground"
                >
                  <Trash2 className="h-3.5 w-3.5" />
                </button>
              </li>
            ))}
          </ul>
        )}
      </PopoverContent>
    </Popover>
  )
}

export default function Simulator() {
  const sim = useSimulator()
  const { block, minute } = sim
  const [showExited, setShowExited] = useState(true)

  const exp = block?.expiries[sim.expiryIdx]
  const fwd = block && exp ? forwardAt(block, exp, minute) : 0
  const atmIv = useMemo(() => {
    if (!exp) return 0
    const j = exp.strikes.indexOf(atmStrike(exp, fwd))
    return quoteAt(exp, 'CE', j, minute)?.iv ?? quoteAt(exp, 'PE', j, minute)?.iv ?? 0
  }, [exp, fwd, minute])

  const { quoteOf } = sim
  const priceOf = useCallback((l: SimLeg) => quoteOf(l), [quoteOf])
  const ivOf = useCallback((l: SimLeg) => quoteOf(l)?.iv ?? null, [quoteOf])
  const straddleRaw = useMemo(
    () => (block && exp ? rollingStraddle(block, exp, minute) : []),
    [block, exp, minute]
  )
  const straddleNow = straddleRaw.at(-1)
  const straddle = useMemo(
    () =>
      block
        ? straddleRaw.map((p) => ({
            time: clockTime(block.start, p.minute),
            pnl: p.value,
            spot: p.spot,
          }))
        : [],
    [block, straddleRaw]
  )
  const mtm = useMemo(
    () =>
      block
        ? mtmSeries(block, sim.legs, minute).map((p) => ({
            time: clockTime(block.start, p.minute),
            pnl: p.pnl,
            spot: p.spot,
          }))
        : [],
    [block, sim.legs, minute]
  )

  const held = useMemo(() => {
    const m = new Map<string, number>()
    for (const l of sim.legs) {
      if (l.exitPrice !== undefined || l.expiry !== exp?.code) continue
      const key = `${l.kind}:${l.strike}`
      m.set(key, (m.get(key) ?? 0) + (l.action === 'BUY' ? l.lots : -l.lots))
    }
    return m
  }, [sim.legs, exp?.code])
  const mtmRange = useMemo(
    () =>
      mtm.length
        ? { max: Math.max(...mtm.map((p) => p.pnl)), min: Math.min(...mtm.map((p) => p.pnl)) }
        : null,
    [mtm]
  )

  // Stop loss and target on net P&L: checked at each minute, as StockMock's MTM exits.
  const [stopLoss, setStopLoss] = useState<number | null>(null)
  const [target, setTarget] = useState<number | null>(null)
  const [stopSignal, setStopSignal] = useState(0)
  const hasOpen = sim.legs.some((l) => l.exitPrice === undefined)
  const net = sim.totals.net
  const { exitAll } = sim
  useEffect(() => {
    if (!hasOpen) return
    const hit =
      stopLoss !== null && net <= -stopLoss
        ? `Stop loss hit at ${money(net)}`
        : target !== null && net >= target
          ? `Target hit at ${money(net)}`
          : null
    if (!hit) return
    setStopSignal((n) => n + 1)
    void exitAll()
    showToast.info(`${hit}. Every open leg was exited and auto run paused.`)
  }, [hasOpen, net, stopLoss, target, exitAll])

  useEffect(() => {
    const was = document.title
    if (sim.legs.length) document.title = `${money(sim.totals.net)} | Option Simulator`
    return () => {
      document.title = was
    }
  }, [sim.legs.length, sim.totals.net])

  if (sim.error && !block) {
    return (
      <div className="flex flex-col items-start gap-3 p-6 text-sm">
        <p role="alert">{sim.error}</p>
        <Button variant="outline" size="sm" onClick={sim.retry}>
          Try again
        </Button>
      </div>
    )
  }

  const open = block ? block.spot[0] : 0
  const spot = block ? block.spot[minute] : 0

  return (
    <div className="flex flex-col gap-2 p-2">
      <div className="flex flex-wrap items-center gap-2">
        <h1 className="text-lg font-semibold">Option Simulator</h1>
        <span className="text-xs text-muted-foreground">
          NIFTY, replayed from history. Practice trades only: nothing is sent to a broker or to
          Sandbox.
        </span>
        <span className="flex flex-wrap items-center gap-2 text-xs sm:ml-auto">
          <label className="flex items-center gap-1">
            Lots
            <Input
              type="number"
              min={1}
              max={100}
              value={sim.lots}
              onChange={(e) => sim.setLots(Math.min(Math.max(Number(e.target.value) || 1, 1), 100))}
              className="h-7 w-16 text-xs"
            />
          </label>
          <label
            className="flex items-center gap-1"
            title="Points added to a buy and taken off a sell, per leg"
          >
            Slippage
            <Input
              type="number"
              min={0}
              step={0.05}
              value={sim.slippage}
              onChange={(e) =>
                sim.setSlippage(Math.min(Math.max(Number(e.target.value) || 0, 0), 20))
              }
              className="h-7 w-16 text-xs"
            />
          </label>
          <label
            className="flex items-center gap-1"
            title="Exit every open leg when net P&L falls to this loss. Leave empty for none."
          >
            Stop loss
            <Input
              type="number"
              min={0}
              step={500}
              placeholder="none"
              value={stopLoss ?? ''}
              onChange={(e) =>
                setStopLoss(Number(e.target.value) > 0 ? Number(e.target.value) : null)
              }
              className="h-7 w-20 text-xs"
            />
          </label>
          <label
            className="flex items-center gap-1"
            title="Exit every open leg when net P&L reaches this profit. Leave empty for none."
          >
            Target
            <Input
              type="number"
              min={0}
              step={500}
              placeholder="none"
              value={target ?? ''}
              onChange={(e) =>
                setTarget(Number(e.target.value) > 0 ? Number(e.target.value) : null)
              }
              className="h-7 w-20 text-xs"
            />
          </label>
          <Sessions sim={sim} />
        </span>
      </div>

      {sim.days.length > 0 && (
        <ClockBar
          date={sim.date}
          days={sim.days}
          minute={minute}
          loading={sim.loading}
          onDate={sim.changeDate}
          onMinute={sim.setMinute}
          stopSignal={stopSignal}
        />
      )}

      {block && exp ? (
        <>
          <div className="flex flex-wrap gap-x-5 gap-y-1 rounded-lg border bg-card px-3 py-1.5">
            <Info label="Time" value={`${block.date} ${minuteLabel(minute)}`} />
            <Info label="Day open" value={open.toFixed(2)} />
            <Info
              label="Spot"
              value={`${spot.toFixed(2)} (${spot - open >= 0 ? '+' : ''}${(spot - open).toFixed(1)})`}
              tone={spot - open}
            />
            <Info label="Synth fut" value={fwd.toFixed(1)} />
            <Info label="ATM IV" value={atmIv ? atmIv.toFixed(1) : '-'} />
            <span title="Sandbox margin rule: SPAN plus exposure on each short, premium on each long, no hedge benefit">
              <Info label="Est. margin" value={sim.margin === null ? '-' : money(sim.margin)} />
            </span>
            <Info label="Net P&L" value={money(sim.totals.net)} tone={sim.totals.net} />
            {sim.loading && (
              <span className="text-xs text-muted-foreground">Loading the day...</span>
            )}
          </div>

          <div className="grid gap-2 lg:grid-cols-[minmax(0,5fr)_minmax(0,7fr)]">
            <div className="h-[70vh] min-h-[420px]">
              <ChainTable
                block={block}
                expiryIdx={sim.expiryIdx}
                minute={minute}
                onExpiry={sim.setExpiryIdx}
                held={held}
                onTrade={(kind, strike, action) => void sim.trade([{ kind, strike, action }])}
              />
            </div>
            <div className="flex min-w-0 flex-col gap-2">
              <PositionsTable
                legs={sim.legs}
                totals={sim.totals}
                priceOf={priceOf}
                showExited={showExited}
                onShowExited={setShowExited}
                onExit={(id, n) => void sim.exit(id, n)}
                onExitAll={() => void sim.exitAll()}
                onClear={sim.clear}
                onRemove={sim.remove}
                onEntryPrice={(id, p) => void sim.setEntryPrice(id, p)}
                money={money}
              />
              <div className="rounded-lg border bg-card p-2">
                <div className="mb-2 flex items-center gap-2 text-xs text-muted-foreground">
                  Ready-made, on {exp.code}:
                  <QuickStrategies
                    block={block}
                    expiryIdx={sim.expiryIdx}
                    minute={minute}
                    onTrade={(o) => void sim.trade(o)}
                  />
                </div>
                <Tabs defaultValue="payoff">
                  <TabsList className="max-w-full overflow-x-auto">
                    <TabsTrigger value="payoff">Payoff</TabsTrigger>
                    <TabsTrigger value="mtm">P&amp;L by minute</TabsTrigger>
                    <TabsTrigger value="straddle">Rolling straddle</TabsTrigger>
                    <TabsTrigger value="finder">Find a strategy</TabsTrigger>
                  </TabsList>
                  <TabsContent value="payoff">
                    {sim.legs.length ? (
                      <SimPayoff
                        block={block}
                        legs={sim.legs}
                        minute={minute}
                        atmIv={atmIv}
                        ivOf={ivOf}
                        money={money}
                      />
                    ) : (
                      <div className="py-16 text-center text-sm text-muted-foreground">
                        The payoff appears once there is a trade.
                      </div>
                    )}
                  </TabsContent>
                  <TabsContent value="mtm">
                    {mtm.length ? (
                      <>
                        {mtmRange && (
                          <div className="mb-1 flex gap-4 text-xs">
                            <Info label="Best" value={money(mtmRange.max)} tone={mtmRange.max} />
                            <Info label="Worst" value={money(mtmRange.min)} tone={mtmRange.min} />
                            <span className="text-muted-foreground">Before charges</span>
                          </div>
                        )}
                        <MtmChart points={mtm} />
                      </>
                    ) : (
                      <div className="py-16 text-center text-sm text-muted-foreground">
                        Profit and loss by minute appears once there is a trade.
                      </div>
                    )}
                  </TabsContent>
                  <TabsContent value="finder">
                    <StrategyFinder
                      block={block}
                      expiryIdx={sim.expiryIdx}
                      minute={minute}
                      lots={sim.lots}
                      slippage={sim.slippage}
                      atmIv={atmIv}
                      money={money}
                      onTrade={(o) => void sim.trade(o)}
                    />
                  </TabsContent>
                  <TabsContent value="straddle">
                    {straddle.length ? (
                      <>
                        <div className="mb-1 flex gap-4 text-xs">
                          <Info label="Now" value={straddle.at(-1)?.pnl.toFixed(2) ?? '-'} />
                          <Info label="ATM" value={String(straddleNow?.strike ?? '-')} />
                          <Info
                            label="Day high"
                            value={Math.max(...straddle.map((p) => p.pnl)).toFixed(2)}
                          />
                          <Info
                            label="Day low"
                            value={Math.min(...straddle.map((p) => p.pnl)).toFixed(2)}
                          />
                          <span className="text-muted-foreground">
                            Call plus put at each minute's ATM strike, {exp?.code}
                          </span>
                        </div>
                        <MtmChart points={straddle} label="Straddle" />
                      </>
                    ) : (
                      <div className="py-16 text-center text-sm text-muted-foreground">
                        No straddle price yet for this expiry.
                      </div>
                    )}
                  </TabsContent>
                </Tabs>
              </div>
            </div>
          </div>
        </>
      ) : (
        <div className="p-6 text-sm text-muted-foreground">
          {sim.error ?? 'Loading the history...'}
        </div>
      )}
    </div>
  )
}
