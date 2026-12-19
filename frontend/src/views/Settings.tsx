import { useEffect, useMemo, useRef, useState } from 'react'
import { checkConnection, getConnectionCheck, getSettings, saveSettings, type ConnectionCheck, type OwnerSettings, type SettingsChanges } from '../api'
import { REHEARSAL_AGENTS } from '../rehearsal/contracts'
import { RELAY_MODELS, RELAY_PREFIX } from '../relayModels'

const SLOTS = [...REHEARSAL_AGENTS.map(agent => ({ id: agent.id as string, name: agent.name })), { id: 'witness', name: 'Witness' }]
const CATALOG_URL = 'https://openrouter.ai/api/v1/models'
// Data and broker keys: stored for later steps; nothing uses them yet.
interface SecretItem { id: string; name: string; placeholder: string; note: string }
const entry = (id: string, name: string, placeholder = '', note = ''): SecretItem => ({ id, name, placeholder, note })
const SECRET_GROUPS: { id: string; title: string; help: string; items: SecretItem[] }[] = [
  { id: 'routes', title: 'Model routes', help: 'The keys the agents use to reach their models.',
    items: [entry('relayai', 'RelayAI key', '', 'For agents whose model starts with relayai/. Uses your RelayAI allowance, which is not counted in dollars.')] },
  { id: 'alpaca', title: 'Paper trading: one Alpaca account per agent',
    help: 'Paper-trading keys only. Live keys (AK...) are refused.',
    items: REHEARSAL_AGENTS.flatMap(agent => [
      entry(`alpaca_${agent.id}_key_id`, `${agent.name}: key ID`, 'PK...'),
      entry(`alpaca_${agent.id}_secret`, `${agent.name}: secret`),
    ]) },
  { id: 'data', title: 'Market data', help: 'For prices, fundamentals and filings.',
    items: [entry('public_com', 'Public.com', '', 'For market data. Nothing here places orders.'), entry('alphavantage', 'Alpha Vantage'),
      entry('fmp', 'Financial Modeling Prep'), entry('bigdata', 'Bigdata.com'), entry('massive', 'Massive.com'),
      entry('eodhd', 'EODHD API token')] },
  { id: 'social', title: 'News, search and social', help: 'For reading the wider conversation.',
    items: [entry('brave_search', 'Brave Search API'),
      entry('redditapis_token', 'Reddit API token (redditapis.com)', '', 'From redditapis.com. About $0.0015 per read; the window reads your subreddits at most every two hours.'),
      entry('x_bearer_token', 'X bearer token', '', 'From your app in the X Developer Console. X charges per post read from prepaid credits.')] },
  { id: 'brokers', title: 'Brokers and signal routes', help: 'Stored only. Nothing here places orders, and these stay unused until you decide otherwise.',
    items: [entry('etoro_api_key', 'eToro API key'), entry('etoro_user_key', 'eToro user key'),
      entry('signalstack_webhook', 'SignalStack webhook', 'https://...')] },
]
const SECRETS = SECRET_GROUPS.flatMap(group => group.items)
const FIELD_LABEL: Record<string, string> = {
  daily_budget_usd: 'Daily budget', openrouter_key: 'OpenRouter key', watchlist: 'Market watchlist', subreddits: 'Subreddits', options_symbol: 'Options ticker', data_account: 'Data account',
  ...Object.fromEntries(SECRETS.map(item => [`secret.${item.id}`, item.name])),
  ...Object.fromEntries(REHEARSAL_AGENTS.map(agent => [`trading.${agent.id}`, `${agent.name}: paper trading`])),
}

const MARK = { ok: '✓', warn: '!', fail: '✕' } as const
const DEFAULT_WATCHLIST = ['SPY', 'QQQ', 'IWM', 'TLT', 'GLD']
const DEFAULT_SUBREDDITS = ['stocks', 'investing', 'options', 'wallstreetbets', 'Economics']
const SUBREDDIT = /^[A-Za-z0-9_]{2,21}$/
const parseSubreddits = (text: string) => {
  const seen = new Set<string>()
  return text.split(/[\s,]+/).map(item => item.trim().replace(/^r\//i, '')).filter(item => {
    if (!item || seen.has(item.toLowerCase())) return false
    seen.add(item.toLowerCase())
    return true
  })
}
const TICKER = /^[A-Z]{1,5}(\.[A-Z]{1,2})?$/
const parseTickers = (text: string) => [...new Set(text.split(/[\s,]+/).map(item => item.trim().toUpperCase()).filter(Boolean))]
const CHECK_POLL_MS = 2000
const CHECK_WAIT_MS = 120000

interface CatalogModel { id: string; prompt: number; completion: number }

// The public OpenRouter catalog is read straight from the browser: the server has
// no internet access and no key is sent. If it cannot load, model IDs can be typed.
async function loadCatalog(signal: AbortSignal): Promise<CatalogModel[]> {
  const response = await fetch(CATALOG_URL, { signal, credentials: 'omit' })
  if (!response.ok) throw new Error('catalog unavailable')
  const body = await response.json() as { data?: { id?: unknown; pricing?: { prompt?: unknown; completion?: unknown } }[] }
  return (body.data ?? [])
    .filter(row => typeof row.id === 'string')
    .map(row => ({ id: row.id as string, prompt: Number(row.pricing?.prompt ?? NaN), completion: Number(row.pricing?.completion ?? NaN) }))
    .sort((a, b) => a.id.localeCompare(b.id))
}

function perMillion(rate: number) {
  return Number.isFinite(rate) ? `$${(rate * 1_000_000).toFixed(2)}` : 'unknown'
}

function fieldName(field: string) {
  if (field.startsWith('model.')) {
    const slot = SLOTS.find(item => item.id === field.slice(6))
    return `${slot?.name ?? field.slice(6)}'s model`
  }
  return FIELD_LABEL[field] ?? field
}

export default function Settings() {
  const [settings, setSettings] = useState<OwnerSettings | null>(null)
  const [loadError, setLoadError] = useState('')
  const [catalog, setCatalog] = useState<CatalogModel[] | null>(null)
  const [catalogFailed, setCatalogFailed] = useState(false)
  const [models, setModels] = useState<Record<string, string>>({})
  const [budget, setBudget] = useState('')
  const [watchlist, setWatchlist] = useState('')
  const [subreddits, setSubreddits] = useState('')
  const [optionsSymbol, setOptionsSymbol] = useState('SPY')
  const [key, setKey] = useState('')
  const [secretDrafts, setSecretDrafts] = useState<Record<string, string>>({})
  const [saving, setSaving] = useState<string | null>(null)
  const [message, setMessage] = useState('')
  const [error, setError] = useState('')
  const alive = useRef(true)
  const [check, setCheck] = useState<ConnectionCheck | null>(null)
  const [checking, setChecking] = useState(false)
  const [checkError, setCheckError] = useState('')

  // The dashboard stays offline; a separate service runs the check and leaves the answer here.
  const runCheck = async () => {
    if (checking) return
    setChecking(true)
    setCheckError('')
    try {
      let state = await checkConnection()
      const deadline = Date.now() + CHECK_WAIT_MS
      while (alive.current && state.state === 'pending' && Date.now() < deadline) {
        await new Promise(resolve => setTimeout(resolve, CHECK_POLL_MS))
        state = await getConnectionCheck()
      }
      if (!alive.current) return
      if (state.state === 'done' && state.result) setCheck(state.result)
      else setCheckError('No answer from the check service yet. Try again in a minute.')
    } catch {
      if (alive.current) setCheckError('The check could not run. Wait a few seconds and try again.')
    } finally {
      if (alive.current) setChecking(false)
    }
  }

  const apply = (value: OwnerSettings) => {
    setSettings(value)
    setModels(Object.fromEntries(SLOTS.map(slot => [slot.id, value.models[slot.id] ?? ''])))
    setBudget(value.daily_budget_usd ?? '')
    setWatchlist((value.watchlist ?? DEFAULT_WATCHLIST).join(', '))
    setSubreddits((value.subreddits ?? DEFAULT_SUBREDDITS).join(', '))
    setOptionsSymbol(value.options_symbol ?? 'SPY')
  }

  useEffect(() => {
    alive.current = true
    const controller = new AbortController()
    getSettings().then(value => { if (alive.current) apply(value) })
      .catch(() => { if (alive.current) setLoadError('Settings could not be loaded. Reload this page to try again; nothing was changed.') })
    loadCatalog(controller.signal).then(rows => { if (alive.current) setCatalog(rows) })
      .catch(() => { if (alive.current) setCatalogFailed(true) })
    getConnectionCheck().then(value => { if (alive.current && value?.result) setCheck(value.result) }).catch(() => undefined)
    return () => { alive.current = false; controller.abort() }
  }, [])

  const prices = useMemo(() => new Map((catalog ?? []).map(row => [row.id, row])), [catalog])

  const save = async (what: string, changes: SettingsChanges, done: string) => {
    if (saving) return
    const secretSlot = what.startsWith('secret.') ? what.slice(7) : null
    const submittedDraft = secretSlot ? secretDrafts[secretSlot] : undefined
    const submittedModels = models
    const submittedBudget = budget
    setSaving(what)
    setError('')
    setMessage('')
    try {
      const value = await saveSettings(changes)
      if (!alive.current) return
      setModels(current => Object.fromEntries(SLOTS.map(slot => {
        const baseline = changes.models?.[slot.id] !== undefined
          ? submittedModels[slot.id] : settings?.models[slot.id] ?? ''
        return [slot.id, current[slot.id] === baseline ? value.models[slot.id] ?? '' : current[slot.id]]
      })))
      setBudget(current => current === (changes.daily_budget_usd !== undefined
        ? submittedBudget : settings?.daily_budget_usd ?? '') ? value.daily_budget_usd ?? '' : current)
      setSettings(value)
      if (what === 'watchlist') setWatchlist((value.watchlist ?? DEFAULT_WATCHLIST).join(', '))
      if (what === 'subreddits') setSubreddits((value.subreddits ?? DEFAULT_SUBREDDITS).join(', '))
      if (what === 'options') setOptionsSymbol(value.options_symbol ?? 'SPY')
      if (what === 'key') setKey('')
      if (secretSlot && changes.secrets?.[secretSlot]) setSecretDrafts(current => current[secretSlot] === submittedDraft
        ? { ...current, [secretSlot]: '' } : current)
      setMessage(done)
    } catch {
      if (alive.current) setError('That was not saved. Check the value and try again; your input is still here.')
    } finally {
      if (alive.current) setSaving(null)
    }
  }

  const changedModels = Object.fromEntries(SLOTS.filter(slot => models[slot.id] && models[slot.id] !== (settings?.models[slot.id] ?? ''))
    .map(slot => [slot.id, models[slot.id].trim()]))

  const tickers = parseTickers(watchlist)
  const savedTickers = (settings?.watchlist ?? DEFAULT_WATCHLIST).join(',')
  const tickersValid = tickers.length >= 1 && tickers.length <= 5 && tickers.every(item => TICKER.test(item))
  const optionsValid = /^[A-Z]{1,5}$/.test(optionsSymbol.trim().toUpperCase())
  const subs = parseSubreddits(subreddits)
  const savedSubs = (settings?.subreddits ?? DEFAULT_SUBREDDITS).join(',')
  const subsValid = subs.length >= 1 && subs.length <= 5 && subs.every(item => SUBREDDIT.test(item))

  if (loadError) return <div><header className="page-header"><h1 className="page-title">Settings</h1></header><div className="error-msg" role="alert">{loadError}</div></div>
  if (!settings) return <div className="loading" role="status">Loading settings...</div>

  return (
    <div className="settings">
      <header className="page-header">
        <h1 className="page-title">Settings</h1>
        <p className="page-sub">Each agent's model, the OpenRouter and RelayAI keys, and the daily budget. Changes apply from each agent's next wake.</p>
      </header>
      {message && <div className="notice" role="status">{message}</div>}
      {error && <div className="error-msg mb-16" role="alert">{error}</div>}

      <section className="card mb-16" aria-labelledby="settings-models">
        <h2 className="card-title" id="settings-models">Models</h2>
        <p className="settings-help">{catalogFailed
          ? 'The OpenRouter model list could not be loaded, so type the exact model ID (for example deepseek/deepseek-v3.2).'
          : 'Pick from the OpenRouter catalog or type a model ID. Prices are per million tokens, input / output.'}
          {' '}Models starting with relayai/ run on RelayAI with its key below.</p>
        <datalist id="openrouter-models">{[...RELAY_MODELS, ...(catalog ?? []).map(row => row.id)].map(id => <option key={id} value={id} />)}</datalist>
        <div className="settings-models">
          {SLOTS.map(slot => {
            const price = prices.get(models[slot.id])
            return <div className="input-group settings-model" key={slot.id}>
              <label className="input-label" htmlFor={`model-${slot.id}`}>{slot.name}</label>
              <input id={`model-${slot.id}`} className="input" list="openrouter-models" value={models[slot.id] ?? ''}
                placeholder="Not chosen yet" spellCheck={false} autoComplete="off"
                onChange={event => setModels(current => ({ ...current, [slot.id]: event.target.value }))} />
              <span className="settings-note">{models[slot.id]?.startsWith(RELAY_PREFIX)
                ? RELAY_MODELS.includes(models[slot.id]) ? 'RelayAI allowance, not counted in dollars' : 'Not a RelayAI model this app knows'
                : price ? `${perMillion(price.prompt)} / ${perMillion(price.completion)}`
                : models[slot.id] && catalog ? 'Not in the current catalog' : ''}</span>
            </div>
          })}
        </div>
        <button className="btn btn-primary" disabled={saving !== null || Object.keys(changedModels).length === 0}
          onClick={() => save('models', { models: changedModels }, 'Models saved. Each agent uses its new model from its next wake.')}>
          {saving === 'models' ? 'Saving...' : 'Save models'}
        </button>
      </section>

    <section className="card mb-16" aria-labelledby="settings-budget">
        <h2 className="card-title" id="settings-budget">Daily budget</h2>
        <div className="input-group">
          <label className="input-label" htmlFor="daily-budget">US dollars per day, for all seven together</label>
          <div className="flex gap-8">
            <input id="daily-budget" className="input" type="number" inputMode="decimal" min="0" max="100" step="0.01"
              value={budget} placeholder="Not set" onChange={event => setBudget(event.target.value)} />
            <button className="btn btn-primary" disabled={saving !== null || !budget || budget === settings.daily_budget_usd}
              onClick={() => save('budget', { daily_budget_usd: Number(budget).toFixed(2) }, 'Daily budget saved.')}>
              {saving === 'budget' ? 'Saving...' : 'Save'}
            </button>
          </div>
        </div>
        <p className="settings-note">Lowering it applies at once. Raising it applies from the next wake. The agents stop for the day when it is spent.</p>
      </section>

      <section className="card mb-16" aria-labelledby="settings-market">
        <h2 className="card-title" id="settings-market">Market window</h2>
        <div className="input-group">
          <label className="input-label" htmlFor="watchlist">Up to 5 tickers the agents can see, separated by commas</label>
          <div className="flex gap-8">
            <input id="watchlist" className="input" type="text" autoCapitalize="characters" spellCheck={false}
              value={watchlist} onChange={event => setWatchlist(event.target.value)} aria-invalid={!tickersValid} />
            <button className="btn btn-primary" aria-label="Save watchlist" disabled={saving !== null || !tickersValid || tickers.join(',') === savedTickers}
              onClick={() => save('watchlist', { watchlist: tickers }, 'Market watchlist saved.')}>
              {saving === 'watchlist' ? 'Saving...' : 'Save'}
            </button>
          </div>
        </div>
        {!tickersValid && <p className="settings-error" role="alert">Use 1 to 5 tickers, like SPY or BRK.B.</p>}
        <div className="input-group mt-8">
          <label className="input-label" htmlFor="subreddits">Up to 5 subreddits the agents can see, separated by commas</label>
          <div className="flex gap-8">
            <input id="subreddits" className="input" type="text" spellCheck={false}
              value={subreddits} onChange={event => setSubreddits(event.target.value)} aria-invalid={!subsValid} />
            <button className="btn btn-primary" aria-label="Save subreddits" disabled={saving !== null || !subsValid || subs.join(',') === savedSubs}
              onClick={() => save('subreddits', { subreddits: subs }, 'Subreddits saved.')}>
              {saving === 'subreddits' ? 'Saving...' : 'Save'}
            </button>
          </div>
        </div>
        {!subsValid && <p className="settings-error" role="alert">Use 1 to 5 subreddit names, like stocks or r/investing.</p>}
        <div className="grid-2 mt-8">
          <div className="input-group">
            <label className="input-label" htmlFor="options-symbol">Options ticker (one, also on the watchlist)</label>
            <div className="flex gap-8">
              <input id="options-symbol" className="input" type="text" autoCapitalize="characters" spellCheck={false}
                value={optionsSymbol} onChange={event => setOptionsSymbol(event.target.value)} aria-invalid={!optionsValid} />
              <button className="btn btn-primary" aria-label="Save options ticker"
                disabled={saving !== null || !optionsValid || optionsSymbol.trim().toUpperCase() === (settings.options_symbol ?? 'SPY')}
                onClick={() => save('options', { options_symbol: optionsSymbol.trim().toUpperCase() }, 'Options ticker saved.')}>
                {saving === 'options' ? 'Saving...' : 'Save'}
              </button>
            </div>
          </div>
          <div className="input-group">
            <label className="input-label" htmlFor="data-account">Data account (whose paper key reads market data)</label>
            <select id="data-account" className="input" value={settings.data_account ?? ''} disabled={saving !== null}
              onChange={event => { if (event.target.value) void save('data_account', { data_account: event.target.value }, 'Data account saved.') }}>
              <option value="">First agent with a full key pair</option>
              {SLOTS.filter(slot => slot.id !== 'witness').map(slot => <option key={slot.id} value={slot.id}>{slot.name}</option>)}
            </select>
          </div>
        </div>
        {!optionsValid && <p className="settings-error" role="alert">Use one ticker, like SPY.</p>}
        <p className="settings-note">Read-only prices from Alpaca's free feed, read with the data account's paper key, refreshed at most every 15 minutes.
          Each choice sees one line of it, and an agent that asks a question gets the figures. Options (indicative and delayed, every
          30 minutes in market hours), headlines (hourly), X posts and Reddit's hot posts (every two hours) are shown under it.
          Nothing here can trade or post.</p>
      </section>

      <section className="card mb-16" aria-labelledby="settings-trading">
        <h2 className="card-title" id="settings-trading">Paper trading</h2>
        <p className="settings-help">Each agent has its own $10,000 paper account. Turning an agent off stops its new trades;
          it can still close what it holds.</p>
        <div className="settings-switches">
          {REHEARSAL_AGENTS.map(agent => {
            const on = settings.trading?.[agent.id] === true
            return <label key={agent.id} className="settings-switch">
              <input type="checkbox" checked={on} disabled={saving !== null}
                onChange={() => void save(`trading.${agent.id}`, { trading: { [agent.id]: !on } },
                  `${agent.name} ${on ? 'can no longer open new trades' : 'can now open trades'}.`)} />
              <span>{agent.name} can open trades</span>
            </label>
          })}
        </div>
      </section>

      <section className="card mb-16" aria-labelledby="settings-check">
        <h2 className="card-title" id="settings-check">Connection</h2>
        <p className="settings-help">Checks your OpenRouter key and each model you chose, then every saved data, news and paper-account key
          with one small read (Alpha Vantage's uses 1 of its 25 free daily reads; Brave's uses 1 search). Public.com, eToro and
          SignalStack are never called. Free models get a tiny reply test with every
          price cap at zero; paid models get an endpoint check, so no paid reply is sent. Free tests count toward
          {' '}<a href={check?.free_limits_url ?? 'https://openrouter.ai/collections/free-models'} target="_blank" rel="noreferrer">OpenRouter's free-model limits</a>.
          It checks the saved settings, so save first.</p>
        <button className="btn btn-primary" disabled={checking} onClick={() => void runCheck()}>
          {checking ? 'Checking...' : 'Check connection'}
        </button>
        {checkError && <div className="error-msg mt-8" role="alert">{checkError}</div>}
        {check && <div className="settings-check" aria-live="polite">
          <p className="settings-check-summary">{check.status === 'ok' ? 'Everything answered.'
            : check.status === 'warn' ? 'Working, with something to look at.' : 'Something is not working.'}
            {' '}<span className="settings-note">Checked {new Date(check.checked_at).toLocaleString()}</span></p>
          <ul className="settings-check-list">
            <li className={`check-${check.key.status}`}><span className="check-mark">{MARK[check.key.status]}</span>
              <span><strong>OpenRouter key</strong> {check.key.message}</span></li>
            {check.models.map(row => <li key={row.model} className={`check-${row.status}`}>
              <span className="check-mark">{MARK[row.status]}</span>
              <span><strong>{row.used_by.join(', ')}</strong> <code>{row.model}</code>
                {' '}<span className="tag">{row.kind}</span> {row.message}</span>
            </li>)}
            {check.unset.map(name => <li key={name} className={name === 'Witness' ? 'check-ok' : 'check-warn'}>
              <span className="check-mark">{name === 'Witness' ? '–' : MARK.warn}</span>
              <span><strong>{name}</strong> {name === 'Witness' ? 'No model yet. That is fine for now.' : 'No model chosen, so this agent cannot wake.'}</span>
            </li>)}
          </ul>
          {check.services && check.services.length > 0 && <>
            <h3 className="settings-check-heading">Data, news and paper accounts</h3>
            <ul className="settings-check-list">
              {check.services.map(row => <li key={row.service}
                className={row.status === 'unset' || row.status === 'skipped' ? 'check-idle' : `check-${row.status}`}>
                <span className="check-mark">{row.status === 'unset' || row.status === 'skipped' ? '–' : MARK[row.status]}</span>
                <span><strong>{row.service}</strong> {row.message}</span>
              </li>)}
            </ul>
          </>}
        </div>}
      </section>

      <section className="card mb-16" aria-labelledby="settings-secrets">
        <h2 className="card-title" id="settings-secrets">Data and broker keys</h2>
        <p className="settings-help">Stored on your server for the market-data and paper-trading steps. Nothing uses them yet, and like the OpenRouter key they are never shown again.</p>
        {SECRET_GROUPS.map(group => {
          const routes = group.id === 'routes'
          const count = group.items.filter(item => settings.secrets?.[item.id]?.set).length + (routes && settings.key.set ? 1 : 0)
          // Model routes stays open, so a missing model key is seen without opening anything.
          return <details className="settings-group" key={group.id} open={routes || undefined}>
          <summary><span className="settings-group-title">{group.title}</span>
            <span className="settings-note">{count} of {group.items.length + (routes ? 1 : 0)} set</span></summary>
          <p className="settings-note">{group.help}</p>
        <div className="settings-secrets">
          {routes && <form className="input-group settings-secret" onSubmit={event => {
            event.preventDefault()
            if (key.trim()) void save('key', { openrouter_key: key.trim() }, 'Key saved. It is stored on the server and never shown again.')
          }}>
            <label className="input-label" htmlFor="openrouter-key">OpenRouter key</label>
            <span className="settings-note">{settings.key.set ? <>Set, ends in <code>…{settings.key.ends_with}</code></> : 'Not set: the agents cannot wake with real models.'}</span>
            <div className="flex gap-8">
              <input id="openrouter-key" className="input" type="password" autoComplete="off" spellCheck={false}
                value={key} placeholder="sk-or-..." onChange={event => setKey(event.target.value)} />
              <button type="submit" className="btn btn-primary" disabled={saving !== null || !key.trim()} aria-label="Save OpenRouter key">
                {saving === 'key' ? 'Saving...' : 'Save'}
              </button>
              {settings.key.set && <button type="button" className="btn btn-ghost" disabled={saving !== null} aria-label="Remove OpenRouter key"
                onClick={() => { if (window.confirm('Remove the OpenRouter key? Real wakes stop until a new key is saved.')) void save('remove', { openrouter_key: '' }, 'Key removed. Real wakes are off until a new key is saved.') }}>
                Remove
              </button>}
            </div>
            <span className="settings-note">For agents whose model does not start with relayai/.</span>
          </form>}
          {group.items.map(item => {
            const state = settings.secrets?.[item.id]
            const draft = secretDrafts[item.id] ?? ''
            return <form className="input-group settings-secret" key={item.id} onSubmit={event => {
              event.preventDefault()
              if (draft.trim()) void save(`secret.${item.id}`, { secrets: { [item.id]: draft.trim() } }, `${item.name} saved.`)
            }}>
              <label className="input-label" htmlFor={`secret-${item.id}`}>{item.name}</label>
              <span className="settings-note">{state?.error === 'secret_unreadable' ? 'Credential unreadable. Replace it or try removing it.' : state?.set ? <>Set, ends in <code>…{state.ends_with}</code></> : 'Not set'}</span>
              <div className="flex gap-8">
                <input id={`secret-${item.id}`} className="input" type="password" autoComplete="off" spellCheck={false}
                  value={draft} placeholder={item.placeholder} onChange={event => setSecretDrafts(current => ({ ...current, [item.id]: event.target.value }))} />
                <button type="submit" className="btn btn-primary" disabled={saving !== null || !draft.trim()} aria-label={`Save ${item.name}`}>
                  {saving === `secret.${item.id}` ? 'Saving...' : 'Save'}
                </button>
                {(state?.set || state?.error) && <button type="button" className="btn btn-ghost" disabled={saving !== null} aria-label={`Remove ${item.name}`}
                  onClick={() => { if (window.confirm(`Remove the ${item.name} key?`)) void save(`secret.${item.id}`, { secrets: { [item.id]: '' } }, `${item.name} removed.`) }}>
                  Remove
                </button>}
              </div>
              {item.note && <span className="settings-note">{item.note}</span>}
            </form>
          })}
        </div>
        </details>
        })}
      </section>

      <section className="card" aria-labelledby="settings-history">
        <h2 className="card-title" id="settings-history">Recent changes</h2>
        {settings.history.length === 0 ? <p className="settings-note">Nothing has been changed yet.</p> :
          <ul className="settings-history">{settings.history.map((row, index) => <li key={`${row.changed_at}-${row.field}-${index}`}>
            <time dateTime={row.changed_at}>{new Date(row.changed_at).toLocaleString()}</time>
            <span>{fieldName(row.field)}: {String(row.value)}</span>
          </li>)}</ul>}
      </section>
    </div>
  )
}
