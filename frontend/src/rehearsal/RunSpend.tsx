import type { RehearsalRun } from './contracts'
import { cents } from './format'

/** What a run cost, in plain money. A set-aside is never shown as spending. */
export function RunSpend({ run }: { run: RehearsalRun }) {
  const counted = run.counted_usd === undefined ? NaN : Number(run.counted_usd)
  const held = counted - Number(run.known_cost_usd ?? 0)
  // Every real hold shows; the margin only drops floating-point dust from the subtraction.
  return <>
    <div><dt>Spent on OpenRouter</dt><dd>{cents(run.known_cost_usd)}</dd></div>
    {held > 1e-9 && <div><dt>Held until charged</dt><dd>{cents(String(held))}</dd></div>}
    <div><dt>Budget when it opened</dt><dd>{cents(run.limits.budget_usd)}</dd></div>
    <div><dt>Requests</dt><dd>{run.request_count.toLocaleString('en-US')}</dd></div>
    <div><dt>No price reported</dt><dd>{run.unknown_cost_requests}</dd></div>
  </>
}

export const RUN_SPEND_NOTE = 'A missing price is unknown, not free.'
