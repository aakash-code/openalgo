import type { DayBlock } from '@/api/simulator'
import type { Order } from '@/hooks/useSimulator'
import { STRATEGIES } from '@/lib/simulator/strategies'
import { showToast } from '@/utils/toast'

interface Props {
  block: DayBlock
  expiryIdx: number
  minute: number
  onTrade: (orders: Order[]) => void
}

export function QuickStrategies({ block, expiryIdx, minute, onTrade }: Props) {
  return (
    <div className="flex flex-wrap gap-1">
      {STRATEGIES.map((s) => (
        <button
          key={s.label}
          type="button"
          title={s.hint}
          onClick={() => {
            const orders = s.build(block, expiryIdx, minute)
            if (orders) onTrade(orders)
            else
              showToast.error(
                `No strikes with fresh prices fit a ${s.label.toLowerCase()} at this minute.`
              )
          }}
          className="rounded border px-2 py-1 text-xs hover:bg-accent"
        >
          {s.label}
        </button>
      ))}
    </div>
  )
}
