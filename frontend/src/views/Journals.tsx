import { includeLinkedRun } from '../rehearsal/linkedRun'
import { entryLabel, runLabel } from '../rehearsal/entryLabels'
import { useEffect, useRef, useState } from 'react'
import { useLocation } from 'react-router-dom'
import { IS_PREVIEW, getRehearsalJobs, getJournalNotes, getWitnessAccounts, getRehearsalRuns, getRehearsalRecord } from '../api'
import { REHEARSAL_AGENTS } from '../rehearsal/contracts'
import { JOURNAL_CHANNELS } from '../journals/contracts'
import { projectJournalNote, projectSourceHeader, projectWitnessAccount } from '../journals/client'
import type { JournalChannel, JournalNote, JournalOwner, JournalResponse, JournalState, WitnessResponse, WitnessScope } from '../journals/contracts'
import type { RehearsalJobsResponse, RehearsalRunsResponse } from '../rehearsal/contracts'

type Read<T> = { key: string; data: T | null; loading: boolean; error: boolean }
const empty = <T,>(): Read<T> => ({ key: '', data: null, loading: false, error: false })
const label = (value: string) => value.replaceAll('_', ' ').replace(/^./, char => char.toUpperCase())
const LIMIT = 20
const MAX_OFFSET = 10000
type Selection = { kind: 'journal'; id: number } | { kind: 'inquiry'; id: string }
type Original = { note: JournalNote } | { title: string; truncated: boolean; entries: { id: string; content: string; source: string }[] }
function checkedJournal(data: JournalResponse, run: string, owner: JournalOwner, channel: JournalChannel, state: JournalState, offset: number, noteId?: number): JournalResponse {
  if (data.run_id !== run || data.agent_id !== owner || data.channel !== channel || data.state !== state ||
      !['ok', 'missing'].includes(data.status) || data.limit !== LIMIT || data.offset !== offset ||
      !Number.isSafeInteger(data.total) || data.total < 0 || !Array.isArray(data.notes) || data.notes.length > LIMIT ||
      !Array.isArray(data.sources) || data.sources.length > LIMIT || !['ok', 'missing', 'not_applicable'].includes(data.source_status)) throw new Error('Journal scope mismatch')
  const notes = data.notes.map(value => projectJournalNote(value, owner))
  const note = data.note === null ? null : projectJournalNote(data.note, owner)
  if (noteId !== undefined ? note?.id !== noteId : note !== null || notes.some(value => !value.channels.includes(channel) || state !== 'all' && value.state !== state)) throw new Error('Journal source mismatch')
  const sources = data.sources.map(value => projectSourceHeader(value, owner))
  if ((channel === 'orientation' || channel === 'unclassified' || state === 'released') && sources.length || channel === 'trading' && sources.some(value => value.provenance !== 'lineage_proposals')) throw new Error('Source destination mismatch')
  return { ...data, notes, note, sources }
}
function Note({ note, onSource }: { note: JournalNote; onSource: (id: number) => void }) {
  return <article className="journal-source" aria-label={`Original journal note ${note.id}`}>
    <h3>{note.note_kind === 'distillation' ? 'Agent-authored distillation' : 'Original note'} #{note.id}</h3>
    <p className="journal-labels">Author: {label(note.author)} · {note.channels.map(label).join(', ')} · {note.state === 'released' ? 'Released · preserved original' : 'Active'} · {note.source_mode ?? 'Source mode unknown'}</p>
    <p className="rehearsal-meta">{entryLabel({ at: note.created_at })} · Source wake: {note.source_wake_id ?? 'Not recorded'}</p>
    <p style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{note.content}</p>
    {note.truncated && <p>Literal source is truncated; no summary is substituted.</p>}
    {note.source_ids.length > 0 && <><h4>Preserved source originals</h4><div className="rehearsal-record-links">{note.source_ids.map(id => <button className="btn btn-ghost" type="button" key={id} onClick={() => onSource(id)}>Read source note #{id}</button>)}</div></>}
  </article>
}
export default function Journals() {
  const { search } = useLocation()
  const params = new URLSearchParams(search)
  const agent = REHEARSAL_AGENTS.find(item => item.id === params.get('agent'))
  return <JournalReader key={search} openDaily={params.get('witness') === 'steward'}
    initialOwner={agent?.id ?? 'tempest'} initialRun={params.get('run')} />
}
function JournalReader({ openDaily, initialOwner, initialRun }: {
  openDaily: boolean; initialOwner: JournalOwner; initialRun: string | null
}) {
  const linkedRun = useRef(initialRun)
  const [runId, setRunId] = useState<string | null>(null)
  const [owner, setOwner] = useState<JournalOwner>(initialOwner)
  const [channel, setChannel] = useState<JournalChannel>('unclassified')
  const [state, setState] = useState<JournalState>('all')
  const [offset, setOffset] = useState(0)
  const [runOffset, setRunOffset] = useState(0)
  const [selected, setSelected] = useState<Selection | null>(null)
  const [witnessScope, setWitnessScope] = useState<WitnessScope | null>(openDaily ? 'steward' : null)
  const [witnessOffset, setWitnessOffset] = useState(0)
  const [retry, setRetry] = useState(0)
  const sequence = useRef(0)
  const [generation, setGeneration] = useState(0)
  const [runs, setRuns] = useState<Read<RehearsalRunsResponse>>(empty)
  const [journal, setJournal] = useState<Read<JournalResponse>>(empty)
  const [original, setOriginal] = useState<Read<Original>>(empty)
  const [witness, setWitness] = useState<Read<WitnessResponse>>(empty)
  const [sources, setSources] = useState<RehearsalJobsResponse | null>(null)
  useEffect(() => {
    if (!runId || witnessScope) return
    let cancelled = false
    getRehearsalJobs(runId).then(result => {
      if (!cancelled && result.run_id === runId) setSources(result)
    }).catch(() => { if (!cancelled) setSources(null) })
    return () => { cancelled = true }
  }, [runId, retry, witnessScope])

  // Older notes can be carried forward. A round number alone repeats every day.
  function noteLabel(note: JournalNote) {
    const source = sources?.run_id === runId && sources.jobs.find(job =>
      job.agent_id === note.author && job.status === 'completed' &&
      (!note.source_wake_id || job.wake_id === note.source_wake_id) &&
      job.record_refs.some(ref => ref.kind === 'journal' && String(ref.id) === String(note.id)))
    const model = source && (source.response_model || (source.requested_model && `Requested ${source.requested_model}`))
    return entryLabel({ agent: note.author, at: note.created_at, model: model || 'Model unavailable' })
  }
  const runKey = JSON.stringify([runOffset, retry])
  const listKey = JSON.stringify([runId, owner, channel, state, offset, retry, generation])
  const originalKey = JSON.stringify([runId, owner, channel, state, selected, retry, generation])
  const witnessKey = JSON.stringify([runId, owner, witnessScope, witnessOffset, retry, generation])
  function clear(keepWitness = false) {
    sequence.current += 1; setGeneration(sequence.current)
    setSelected(null); if (!keepWitness) setWitnessScope(null)
    setOffset(0); setWitnessOffset(0)
    setOriginal(empty()); setWitness(empty())
  }
  function select(value: Selection) {
    sequence.current += 1; setGeneration(sequence.current)
    setSelected(value); setOriginal(empty()); setWitnessScope(null); setWitness(empty())
  }
  useEffect(() => {
    let cancelled = false
    setRuns({ key: runKey, data: null, loading: true, error: false })
    getRehearsalRuns(LIMIT, runOffset).then(async page => {
      if (cancelled) return
      if (!Array.isArray(page.runs) || page.runs.length > LIMIT) throw new Error('Run list unavailable')
      const data = await includeLinkedRun(page, linkedRun.current)
      if (cancelled) return
      setRuns({ key: runKey, data, loading: false, error: false })
      const requested = linkedRun.current
      setRunId(current => {
        const target = current ?? requested
        return data.runs.find(run => run.run_id === target)?.run_id ?? data.runs[0]?.run_id ?? null
      })
    }).catch(() => { if (!cancelled) setRuns({ key: runKey, data: null, loading: false, error: true }) })
    return () => { cancelled = true }
  }, [runKey, runOffset])
  useEffect(() => {
    if (!runId || witnessScope) return
    let cancelled = false
    const version = sequence.current
    setJournal({ key: listKey, data: null, loading: true, error: false })
    getJournalNotes(runId, { agent_id: owner, channel, state, limit: LIMIT, offset }).then(data => {
      const checked = checkedJournal(data, runId, owner, channel, state, offset)
      if (!cancelled && version === sequence.current) setJournal({ key: listKey, data: checked, loading: false, error: false })
    }).catch(() => { if (!cancelled && version === sequence.current) setJournal({ key: listKey, data: null, loading: false, error: true }) })
    return () => { cancelled = true }
  }, [runId, owner, channel, state, offset, listKey, witnessScope])
  useEffect(() => {
    if (!runId || !selected) return
    let cancelled = false
    const version = sequence.current
    setOriginal({ key: originalKey, data: null, loading: true, error: false })
    const request = selected.kind === 'journal' ? getJournalNotes(runId, { agent_id: owner, channel, state, limit: LIMIT, offset: 0, note_id: selected.id }).then(data => {
      const checked = checkedJournal(data, runId, owner, channel, state, 0, selected.id as number)
      return { note: checked.note! } as Original
    }) : getRehearsalRecord(runId, owner, 'inquiry', selected.id).then(data => {
      if (data.run_id !== runId || data.agent_id !== owner || data.kind !== 'inquiry' || data.id !== selected.id || !('inquiry' in data.record) ||
          data.record.inquiry.agent_id !== owner || data.record.inquiry.inquiry_id !== selected.id || !Array.isArray(data.record.entries)) throw new Error('Inquiry scope mismatch')
      let truncated = Boolean(data.record.truncated) || data.record.entries.length > 100 || data.record.inquiry.title.length > 500
      const entries = data.record.entries.slice(0, 100).map(entry => {
        if (entry.agent_id !== owner || entry.inquiry_id !== selected.id || typeof entry.content !== 'string' || !['agent', 'operator', 'external'].includes(entry.source)) throw new Error('Inquiry source mismatch')
        if (entry.content.length > 12000) truncated = true
        return { id: entry.entry_id, content: entry.content.slice(0, 12000), source: entry.source }
      })
      return { title: data.record.inquiry.title.slice(0, 500), entries, truncated } as Original
    })
    request.then(data => { if (!cancelled && version === sequence.current) setOriginal({ key: originalKey, data, loading: false, error: false }) })
      .catch(() => { if (!cancelled && version === sequence.current) setOriginal({ key: originalKey, data: null, loading: false, error: true }) })
    return () => { cancelled = true }
  }, [runId, owner, channel, state, selected, originalKey])
  useEffect(() => {
    if (!runId || !witnessScope) return
    let cancelled = false
    const version = sequence.current
    setWitness({ key: witnessKey, data: null, loading: true, error: false })
    getWitnessAccounts(runId, { ...(witnessScope === 'steward' ? {} : { agent_id: owner }), limit: LIMIT, offset: witnessOffset }).then(data => {
      if (data.run_id !== runId || data.scope !== witnessScope || !['ok', 'missing'].includes(data.status) ||
          data.limit !== LIMIT || data.offset !== witnessOffset || !Array.isArray(data.accounts) || data.accounts.length > LIMIT ||
          !Number.isSafeInteger(data.total) || data.total < 0) throw new Error('Witness scope mismatch')
      const accounts = data.accounts.map(value => projectWitnessAccount(value, witnessScope))
      if (!cancelled && version === sequence.current) setWitness({ key: witnessKey, data: { ...data, accounts }, loading: false, error: false })
    }).catch(() => { if (!cancelled && version === sequence.current) setWitness({ key: witnessKey, data: null, loading: false, error: true }) })
    return () => { cancelled = true }
  }, [runId, owner, witnessScope, witnessOffset, witnessKey])
  const runList = runs.key === runKey ? runs.data : null
  const list = journal.key === listKey ? journal.data : null
  const detail = selected && original.key === originalKey ? original.data : null
  const account = witnessScope && witness.key === witnessKey ? witness.data : null
  const readWitness = (scope: WitnessScope) => {
    sequence.current += 1; setGeneration(sequence.current)
    setSelected(null); setOriginal(empty()); setWitness(empty()); setWitnessOffset(0); setWitnessScope(scope)
  }
  return <div className="journals-page rehearsal-page">
    <header className="page-header"><h1 className="page-title">Journals</h1><p className="page-sub">Agent notes and witness records</p></header>
    {IS_PREVIEW && <p className="notice">Scripted local examples · no live activity</p>}
    <div className="rehearsal-toolbar"><label htmlFor="journal-run">Run</label><select id="journal-run" className="select" value={runId ?? ''} disabled={!runList?.runs.length} onChange={event => { clear(witnessScope === 'steward'); linkedRun.current = event.target.value || null; setRunId(linkedRun.current) }}>
      {!runList?.runs.length && <option value="">No run selected</option>}{runList?.runs.map(run => <option key={run.run_id} value={run.run_id}>{runLabel(run)}</option>)}
    </select><label htmlFor="journal-owner">Owner</label><select id="journal-owner" className="select" value={owner} onChange={event => { clear(); setOwner(event.target.value as JournalOwner) }}>{REHEARSAL_AGENTS.map(agent => <option key={agent.id} value={agent.id}>{agent.name}</option>)}</select><button type="button" className="btn btn-ghost" onClick={() => { clear(witnessScope !== null); setRetry(value => value + 1) }}>Refresh reads</button></div>
    {(runs.key !== runKey || runs.loading) && <p role="status">Loading runs…</p>}{runs.key === runKey && runs.error && <p role="alert">Run list unavailable. A failed read is not an empty history.</p>}{runList?.runs.length === 0 && <p>No recorded runs on this page.</p>}
    {runList && <div className="rehearsal-toolbar" aria-label="Run pagination"><button type="button" className="btn btn-ghost" disabled={runOffset === 0} onClick={() => { clear(witnessScope === 'steward'); linkedRun.current = null; setRunId(null); setRunOffset(Math.max(0, runOffset - LIMIT)) }}>Previous runs</button><button type="button" className="btn btn-ghost" disabled={runOffset + LIMIT >= runList.total || runOffset > MAX_OFFSET - LIMIT} onClick={() => { clear(witnessScope === 'steward'); linkedRun.current = null; setRunId(null); setRunOffset(runOffset + LIMIT) }}>Next runs</button></div>}
    {runId && <>
      <section className="journal-witness card" aria-label="Witness">
        <h2>Witness</h2>
        <div className="rehearsal-toolbar">
          <button className="btn btn-ghost" type="button" aria-pressed={witnessScope === 'steward'} onClick={() => readWitness('steward')}>Daily journal</button>
          <button className="btn btn-ghost" type="button" aria-pressed={witnessScope === owner} onClick={() => readWitness(owner)}>Visit accounts</button>
          {witnessScope && <button className="btn btn-ghost" type="button" onClick={() => clear()}>Close witness</button>}
        </div>
        {witnessScope && (witness.key !== witnessKey || witness.loading) && <p role="status">Loading witness records…</p>}
        {witnessScope && witness.key === witnessKey && witness.error && <p role="alert">Witness unavailable or outside requested scope.</p>}
        {account && <>
          <h3>{account.scope === 'steward' ? 'Daily witness journal' : `${label(account.scope)} visit accounts`}</h3>
          {account.status === 'missing' ? <p>Witness store missing.</p> : account.accounts.length === 0 ? <p>No witness records for this selection.</p> : account.accounts.map((value, index) => <details key={value.id} open={index === 0 && witnessOffset === 0}>
            <summary>{entryLabel({ at: value.created_at })}</summary>
            <p style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{value.content}</p>
            <details>
              <summary>Sources</summary>
              <p className="rehearsal-meta">Source digest: {value.source_digest}</p>
              <ul>{value.source_refs.map((ref, refIndex) => <li key={`${ref.kind}|${ref.id}|${refIndex}`}>
                {label(ref.kind)} · {ref.id}{ref.agent_id ? ` · ${label(ref.agent_id)}` : ''}
                {ref.kind === 'journal' && typeof ref.id === 'number' && ref.agent_id === owner && <button className="btn btn-ghost" type="button" onClick={() => select({ kind: 'journal', id: ref.id as number })}>Read source note #{ref.id}</button>}
              </li>)}</ul>
            </details>
          </details>)}
          {(witnessOffset > 0 || account.total > LIMIT) && <div className="rehearsal-toolbar" aria-label="Witness pagination">
            <button className="btn btn-ghost" type="button" disabled={witnessOffset === 0} onClick={() => setWitnessOffset(witnessOffset - LIMIT)}>Newer records</button>
            <button className="btn btn-ghost" type="button" disabled={witnessOffset + LIMIT >= account.total || witnessOffset > MAX_OFFSET - LIMIT} onClick={() => setWitnessOffset(witnessOffset + LIMIT)}>Older records</button>
          </div>}
        </>}
      </section>
      {!witnessScope && <>
      <div className="journal-tabs" role="tablist" aria-label="Journal destinations">{JOURNAL_CHANNELS.map(destination => <button className="btn btn-ghost" role="tab" aria-selected={channel === destination} type="button" key={destination} onClick={() => { clear(); setChannel(destination) }}>{label(destination)}</button>)}</div>
      <div className="rehearsal-toolbar"><label htmlFor="journal-state">Source state</label><select className="select" id="journal-state" value={state} onChange={event => { clear(); setState(event.target.value as JournalState) }}><option value="all">All sources</option><option value="active">Active</option><option value="released">Released / archived</option></select></div>
      {(journal.key !== listKey || journal.loading) && <p role="status">Loading selected-owner notes…</p>}{journal.key === listKey && journal.error && <p role="alert">Journal unavailable or outside selected owner. No empty history inferred.</p>}
      {list && <section className="journal-list card" aria-label="Selected-owner journal notes"><h2>{label(channel)}</h2>
        {list.status === 'missing' ? <p>Journal store missing. No journal was created by this read.</p> : list.notes.length === 0 ? <p>No notes in this destination and source state on this page.</p> : list.notes.map(note => <article className="journal-entry" key={note.id}><h3>{noteLabel(note)}</h3><p className="journal-labels">{note.state === 'released' ? 'Released · preserved' : 'Active'} · {note.channels.map(label).join(', ')} · {label(note.note_kind)}</p>{!(selected?.kind === 'journal' && selected.id === note.id) && <p style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{note.content}</p>}{note.truncated && <p>Literal excerpt truncated.</p>}<button type="button" className="btn btn-ghost journal-entry-button" onClick={() => select({ kind: 'journal', id: note.id })}>Read original note #{note.id}</button></article>)}
        <p className="rehearsal-meta">{list.total} matching notes · offset {list.offset} · limit {list.limit}</p><div className="rehearsal-toolbar" aria-label="Journal pagination"><button type="button" className="btn btn-ghost" disabled={offset === 0} onClick={() => { clear(); setOffset(Math.max(0, offset - LIMIT)) }}>Previous notes</button><button type="button" className="btn btn-ghost" disabled={offset + LIMIT >= list.total || offset > MAX_OFFSET - LIMIT} onClick={() => { clear(); setOffset(offset + LIMIT) }}>Next notes</button></div>
        {list.source_status !== 'not_applicable' && <><h3>Existing lineage source links</h3>{list.source_status === 'missing' ? <p>Lineage sources missing; no execution data inferred.</p> : list.sources.length === 0 ? <p>No linked lineage headers on this page.</p> : list.sources.map(source => <article key={source.id}><p>{source.title} · {source.state}</p><p className="rehearsal-meta">{entryLabel({ agent: source.agent_id, at: source.created_at })} · {source.provenance}{source.proposal_ids.length ? ` · Proposal source IDs: ${source.proposal_ids.join(', ')}` : ''}</p><button className="btn btn-ghost" type="button" onClick={() => select({ kind: 'inquiry', id: source.id })}>Read original inquiry {source.id.slice(0, 8)}</button></article>)}</>}
      </section>}
      {selected && (original.key !== originalKey || original.loading) && <p role="status">Loading selected original…</p>}{selected && original.key === originalKey && original.error && <p role="alert">Original unavailable or outside selected owner. No replacement text inferred.</p>}
      {detail && <section className="journal-detail card" aria-label="Selected original">{'note' in detail ? <Note note={detail.note} onSource={id => select({ kind: 'journal', id })} /> : <><h3>Original inquiry · {detail.title}</h3><p>Literal source entries; proposal, order and fill records remain in their existing lineage.</p>{detail.truncated && <p role="status">Only part of this inquiry is shown. Some text or entries were cut short.</p>}{detail.entries.length === 0 ? <p>No source entries recorded.</p> : detail.entries.map(entry => <article key={entry.id}><p style={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{entry.content}</p><p className="rehearsal-meta">Source: {entry.source} · {entry.id}</p></article>)}</>}</section>}
      </>}
    </>}
  </div>
}
