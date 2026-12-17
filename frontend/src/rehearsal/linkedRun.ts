import { getRehearsalRun } from '../api'
import type { RehearsalRunsResponse } from './contracts'

// Keep a bookmarked run selectable without changing the server's page totals.
export async function includeLinkedRun(page: RehearsalRunsResponse, id: string | null) {
  if (id === null || page.runs.some(run => run.run_id === id)) return page
  if (!/^[a-f0-9]{8}-(?:[a-f0-9]{4}-){3}[a-f0-9]{12}$/i.test(id)) throw new Error('Invalid run link')
  const linked = await getRehearsalRun(id)
  if (linked.run_id !== id) throw new Error('Linked run unavailable')
  return { ...page, runs: [linked, ...page.runs] }
}
