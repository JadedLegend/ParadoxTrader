import type { RehearsalRun } from './contracts'
import { label } from './format'

const eastern = new Intl.DateTimeFormat('en-US', {
  timeZone: 'America/New_York', month: 'short', day: 'numeric', year: 'numeric',
  hour: 'numeric', minute: '2-digit', second: '2-digit', timeZoneName: 'short',
})

export function entryLabel(input: {
  agent?: string
  model?: string | null
  at?: string | null
}) {
  const { agent, model, at } = input
  const timestamp = at ? Date.parse(at) : NaN
  const date = Number.isFinite(timestamp) ? eastern.format(timestamp) : 'Time unavailable'
  const name = agent === 'paradox_hunter' ? 'Paradox Hunter' : agent && label(agent)
  return [name, model, 'at' in input && date].filter(Boolean).join(' · ')
}

export function runLabel(run: RehearsalRun) {
  const models = new Set(Object.values(run.agent_models ?? {}).filter(Boolean))
  const model = models.size > 1 ? `${models.size} models` : [...models][0]
  return [entryLabel({ at: run.started_at ?? run.created_at }), model, label(run.status), run.mode]
    .filter(Boolean).join(' · ')
}
