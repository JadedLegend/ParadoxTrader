import { Link } from 'react-router-dom'
import { REHEARSAL_AGENTS } from './contracts'
import type { RehearsalRun } from './contracts'
import { text } from './format'

export function AgentPanels({ run }: { run: RehearsalRun }) {
  return <div className="grid-2">
    {REHEARSAL_AGENTS.map(agent => (
      <article key={agent.id} className="card" aria-label={agent.name}>
        <h2 className="card-title">{agent.name}</h2>
        <p>Assigned model: {text(run.agent_models?.[agent.id], 200) || 'Unavailable'}</p>
        <div className="rehearsal-toolbar">
          <Link className="btn btn-ghost" to={`/journals?agent=${agent.id}&run=${encodeURIComponent(run.run_id)}`}>Read journals</Link>
          <Link className="btn btn-ghost" to={`/rehearsal?agent=${agent.id}&run=${encodeURIComponent(run.run_id)}`}>Open {agent.name}'s session details</Link>
        </div>
      </article>
    ))}
  </div>
}
