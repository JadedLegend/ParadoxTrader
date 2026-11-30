import { REHEARSAL_AGENTS } from './contracts'
import type { RehearsalJob, RehearsalRun } from './contracts'
import { label, text } from './format'

const choice = (job: RehearsalJob) => job.action ? label(job.action) : 'Choice not recorded'

/** How often each choice was made, most frequent first. */
function tally(jobs: RehearsalJob[]) {
  const counts = new Map<string, number>()
  for (const job of jobs) counts.set(choice(job), (counts.get(choice(job)) ?? 0) + 1)
  return [...counts].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
}

/** Seven closed panels, one per agent. A panel opens to that agent's recorded actions. */
export function AgentPanels({ run, jobs }: { run: RehearsalRun; jobs: RehearsalJob[] }) {
  return <div className="agent-panels">
    {REHEARSAL_AGENTS.map(agent => {
      const progress = run.agents.find(item => item.agent_id === agent.id)
      const own = jobs.filter(job => job.agent_id === agent.id)
      const failed = progress?.failed ?? 0
      return <details className="agent-panel" key={agent.id} aria-label={agent.name}>
        <summary>
          <span className="agent-panel-name">{agent.name}</span>
          <span className="agent-panel-model">{text(run.agent_models?.[agent.id], 200) || 'Model unavailable'}</span>
          <span className="agent-panel-counts">
            {progress ? <>{progress.completed} completed{failed > 0 && <> · <strong className="agent-panel-failed">{failed} failed</strong></>}</> : 'Counts unavailable'}
          </span>
        </summary>
        {own.length === 0 ? <p className="rehearsal-meta">No actions recorded</p> : <>
          <p className="agent-panel-tally">{tally(own).map(([name, count]) => `${name} ${count}`).join(' · ')}</p>
          <ol className="agent-panel-actions" aria-label={`${agent.name}'s recorded actions`}>
            {own.map(job => <li key={job.wake_id} className={job.status === 'completed' ? undefined : 'agent-action-attention'}>
              <span className="agent-action-round">{job.round}</span> {choice(job)}
              {job.status !== 'completed' && <strong> · {label(job.status)}</strong>}
            </li>)}
          </ol>
        </>}
      </details>
    })}
  </div>
}
