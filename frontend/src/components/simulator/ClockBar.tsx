import { Pause, Play } from 'lucide-react'
import { useEffect, useInsertionEffect, useRef, useState } from 'react'
import { Button } from '@/components/ui/button'
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover'
import { CLOCK_START, MINUTES, minuteLabel } from '@/lib/simulator/replay'
import { cn } from '@/lib/utils'

const BACK = [
  { label: '-2h', d: -120 },
  { label: '-30m', d: -30 },
  { label: '-15m', d: -15 },
  { label: '-5m', d: -5 },
  { label: '-1m', d: -1 },
]
const FWD = [
  { label: '1m+', d: 1 },
  { label: '5m+', d: 5 },
  { label: '15m+', d: 15 },
  { label: '30m+', d: 30 },
  { label: '2h+', d: 120 },
]
const RUN_STEPS = [1, 5, 15, 30, 120]
const RUN_EVERY = [1, 2, 3, 4, 5]

export interface AutoRunSettings {
  step: number
  every: number
  /** Minute to stop at; MINUTES - 1 is end of day. */
  until: number
}

interface Props {
  /** Changes whenever auto run must stop, such as an exit by stop loss or target. */
  stopSignal?: number
  date: string
  days: string[]
  minute: number
  loading: boolean
  onDate: (date: string) => void
  onMinute: (m: number) => void
}

function useAutoRun(
  minute: number,
  onMinute: (m: number) => void,
  run: AutoRunSettings | null,
  stop: () => void
) {
  const minuteRef = useRef(minute)
  const onMinuteRef = useRef(onMinute)
  const stopRef = useRef(stop)
  useInsertionEffect(() => {
    minuteRef.current = minute
    onMinuteRef.current = onMinute
    stopRef.current = stop
  })
  useEffect(() => {
    if (!run) return
    const id = window.setInterval(() => {
      if (document.hidden) return
      const next = Math.min(minuteRef.current + run.step, run.until)
      onMinuteRef.current(next)
      if (next >= run.until) stopRef.current()
    }, run.every * 1000)
    return () => window.clearInterval(id)
  }, [run])
}

function Step({
  label,
  onClick,
  disabled,
}: {
  label: string
  onClick: () => void
  disabled?: boolean
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={disabled}
      className="rounded px-1.5 py-1 text-xs text-muted-foreground hover:bg-accent hover:text-foreground disabled:opacity-40"
    >
      {label}
    </button>
  )
}

function Choice<T extends number>({
  title,
  values,
  value,
  label,
  onPick,
}: {
  title: string
  values: T[]
  value: T
  label: (v: T) => string
  onPick: (v: T) => void
}) {
  return (
    <div>
      <div className="mb-1 text-xs font-medium text-muted-foreground">{title}</div>
      <div className="flex flex-col gap-0.5">
        {values.map((v) => (
          <button
            key={v}
            type="button"
            onClick={() => onPick(v)}
            className={cn(
              'rounded px-2 py-0.5 text-left text-xs hover:bg-accent',
              v === value && 'bg-primary/10 font-medium text-primary'
            )}
          >
            {label(v)}
          </button>
        ))}
      </div>
    </div>
  )
}

export function ClockBar({ date, days, minute, loading, onDate, onMinute, stopSignal }: Props) {
  const [settings, setSettings] = useState<AutoRunSettings>({
    step: 1,
    every: 1,
    until: MINUTES - 1,
  })
  const [running, setRunning] = useState<AutoRunSettings | null>(null)
  useAutoRun(minute, onMinute, running, () => setRunning(null))
  // A new stop signal (an exit by stop loss or target) pauses auto run.
  const [seenSignal, setSeenSignal] = useState(stopSignal)
  if (stopSignal !== seenSignal) {
    setSeenSignal(stopSignal)
    setRunning(null)
  }

  const idx = days.indexOf(date)
  const go = (d: number) => {
    setRunning(null)
    onMinute(Math.min(Math.max(minute + d, 0), MINUTES - 1))
  }
  const hour = Math.floor((CLOCK_START + minute) / 60)
  const min = (CLOCK_START + minute) % 60
  const setTime = (h: number, mm: number) => {
    setRunning(null)
    onMinute(Math.min(Math.max(h * 60 + mm - CLOCK_START, 0), MINUTES - 1))
  }
  const untilLabel = settings.until >= MINUTES - 1 ? 'end of day' : minuteLabel(settings.until)

  return (
    <div className="flex flex-wrap items-center gap-1 rounded-lg border bg-card px-2 py-1.5">
      <Step label="<< Day" disabled={idx <= 0 || loading} onClick={() => onDate(days[idx - 1])} />
      <Step label="Start" onClick={() => go(-MINUTES)} />
      {BACK.map((b) => (
        <Step key={b.label} label={b.label} onClick={() => go(b.d)} disabled={minute === 0} />
      ))}
      <input
        type="date"
        aria-label="Replay date"
        value={date}
        min={days[0]}
        max={days.at(-1)}
        onChange={(e) => {
          const v = e.target.value
          if (days.includes(v)) onDate(v)
        }}
        className="mx-1 h-7 rounded border bg-background px-2 text-xs"
      />
      <select
        aria-label="Hour"
        value={hour}
        onChange={(e) =>
          setTime(
            Number(e.target.value),
            hour === 9 ? Math.max(min, 16) : hour === 15 ? Math.min(min, 30) : min
          )
        }
        className="h-7 rounded border bg-background px-1 text-xs"
      >
        {[9, 10, 11, 12, 13, 14, 15].map((h) => (
          <option key={h} value={h}>
            {String(h).padStart(2, '0')}
          </option>
        ))}
      </select>
      <select
        aria-label="Minute"
        value={min}
        onChange={(e) => setTime(hour, Number(e.target.value))}
        className="mr-1 h-7 rounded border bg-background px-1 text-xs"
      >
        {Array.from({ length: 60 }, (_, m) => m).map((m) => (
          <option key={m} value={m} disabled={(hour === 9 && m < 16) || (hour === 15 && m > 30)}>
            {String(m).padStart(2, '0')}
          </option>
        ))}
      </select>
      {FWD.map((b) => (
        <Step
          key={b.label}
          label={b.label}
          onClick={() => go(b.d)}
          disabled={minute >= MINUTES - 1}
        />
      ))}
      <Step label="End" onClick={() => go(MINUTES)} />
      <Step
        label="Day >>"
        disabled={idx < 0 || idx >= days.length - 1 || loading}
        onClick={() => onDate(days[idx + 1])}
      />

      <div className="ml-auto flex items-center gap-1">
        <Popover>
          <PopoverTrigger asChild>
            <button type="button" className="rounded border px-2 py-1 text-xs hover:bg-accent">
              Auto run: {settings.step}m every {settings.every}s, till {untilLabel}
            </button>
          </PopoverTrigger>
          <PopoverContent className="w-80" align="end">
            <div className="grid grid-cols-3 gap-3">
              <Choice
                title="Move"
                values={RUN_STEPS}
                value={settings.step}
                label={(v) => (v >= 60 ? `${v / 60} hours` : `${v} minute${v > 1 ? 's' : ''}`)}
                onPick={(step) => setSettings((s) => ({ ...s, step }))}
              />
              <Choice
                title="Every"
                values={RUN_EVERY}
                value={settings.every}
                label={(v) => `${v} sec`}
                onPick={(every) => setSettings((s) => ({ ...s, every }))}
              />
              <div>
                <div className="mb-1 text-xs font-medium text-muted-foreground">Till</div>
                <button
                  type="button"
                  onClick={() => setSettings((s) => ({ ...s, until: MINUTES - 1 }))}
                  className={cn(
                    'w-full rounded px-2 py-0.5 text-left text-xs hover:bg-accent',
                    settings.until >= MINUTES - 1 && 'bg-primary/10 font-medium text-primary'
                  )}
                >
                  End of day
                </button>
                <label className="mt-1 block text-xs text-muted-foreground">
                  Or at
                  <input
                    type="time"
                    min="09:16"
                    max="15:30"
                    value={minuteLabel(settings.until)}
                    onChange={(e) => {
                      const [h, m] = e.target.value.split(':').map(Number)
                      if (Number.isFinite(h) && Number.isFinite(m)) {
                        const until = Math.min(Math.max(h * 60 + m - CLOCK_START, 0), MINUTES - 1)
                        setSettings((s) => ({ ...s, until }))
                      }
                    }}
                    className="mt-0.5 h-6 w-full rounded border bg-background px-1 text-xs"
                  />
                </label>
              </div>
            </div>
          </PopoverContent>
        </Popover>
        <Button
          size="sm"
          variant={running ? 'secondary' : 'default'}
          className="h-7 px-2"
          disabled={!running && minute >= settings.until}
          aria-label={running ? 'Pause auto run' : 'Start auto run'}
          onClick={() => setRunning(running ? null : { ...settings })}
        >
          {running ? <Pause className="h-3.5 w-3.5" /> : <Play className="h-3.5 w-3.5" />}
        </Button>
      </div>
    </div>
  )
}
