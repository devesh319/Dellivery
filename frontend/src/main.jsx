import { StrictMode, useEffect, useRef, useState } from 'react'
import { createRoot } from 'react-dom/client'
import './styles.css'

const inr = new Intl.NumberFormat('en-IN', { style: 'currency', currency: 'INR', maximumFractionDigits: 4 })
const number = new Intl.NumberFormat('en-IN', { maximumFractionDigits: 1 })
const time = new Intl.DateTimeFormat('en-IN', { timeStyle: 'short', timeZone: 'Asia/Kolkata' })
const dateTime = new Intl.DateTimeFormat('en-IN', { dateStyle: 'medium', timeStyle: 'short', timeZone: 'Asia/Kolkata' })
const languages = { en: 'English', hi: 'Hindi', hinglish: 'Hinglish', ta: 'Tamil' }
const closedStatuses = ['resolved', 'abuse_closed', 'stopping', 'opted_out']
const pendingWriteDetail = 'TMS write pending retry'

async function api(path, { body, signal } = {}) {
  const headers = {}
  const token = new URLSearchParams(window.location.hash.slice(1)).get('access')
  if (token && path.startsWith('/api/chat/conversations/')) headers['X-Customer-Chat-Token'] = token
  if (body) headers['Content-Type'] = 'application/json'
  const response = await fetch(path, {
    headers,
    cache: 'no-store', signal,
    ...(body && {
      method: 'POST',
      body: JSON.stringify(body),
    }),
  })
  if (response.status === 204) return null
  const isJson = response.headers.get('content-type')?.includes('application/json')
  if (!isJson) {
    throw new Error(response.ok ? 'Unexpected server response' : `Server error (HTTP ${response.status})`)
  }
  const result = await response.json()
  if (!response.ok) throw new Error(result.detail || 'Request failed')
  return result
}

function usePolling(path) {
  const [result, setResult] = useState(null)
  const [version, setVersion] = useState(0)
  useEffect(() => {
    if (!path) return
    const controller = new AbortController()
    let timer
    async function poll() {
      if (document.hidden) {
        timer = setTimeout(poll, 4000)
        return
      }
      try {
        const data = await api(path, { signal: controller.signal })
        if (!controller.signal.aborted) setResult({ path, data })
      } catch (error) {
        if (!controller.signal.aborted) {
          setResult(previous => ({ path, data: previous?.path === path ? previous.data : undefined, error: error.message }))
        }
      } finally {
        if (!controller.signal.aborted) timer = setTimeout(poll, 4000)
      }
    }
    function onVisible() {
      if (!document.hidden && !controller.signal.aborted) {
        clearTimeout(timer)
        poll()
      }
    }
    document.addEventListener('visibilitychange', onVisible)
    poll()
    return () => {
      document.removeEventListener('visibilitychange', onVisible)
      controller.abort()
      clearTimeout(timer)
    }
  }, [path, version])
  return { ...(result?.path === path ? result : {}), refresh: () => setVersion(value => value + 1) }
}

function label(value) {
  if (!value) return '—'
  return value.toLowerCase().replaceAll('_', ' ').replace(/^./, character => character.toUpperCase())
}

function ownership(chat) {
  if (!chat) return 'No conversation'
  if (closedStatuses.includes(chat.status)) return label(chat.status)
  if (chat.status === 'writing') return 'Awaiting TMS'
  if (chat.human_takeover) return 'Human takeover'
  return chat.status === 'ops' ? 'Awaiting Ops' : 'AI handling'
}

function tone(chat) {
  if (!chat || closedStatuses.includes(chat.status)) return 'done'
  if (chat.status === 'writing') return 'wait'
  if (chat.human_takeover) return 'human'
  return chat.status === 'ops' ? 'ops' : 'ai'
}

function MessageList({ messages, simulator = false }) {
  const end = useRef(null)
  const lastId = messages.at(-1)?.id
  useEffect(() => {
    if (end.current) end.current.parentElement.scrollTop = end.current.parentElement.scrollHeight
  }, [lastId])
  return (
    <div className={`transcript ${simulator ? 'simulator-transcript' : ''}`} role="log" aria-label="Chat transcript">
      {!messages.length && <p className="empty">No messages yet.</p>}
      {messages.map(message => (
        <article key={message.id} className={`bubble ${message.role === 'customer' ? 'customer-bubble' : 'staff-bubble'}`}>
          {!simulator && <strong>{{ customer: 'Customer', agent: 'AI agent', ops: 'Ops agent' }[message.role] ?? message.role}</strong>}
          <p>{simulator && message.role === 'agent' && message.text.includes('[address]')
            ? 'To review the full address, open your private customer chat link.'
            : message.text}</p>
          <time dateTime={message.created_at} title={dateTime.format(new Date(message.created_at))}>
            {time.format(new Date(message.created_at))}
          </time>
        </article>
      ))}
      <div ref={end} />
    </div>
  )
}

function Composer({ onSend, busy, placeholder, button, disabled = false }) {
  const [text, setText] = useState('')
  async function submit(event) {
    event.preventDefault()
    if (disabled || busy || !text.trim()) return
    if (await onSend(text.trim())) setText('')
  }
  return (
    <form className="composer" onSubmit={submit}>
      <textarea aria-label={placeholder} placeholder={placeholder} rows={1} maxLength={2000}
        value={text} onChange={event => setText(event.target.value)} disabled={disabled}
        onKeyDown={event => {
          if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) {
            event.preventDefault()
            event.currentTarget.form.requestSubmit()
          }
        }} />
      <button className="primary" disabled={busy || disabled || !text.trim()}>{busy ? 'Sending…' : button}</button>
    </form>
  )
}

const kpis = [
  ['contacted', 'Contacted', number],
  ['resolved', 'Resolved', number],
  ['rescued_count', 'Rescued', number],
  ['rescued_pct', 'Rescue rate', new Intl.NumberFormat('en-IN', { style: 'percent', maximumFractionDigits: 1 })],
  ['median_time_to_resolve_mins', 'Median resolution', new Intl.NumberFormat('en-IN', { style: 'unit', unit: 'minute', maximumFractionDigits: 1 })],
  ['cost_per_rescued_inr', 'Cost per rescue', inr],
]

const filterFields = [['status', 'NDR status'], ['conversation_status', 'Chat status'], ['brand', 'Brand'], ['reason_code', 'Reason'], ['language', 'Language']]
const defaultFilterOptions = {
  status: ['open', 'closed'],
  conversation_status: ['open', 'collecting', 'confirming', 'writing', 'stopping', 'resolved', 'ops', 'abuse_closed', 'opted_out'],
  reason_code: ['CUSTOMER_NOT_REACHABLE', 'ADDRESS_ISSUE', 'FUTURE_DELIVERY_REQUESTED', 'CUSTOMER_REFUSED', 'COD_NOT_READY'],
  language: Object.keys(languages),
}
const pageLimit = 100
const filterValue = (row, field) => {
  if (field === 'language') return row.latest_conversation?.language
  if (field === 'conversation_status') return row.latest_conversation?.status
  return row[field]
}
const filterLabel = (field, value) => field === 'brand' ? value : field === 'language' ? languages[value] ?? value : label(value)

function timelineLabel(event) {
  if (event.event_type === 'HUMAN_TAKEOVER') return event.human_takeover ? 'Ops took over' : 'Handed back to AI'
  if (event.event_type === 'HUMAN_REPLY') return 'Ops sent a reply'
  if (event.event_type === 'CUSTOMER_MESSAGE') return 'Customer sent a message'
  const parts = event.event_type.split(':').map(part => label(part.replace('->', ' → ')))
  if (event.tms_http_status) parts.push(`HTTP ${event.tms_http_status}`)
  return parts.join(' · ')
}

function ShipmentDetail({ awb, onClose, refreshList }) {
  const panel = useRef(null)
  const detail = usePolling(`/api/ops/shipments/${encodeURIComponent(awb)}`)
  const [actionError, setActionError] = useState('')
  const [pending, setPending] = useState('')
  const shipment = detail.data
  const chat = shipment?.latest_conversation
  const closed = chat && (closedStatuses.includes(chat.status) ||
    shipment.conversations.some(item => ['stopping', 'opted_out'].includes(item.status)))

  useEffect(() => {
    panel.current.scrollIntoView({ block: 'nearest' })
  }, [])

  async function perform(action, body) {
    setPending(action)
    setActionError('')
    try {
      await api(`/api/ops/conversations/${chat.id}/${action}`, { body })
      return true
    } catch (error) {
      setActionError(error.message === pendingWriteDetail ? 'TMS still hasn’t accepted the request.' : error.message)
      return false
    } finally {
      detail.refresh()
      refreshList()
      setPending('')
    }
  }

  return (
    <aside className="detail" ref={panel} aria-label="Shipment details">
      <header className="detail-header">
        <div>
          <h2>{awb}</h2>
          {shipment && <p>{[shipment.brand, label(shipment.reason_code), label(shipment.status)].filter(Boolean).join(' · ')}</p>}
          {chat?.attempted_at && <p>Failed attempt {dateTime.format(new Date(chat.attempted_at))}</p>}
        </div>
        <button className="close" type="button" onClick={onClose} aria-label="Close shipment details">×</button>
      </header>
      {(detail.error || actionError) && <p className="error" role="alert">{actionError || detail.error}</p>}
      {!shipment && !detail.error && <p className="empty">Loading shipment…</p>}
      {shipment && <>
        {chat && <div className="detail-actions">
          <span className="pill" data-tone={tone(chat)}>{ownership(chat)}</span>
          <a href={shipment.customer_chat_url || `/chat/${chat.id}`} target="_blank" rel="noreferrer">Open customer chat ↗</a>
          {(chat.status === 'stopping' || (chat.status === 'writing' && !chat.human_takeover && !closed)) &&
            <button className="primary" disabled={!!pending} onClick={() => perform('retry-write', {})}>
              {pending === 'retry-write' ? 'Retrying…' : 'Retry TMS write'}
            </button>}
          {!closed && !chat.automatic_outreach && !chat.human_takeover && chat.status !== 'writing' && chat.status !== 'ops' &&
            <button className="primary" disabled={!!pending} onClick={() => perform('remind', {})}>
              {pending === 'remind' ? 'Sending…' : chat.reminder_sent ? 'Escalate to Ops' : 'Send reminder'}
            </button>}
          {!closed && <button className="primary takeover" disabled={!!pending}
            onClick={() => perform('takeover', { human_takeover: !chat.human_takeover })}>
            {chat.human_takeover ? 'Hand Back to AI' : 'Take Over'}
          </button>}
        </div>}
        <div className="detail-grid">
          <section className="transcript-panel">
            <h3>Ops transcript · personal details masked</h3>
            <MessageList messages={shipment.messages} />
            {chat?.human_takeover && !closed && <Composer key={chat.id} onSend={text => perform('reply', { text })}
              busy={pending === 'reply'} disabled={pending === 'takeover'} placeholder="Write a reply as Ops" button="Send" />}
          </section>
          <section className="timeline-panel">
            <h3>Event timeline</h3>
            {!shipment.timeline_events.length && <p className="empty">No events yet.</p>}
            <ol className="timeline">
              {shipment.timeline_events.map(event => (
                <li key={event.id}>
                  <strong>{timelineLabel(event)}</strong>
                  <time dateTime={event.created_at}>{dateTime.format(new Date(event.created_at))}</time>
                </li>
              ))}
            </ol>
          </section>
        </div>
      </>}
    </aside>
  )
}

function OpsConsole() {
  const awbInput = useRef(null)
  const [awbSearch, setAwbSearch] = useState('')
  const [filters, setFilters] = useState({})
  const [limit, setLimit] = useState(pageLimit)
  const [selected, setSelected] = useState(null)
  const awbQuery = awbSearch.trim()
  const params = new URLSearchParams({ limit: String(limit) })
  for (const [field] of filterFields) {
    if (filters[field]) params.set(field, filters[field])
  }
  if (awbQuery) params.set('q', awbQuery)
  const metrics = usePolling('/api/ops/metrics')
  const shipments = usePolling(`/api/ops/shipments?${params.toString()}`)
  const hasFilters = Object.values(filters).some(Boolean)
  const rows = shipments.data ?? []
  const visible = rows
  const error = metrics.error || shipments.error

  function updateAwbSearch(value) {
    setAwbSearch(value)
    setLimit(pageLimit)
    if (selected && !selected.toLowerCase().includes(value.trim().toLowerCase())) setSelected(null)
  }

  return (
    <>
      <header className="masthead">
        <div className="brand"><span className="brand-mark" aria-hidden="true">D</span>Dellivery</div>
        <span className={`feed ${error ? 'feed-error' : ''}`}>
          {error ? 'Connection interrupted' : shipments.data && metrics.data ? 'Live feed' : 'Connecting'}
        </span>
      </header>
      <main className="workspace mx-auto w-full">
        <div className="page-title">
          <h1>Ops Console</h1>
          <p>Follow failed deliveries and step in when a customer needs a person.</p>
        </div>
        <section className="kpis grid" aria-label="Pilot metrics">
          {kpis.map(([key, title, format]) => {
            const value = metrics.data?.[key]
            return <div className="kpi" key={key} data-key={key}
              style={key === 'rescued_pct' ? { '--pct': `${value ?? 0}%` } : undefined}>
              <p>{title}</p>
              <strong>{value == null ? '—' : format.format(key === 'rescued_pct' ? value / 100 : value)}</strong>
            </div>
          })}
        </section>
        {error && <p className="error" role="alert">{error}</p>}
        <div className={`work-grid ${selected ? 'with-detail' : ''}`}>
          <section className="shipments" aria-labelledby="shipments-heading">
            <div className="section-heading">
              <h2 id="shipments-heading">Shipments</h2>
              {shipments.data && <span className="shipment-count" role="status" aria-label="Matching shipments">
                {number.format(rows.length)}{rows.length === limit ? '+' : ''} shown
              </span>}
              <div className="awb-search" role="search" aria-label="Shipments">
                <input ref={awbInput} type="search" aria-label="Search by AWB" placeholder="Search by AWB" value={awbSearch}
                  autoComplete="off" spellCheck={false} onChange={event => updateAwbSearch(event.target.value)}
                  onKeyDown={event => {
                    if (event.key === 'Escape' && awbSearch) updateAwbSearch('')
                  }} />
                {awbSearch && <button className="awb-clear" type="button" aria-label="Clear AWB search" onClick={() => {
                  updateAwbSearch('')
                  awbInput.current.focus()
                }}><span aria-hidden="true">×</span></button>}
              </div>
            </div>
            <div className="filters flex flex-wrap">
              {filterFields.map(([field, title]) => {
                const options = [...new Set((defaultFilterOptions[field] ?? [])
                  .concat(rows.map(row => filterValue(row, field)).filter(Boolean))
                  .concat(filters[field] ? [filters[field]] : []))].sort()
                return (
                  <label key={field}>
                    {title}
                    <select value={filters[field] ?? ''} onChange={event => { setFilters({ ...filters, [field]: event.target.value }); setLimit(pageLimit) }}>
                      <option value="">All</option>
                      {options.map(value => <option key={value} value={value}>{filterLabel(field, value)}</option>)}
                    </select>
                  </label>
                )
              })}
              {hasFilters && <button className="reset" onClick={() => { setFilters({}); setLimit(pageLimit) }}>Clear filters</button>}
            </div>
            <div className="table-scroll">
              <table>
                <thead><tr>
                  <th>AWB / Brand</th><th>Reason</th><th>NDR status</th><th>Language</th><th>Conversation</th>
                </tr></thead>
                <tbody>
                  {visible.map(row => (
                    <tr key={row.awb} className={row.awb === selected ? 'selected' : ''}>
                      <td><button className="awb" aria-expanded={row.awb === selected}
                        onClick={() => setSelected(row.awb === selected ? null : row.awb)}>{row.awb}</button>
                        <small>{row.brand ?? '—'}</small></td>
                      <td>{label(row.reason_code)}</td>
                      <td><span className="pill">{label(row.status)}</span></td>
                      <td>{filterLabel('language', row.latest_conversation?.language) ?? '—'}</td>
                      <td><span className="pill" data-tone={tone(row.latest_conversation)}>{ownership(row.latest_conversation)}</span></td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {!visible.length && <p className="empty">{shipments.data
                ? awbQuery ? `No shipments match this AWB${hasFilters ? ' with the current filters' : ''}.`
                  : hasFilters ? 'No shipments match these filters.' : 'No shipments have been imported yet.'
                : shipments.error ? 'Shipment data is unavailable.' : 'Loading shipments…'}</p>}
              {rows.length === limit && limit < 500 && <div className="filters">
                <button className="reset" type="button" onClick={() => setLimit(value => Math.min(value + pageLimit, 500))}>
                  Load more (showing {number.format(rows.length)})
                </button>
              </div>}
            </div>
          </section>
          {selected && <ShipmentDetail key={selected} awb={selected} onClose={() => setSelected(null)}
            refreshList={() => { shipments.refresh(); metrics.refresh() }} />}
        </div>
      </main>
    </>
  )
}

function CustomerChat({ conversationId }) {
  const path = `/api/chat/conversations/${conversationId}`
  const chat = usePolling(path)
  const [sent, setSent] = useState(null)
  const [busy, setBusy] = useState(false)
  const [sendError, setSendError] = useState('')
  const data = sent && (sent.messages.at(-1)?.id ?? 0) > (chat.data?.messages.at(-1)?.id ?? 0) ? sent : chat.data

  async function send(text) {
    setBusy(true)
    setSendError('')
    try {
      const result = await api(`${path}/messages`, { body: { text } })
      setSent(result)
      return true
    } catch (error) {
      if (error.message === pendingWriteDetail) return true
      setSendError(error.message)
      return false
    } finally {
      chat.refresh()
      setBusy(false)
    }
  }

  return (
    <main className="simulator">
      <header className="chat-header">
        <span className="brand-mark" aria-hidden="true">D</span>
        <div><h1>Dellivery Support</h1>
          <p>{data ? [data.awb, ownership(data.conversation)].join(' · ') : 'Customer chat'}</p></div>
      </header>
      {(sendError || chat.error) && <p className="error" role="alert">{sendError || chat.error}</p>}
      {data ? <>
        <MessageList messages={data.messages} simulator />
        {data.conversation.status === 'writing' &&
          <p className="chat-closed" role="status">We received your confirmation. Your delivery change is pending.</p>}
        {data.messaging_closed && data.conversation.status !== 'opted_out'
          ? <p className="chat-closed">This conversation is closed.</p>
          : !data.can_send ? <p className="chat-closed">Open your private customer link to reply.</p>
          : <Composer onSend={send} busy={busy} placeholder="Type a message" button="Send" />}
      </> : !chat.error && <p className="empty">Loading conversation…</p>}
    </main>
  )
}

const conversationMatch = window.location.pathname.match(/^\/chat\/(\d+)\/?$/)
createRoot(document.getElementById('root')).render(
  <StrictMode>{conversationMatch ? <CustomerChat conversationId={conversationMatch[1]} /> : <OpsConsole />}</StrictMode>,
)
