import { type FormEvent, useCallback, useEffect, useMemo, useRef, useState } from 'react'
import {
  Activity, AlertTriangle, AudioLines, Bot, Check, CheckCircle2, Command,
  Cpu, Eye, EyeOff, Gauge, History, Layers, Mic, MicOff,
  MousePointer2, OctagonAlert, Pause, Play, Radio, ShieldCheck,
  Square, Timer, Volume2, VolumeX, X,
  type LucideIcon,
} from 'lucide-react'
import { OrbitCore } from './components/OrbitCoreWrapper'
import type { OrbitVisualState } from './components/OrbitCore'
import type {
  ActionItem, AudioDevice, BenchmarkReport, LiveScreenFrame, LogItem, Metric,
  PipelineBenchmarkReport, Preferences,
  Status, TaskDoc, TaskHistoryItem,
} from './types'

type SectionId =
  | 'command-deck'
  | 'activity-history'
  | 'voice-privacy'
  | 'benchmarks'

type NavItem = {
  id: SectionId
  label: string
  breadcrumb: string
  icon: LucideIcon
}

const NAV_ITEMS: NavItem[] = [
  { id: 'command-deck', label: 'Command Deck', breadcrumb: 'Command Deck', icon: Command },
  { id: 'activity-history', label: 'Activity & History', breadcrumb: 'Activity & History', icon: Activity },
  { id: 'voice-privacy', label: 'Voice & Privacy', breadcrumb: 'Voice & Privacy', icon: Mic },
  { id: 'benchmarks', label: 'Performance & Benchmarks', breadcrumb: 'Performance & Benchmarks', icon: Gauge },
]

const VALID_SECTION_IDS = new Set<SectionId>(NAV_ITEMS.map(item => item.id))
const ENV_API = (import.meta.env.VITE_API_URL as string | undefined)?.trim().replace(/\/+$/, '')
const IS_HOSTED = window.location.hostname.endsWith('.vercel.app') || window.location.hostname.endsWith('.onrender.com')
const API = ENV_API
  ? ENV_API
  : window.location.port === '5173' || window.location.hostname.endsWith('.vercel.app')
    ? 'http://127.0.0.1:8765'
    : window.location.origin
const WS_URL = `${API.replace(/^http/, 'ws')}/ws`

function getInitialSection(): SectionId {
  const hash = window.location.hash.replace('#', '') as SectionId
  return VALID_SECTION_IDS.has(hash) ? hash : 'command-deck'
}

function timeLabel(timestamp?: number | null) {
  if (!timestamp) return '—'
  return new Date(timestamp * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' })
}

function MetricCard({ label, value, unit, icon: Icon, hint }: { label: string; value: string; unit?: string; icon: LucideIcon; hint: string }) {
  return (
    <div className="metric-card">
      <div className="metric-top"><span>{label}</span><span className="metric-icon"><Icon size={15} /></span></div>
      <div className="metric-value">{value}{unit && <small>{unit}</small>}</div>
      <div className="metric-hint">{hint}</div>
    </div>
  )
}

function riskBadgeClass(risk?: string) {
  if (risk === 'high') return 'badge-risk high'
  if (risk === 'medium') return 'badge-risk medium'
  return 'badge-risk low'
}

function App() {
  const [status, setStatus] = useState<Status | null>(null)
  const [connected, setConnected] = useState(false)
  const [reconnectCount, setReconnectCount] = useState(0)
  const [transcript, setTranscript] = useState('')
  const [transcriptFinal, setTranscriptFinal] = useState(false)
  const [pending, setPending] = useState<ActionItem[]>([])
  const [logs, setLogs] = useState<LogItem[]>([])
  const [metrics, setMetrics] = useState<Metric[]>([])
  const [taskHistory, setTaskHistory] = useState<TaskHistoryItem[]>([])
  const [currentTask, setCurrentTask] = useState<TaskDoc | null>(null)
  const [liveFrame, setLiveFrame] = useState<LiveScreenFrame | null>(null)
  const [audioDevices, setAudioDevices] = useState<AudioDevice[]>([])
  const [ttsVoices, setTtsVoices] = useState<string[]>([])
  const [ttsEnabled, setTtsEnabled] = useState(true)
  const [commandText, setCommandText] = useState('')
  const [preferences, setPreferences] = useState<Preferences | null>(null)
  const [benchmarkReport, setBenchmarkReport] = useState<BenchmarkReport | null>(null)
  const [pipelineBench, setPipelineBench] = useState<PipelineBenchmarkReport | null>(null)
  const [benchmarkInstruction, setBenchmarkInstruction] = useState('Click the browser address bar.')
  const [benchmarkRepeats, setBenchmarkRepeats] = useState(2)
  const [wakePhraseDraft, setWakePhraseDraft] = useState('hey orbit')
  const [busyAction, setBusyAction] = useState<string | null>(null)

  const [activeSection, setActiveSection] = useState<SectionId>(getInitialSection)
  const [highlightedSection, setHighlightedSection] = useState<SectionId | null>(null)
  const manualScrollLockRef = useRef<number | null>(null)
  const highlightTimerRef = useRef<number | null>(null)
  const activeSectionRef = useRef<SectionId>(activeSection)

  useEffect(() => { activeSectionRef.current = activeSection }, [activeSection])

  const addLog = useCallback((item: LogItem) => {
    setLogs(old => [item, ...old].slice(0, 80))
  }, [])

  const scrollToSection = useCallback((sectionId: SectionId, behaviorOverride?: ScrollBehavior) => {
    const prefersReducedMotion = window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false
    const behavior: ScrollBehavior = behaviorOverride ?? (prefersReducedMotion ? 'auto' : 'smooth')
    if (sectionId === 'command-deck') {
      window.scrollTo({ top: 0, behavior })
      return
    }
    const target = document.getElementById(sectionId)
    if (target) target.scrollIntoView({ behavior, block: 'start' })
  }, [])

  const triggerSectionHighlight = useCallback((sectionId: SectionId) => {
    if (highlightTimerRef.current != null) window.clearTimeout(highlightTimerRef.current)
    setHighlightedSection(null)
    window.requestAnimationFrame(() => {
      setHighlightedSection(sectionId)
      highlightTimerRef.current = window.setTimeout(() => {
        setHighlightedSection(current => (current === sectionId ? null : current))
        highlightTimerRef.current = null
      }, 1150)
    })
  }, [])

  const handleNavigate = useCallback((sectionId: SectionId) => {
    setActiveSection(sectionId)
    activeSectionRef.current = sectionId
    if (manualScrollLockRef.current != null) window.clearTimeout(manualScrollLockRef.current)
    manualScrollLockRef.current = window.setTimeout(() => { manualScrollLockRef.current = null }, 900)
    const nextHash = sectionId === 'command-deck' ? window.location.pathname + window.location.search : `#${sectionId}`
    if (window.location.hash !== (sectionId === 'command-deck' ? '' : `#${sectionId}`)) {
      window.history.replaceState(null, '', nextHash)
    }
    scrollToSection(sectionId)
    triggerSectionHighlight(sectionId)
  }, [scrollToSection, triggerSectionHighlight])

  useEffect(() => {
    const initialHash = window.location.hash.replace('#', '') as SectionId
    if (VALID_SECTION_IDS.has(initialHash) && initialHash !== 'command-deck') {
      window.requestAnimationFrame(() => scrollToSection(initialHash, 'auto'))
    }
    const onHash = () => {
      const next = getInitialSection()
      setActiveSection(next)
      activeSectionRef.current = next
      scrollToSection(next)
      triggerSectionHighlight(next)
    }
    window.addEventListener('hashchange', onHash)
    return () => {
      window.removeEventListener('hashchange', onHash)
      if (manualScrollLockRef.current != null) window.clearTimeout(manualScrollLockRef.current)
      if (highlightTimerRef.current != null) window.clearTimeout(highlightTimerRef.current)
    }
  }, [scrollToSection, triggerSectionHighlight])

  useEffect(() => {
    if (typeof IntersectionObserver === 'undefined') return
    const ratios = new Map<SectionId, number>()
    const observer = new IntersectionObserver(
      (entries) => {
        for (const entry of entries) {
          const id = entry.target.id as SectionId
          if (VALID_SECTION_IDS.has(id)) ratios.set(id, entry.isIntersecting ? entry.intersectionRatio : 0)
        }
        if (manualScrollLockRef.current != null) return
        if (window.scrollY < 48) { setActiveSection('command-deck'); return }
        let bestId: SectionId | null = null
        let bestRatio = 0
        for (const item of NAV_ITEMS) {
          const r = ratios.get(item.id) ?? 0
          if (r > bestRatio) { bestRatio = r; bestId = item.id }
        }
        if (bestId && bestRatio >= 0.15) setActiveSection(bestId)
      },
      { rootMargin: '-90px 0px -35% 0px', threshold: [0, 0.15, 0.35, 0.6, 0.85] },
    )
    for (const item of NAV_ITEMS) {
      const el = document.getElementById(item.id)
      if (el) observer.observe(el)
    }
    const onScrollTop = () => {
      if (manualScrollLockRef.current == null && window.scrollY < 48 && activeSectionRef.current !== 'command-deck') {
        setActiveSection('command-deck')
        if (window.location.hash) {
          window.history.replaceState(null, '', window.location.pathname + window.location.search)
        }
      }
    }
    window.addEventListener('scroll', onScrollTop, { passive: true })
    return () => { observer.disconnect(); window.removeEventListener('scroll', onScrollTop) }
  }, [])

  const applyStatusSnapshot = useCallback((data: Status) => {
    setStatus(data)
    if (data.metrics) setMetrics(data.metrics)
    if (data.current_task !== undefined) setCurrentTask(data.current_task ?? null)
    if (data.task_history) setTaskHistory(data.task_history)
  }, [])

  const loadStatus = useCallback(async () => {
    try {
      const healthResp = await fetch(`${API}/health`, { cache: 'no-store' })
      if (!healthResp.ok) throw new Error('Health check failed')
      const health = await healthResp.json()
      if (health?.service !== 'orbit' || health?.status !== 'ok') {
        throw new Error('Unexpected service on port 8765')
      }
      const response = await fetch(`${API}/api/status`, { cache: 'no-store' })
      if (!response.ok) throw new Error('Backend status unavailable')
      applyStatusSnapshot(await response.json() as Status)
      setConnected(true)
      setReconnectCount(0)
    } catch {
      setConnected(false)
      setReconnectCount(prev => prev + 1)
      setPending([])
      setLiveFrame(null)
      setCurrentTask(prev => (prev && (prev.status === 'running' || prev.status === 'planning') ? { ...prev, status: 'failed', error: 'Backend connection lost.' } : prev))
    }
  }, [applyStatusSnapshot])

  const loadMeta = useCallback(async () => {
    try {
      const [micResp, voicesResp, pRes] = await Promise.all([
        fetch(`${API}/api/audio/devices`),
        fetch(`${API}/api/audio/voices`),
        fetch(`${API}/api/preferences`),
      ])
      if (micResp.ok) {
        const micData = await micResp.json()
        if (Array.isArray(micData?.devices)) setAudioDevices(micData.devices as AudioDevice[])
      }
      if (voicesResp.ok) {
        const vData = await voicesResp.json()
        if (Array.isArray(vData?.voices)) setTtsVoices(vData.voices as string[])
      }
      if (pRes.ok) {
        const pData = await pRes.json() as Preferences
        setPreferences(pData)
        setTtsEnabled(pData.tts_enabled)
        setWakePhraseDraft(pData.wake_word_phrase || 'hey orbit')
      }
    } catch { /* backend offline */ }
  }, [])

  useEffect(() => {
    let disposed = false
    let socket: WebSocket | null = null
    let reconnectTimer: number | null = null
    let reconnectDelay = 1500

    const connectSocket = () => {
      if (disposed) return
      try {
        socket = new WebSocket(WS_URL)
      } catch {
        reconnectTimer = window.setTimeout(connectSocket, reconnectDelay)
        reconnectDelay = Math.min(reconnectDelay * 1.5, 8000)
        return
      }
      socket.onopen = () => {
        if (disposed) return
        reconnectDelay = 1500
        setConnected(true)
        loadStatus()
        loadMeta()
      }
      socket.onclose = () => {
        if (disposed) return
        if (reconnectTimer != null) window.clearTimeout(reconnectTimer)
        reconnectTimer = window.setTimeout(connectSocket, reconnectDelay)
        reconnectDelay = Math.min(reconnectDelay * 1.5, 8000)
      }
      socket.onerror = () => { socket?.close() }
      socket.onmessage = (message) => {
        try {
          const packet = JSON.parse(message.data)
          const data = packet.data
          switch (packet.event) {
            case 'status':
              applyStatusSnapshot(data)
              setConnected(true)
              break
            case 'awareness':
              setStatus(prev => (prev ? { ...prev, awareness: data } : prev))
              if (data && !data.preview_enabled) setLiveFrame(null)
              break
            case 'screen':
              if (data?.jpeg_base64) setLiveFrame(data as LiveScreenFrame)
              break
            case 'task_update':
              setCurrentTask(data)
              break
            case 'task_history_updated':
              if (data?.item) setTaskHistory(old => [data.item, ...old.filter(i => i.task_id !== data.item.task_id)].slice(0, 25))
              break
            case 'transcript':
              setTranscript(String(data.text || ''))
              setTranscriptFinal(Boolean(data.final))
              break
            case 'log':
              addLog(data)
              break
            case 'metric':
              setMetrics(old => [...old, data].slice(-100))
              break
            case 'action_pending':
              setPending(old => [data, ...old.filter(item => item.action_id !== data.action_id)])
              break
            case 'action_complete':
              setPending(old => old.filter(item => item.action_id !== data.action_id))
              break
            case 'action_rejected':
              setPending(old => old.filter(item => item.action_id !== data.action_id))
              addLog({ message: `Action rejected: ${data.reason}`, level: 'warning', at: Date.now() / 1000, component: 'execution' })
              break
          }
        } catch { /* ignore malformed websocket packets */ }
      }
    }

    loadStatus()
    loadMeta()
    connectSocket()
    const statusInterval = window.setInterval(loadStatus, 5000)
    return () => {
      disposed = true
      window.clearInterval(statusInterval)
      if (reconnectTimer != null) window.clearTimeout(reconnectTimer)
      socket?.close()
    }
  }, [addLog, applyStatusSnapshot, loadMeta, loadStatus])

  const requestJson = useCallback(async <T,>(path: string, body?: unknown, busyKey?: string): Promise<T | null> => {
    if (busyKey) setBusyAction(busyKey)
    try {
      const response = await fetch(`${API}${path}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: body !== undefined ? JSON.stringify(body) : undefined,
      })
      const payload = await response.json().catch(() => ({}))
      if (!response.ok) throw new Error(payload.detail || `Request failed (${response.status})`)
      await loadStatus()
      return payload as T
    } catch (error) {
      addLog({ message: error instanceof Error ? error.message : 'Request failed', level: 'error', at: Date.now() / 1000, component: 'orbit' })
      return null
    } finally {
      if (busyKey) setBusyAction(null)
    }
  }, [addLog, loadStatus])

  const handleSubmitCommand = useCallback(async (event?: FormEvent) => {
    if (event) event.preventDefault()
    const trimmed = commandText.trim()
    if (trimmed.length < 2) return
    const res = await requestJson<{ ok: boolean; task: TaskDoc }>('/api/tasks', { instruction: trimmed }, 'run-task')
    if (res?.task) {
      setCurrentTask(res.task)
      setCommandText('')
    }
  }, [commandText, requestJson])

  const handleCancelTask = useCallback(async () => {
    if (!currentTask) return
    await requestJson(`/api/tasks/${currentTask.task_id}/cancel`, {}, 'cancel-task')
  }, [currentTask, requestJson])

  const handleGrantMicPermission = useCallback(async (granted: boolean) => {
    await requestJson('/api/audio/permission', { granted }, 'mic-perm')
  }, [requestJson])

  const handleToggleMute = useCallback(async (muted: boolean) => {
    await requestJson('/api/audio/mute', { muted }, 'mic-mute')
  }, [requestJson])

  const handleToggleTts = useCallback(async () => {
    const next = !ttsEnabled
    setTtsEnabled(next)
    await requestJson('/api/audio/tts', { enabled: next })
  }, [requestJson, ttsEnabled])

  const handleSetObservation = useCallback(async (observation_enabled: boolean, preview_enabled: boolean) => {
    await requestJson('/api/perception/toggle', { observation_enabled, preview_enabled }, 'obs-toggle')
    if (!preview_enabled) setLiveFrame(null)
  }, [requestJson])

  const handleClearPreferences = useCallback(async () => {
    const res = await requestJson<{ ok: boolean; preferences: Preferences }>('/api/preferences/clear', {}, 'clear-prefs')
    if (res?.preferences) setPreferences(res.preferences)
  }, [requestJson])

  const handleRunPipelineBenchmark = useCallback(async () => {
    const res = await requestJson<PipelineBenchmarkReport>(
      '/api/benchmark/pipeline',
      { repeats: benchmarkRepeats, simulated_inference_ms: 120, use_real_capture: true },
      'bench-pipeline',
    )
    if (res) setPipelineBench(res)
  }, [benchmarkRepeats, requestJson])

  const handleRunBenchmark = useCallback(async () => {
    const res = await requestJson<BenchmarkReport>(
      '/api/benchmark/run',
      { instruction: benchmarkInstruction.trim() || 'Click the browser address bar.', repeats: benchmarkRepeats },
      'benchmark',
    )
    if (res) setBenchmarkReport(res)
  }, [benchmarkInstruction, benchmarkRepeats, requestJson])

  const handleExportBenchmark = useCallback((payload: unknown, filename: string) => {
    const blob = new Blob([JSON.stringify(payload, null, 2)], { type: 'application/json' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = filename
    a.click()
    URL.revokeObjectURL(url)
  }, [])

  const values = useMemo(() => {
    const latest = (name: string) => [...metrics].reverse().find(item => item.name === name)?.value
    const fmt = (v?: number | null) => (v == null ? '—' : Math.round(v).toString())
    return {
      first: fmt(status?.latency_stages?.first_model_token_ms?.last_ms ?? latest('time_to_first_action_ms')),
      voice: fmt(status?.latency_stages?.speech_transcription_ms?.last_ms ?? latest('speech_transcription_ms')),
      inference: fmt(status?.latency_stages?.command_completion_ms?.last_ms ?? latest('model_stream_duration_ms')),
      execution: fmt(status?.latency_stages?.execution_completion_ms?.last_ms ?? latest('execution_latency_ms')),
    }
  }, [metrics, status?.latency_stages])

  const safeAuto = status?.safe_auto_clicks ?? false
  const awareness = status?.awareness
  const counters = status?.counters
  const obsEnabled = awareness?.observation_enabled ?? true
  const previewEnabled = awareness?.preview_enabled ?? false
  const micPermGranted = awareness?.mic_permission_granted ?? false
  const micMuted = awareness?.mic_muted ?? false
  const micState = awareness?.mic_state ?? 'permission_needed'
  const activeNav = NAV_ITEMS.find(item => item.id === activeSection) ?? NAV_ITEMS[0]
  const taskRunning = currentTask?.status === 'planning' || currentTask?.status === 'running'
  const defaultMic = audioDevices.find(d => d.is_default) ?? audioDevices[0] ?? null

  const orbitState: OrbitVisualState = (() => {
    if (!connected) return 'disconnected'
    if (awareness?.interrupted || awareness?.agent_phase === 'interrupted') return 'interrupted'
    if (pending.length > 0 || awareness?.agent_phase === 'awaiting_approval') return 'awaiting_approval'
    const cState = awareness?.conversation_state
    if (cState === 'wake_detected' || cState === 'acknowledging' || cState === 'responding') {
      return cState
    }
    const phase = awareness?.agent_phase
    if (
      phase === 'thinking' || phase === 'understanding' || phase === 'processing'
      || phase === 'observing' || phase === 'planning' || phase === 'executing'
      || phase === 'verifying' || phase === 'success' || phase === 'error'
    ) {
      return phase
    }
    if (micState === 'transcribing') return 'understanding'
    if (awareness?.in_conversation_mode || (micState === 'listening' && !awareness?.wake_word_enabled)) return 'listening'
    if (awareness?.wake_word_enabled && micState === 'listening') return 'standby'
    if (status?.paused) return 'paused'
    return 'idle'
  })()

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <div className="brand-lockup">
          <div className="brand-mark"><Command size={19} /></div>
          <div><strong>ORBIT<span>·AI</span></strong><small>OPERATION THEATER</small></div>
        </div>
        <div className="sidebar-label" id="workspace-nav-label">WORKSPACE</div>
        <nav className="sidebar-nav" aria-labelledby="workspace-nav-label">
          {NAV_ITEMS.map(({ id, label, icon: Icon }) => {
            const isActive = activeSection === id
            return (
              <button
                key={id}
                type="button"
                className={`nav-item${isActive ? ' active' : ''}`}
                aria-current={isActive ? 'location' : undefined}
                aria-label={label}
                title={label}
                onClick={() => handleNavigate(id)}
              >
                <Icon size={17} aria-hidden="true" />
                <span>{label}</span>
                {isActive && <span className="nav-dot" aria-hidden="true" />}
              </button>
            )
          })}
        </nav>
      </aside>

      <main className="main-area">
        <header className="topbar">
          <div className="breadcrumb">ORBIT <span>/</span> <b>{activeNav.breadcrumb}</b></div>
          <div className="topbar-right">
            {connected && (micState === 'listening' || micState === 'transcribing' || micState === 'error') && (
              <span className={`mic-status-pill ${micState}`}>
                <Mic size={12} />
                {micState === 'listening' ? 'Listening' : micState === 'transcribing' ? 'Understanding…' : 'Mic error'}
              </span>
            )}
          </div>
        </header>

        <div className="page-content">
          {/* ── 1. Command Deck ──────────────────────────────────────────── */}
          <section id="command-deck" className={`orbit-minimal-deck nav-section${highlightedSection === 'command-deck' ? ' section-highlight blue' : ''}`} tabIndex={-1}>
            <OrbitCore state={orbitState} micLevel={awareness?.mic_level ?? 0} />

            {connected && !micPermGranted && (
              <div className="voice-consent-bar">
                <Mic size={15} />
                <span>Grant microphone access once to let ORBIT listen continuously and respond naturally.</span>
                <button type="button" className="primary-button" onClick={() => handleGrantMicPermission(true)}>
                  Allow microphone
                </button>
              </div>
            )}

            <div className="live-voice-readout" aria-live="polite">
              <p className={`live-transcript${transcriptFinal ? ' final' : ''}`}>
                {transcript ? `“${transcript}”` : micState === 'listening' ? 'Listening naturally…' : 'Speak naturally or type below and press Enter.'}
              </p>
              {currentTask && (
                <div className="understood-pill">
                  <span className={`task-status-pill ${currentTask.status}`}>{currentTask.status}</span>
                  <span className="understood-route">{currentTask.requires_llm ? 'AI Plan' : 'Local'}</span>
                  <b>{currentTask.summary || currentTask.goal}</b>
                  {taskRunning && (
                    <button type="button" className="mini-btn danger" onClick={handleCancelTask}>
                      <Square size={10} fill="currentColor" /> Cancel
                    </button>
                  )}
                </div>
              )}
            </div>

            <form className="minimal-command-form" onSubmit={handleSubmitCommand}>
              <input
                type="text"
                value={commandText}
                onChange={e => setCommandText(e.target.value)}
                placeholder="Type an instruction and press Enter…"
                aria-label="Natural language instruction"
                disabled={!connected}
              />
            </form>

            <div className="deck-controls-row">
              {connected && micPermGranted && (
                <button type="button" className="secondary-button" onClick={() => handleToggleMute(!micMuted)}>
                  {micMuted ? <MicOff size={14} /> : <Mic size={14} />}
                  {micMuted ? 'Unmute Mic' : 'Mute Mic'}
                </button>
              )}
              <button
                type="button"
                className="emergency-stop"
                title="Emergency stop — cancels active tasks and clears queue immediately"
                disabled={!connected}
                onClick={() => requestJson('/api/control/stop', {}, 'stop')}
              >
                <OctagonAlert size={14} /> Emergency Stop
              </button>
            </div>

            <div className="deck-awareness-line">
              <span>{obsEnabled ? <Eye size={12} /> : <EyeOff size={12} />} {obsEnabled ? `Observing ${awareness?.observed_fps ? `${awareness.observed_fps.toFixed(1)} fps` : ''}` : 'Observation stopped'}</span>
              <span>·</span>
              <span title={awareness?.active_app?.title || ''}>Active: {awareness?.active_app?.app_name || 'Detecting…'}</span>
              <span>·</span>
              <span>{counters?.actions_executed ?? 0} verified</span>
            </div>
          </section>

          {!connected && (
            <div className="notice error-notice" role="status" aria-live="polite">
              <AlertTriangle size={16} />
              <div style={{ flex: 1 }}>
                <b>{IS_HOSTED && !ENV_API ? 'Local Windows agent not detected.' : reconnectCount > 1 ? 'Reconnecting to ORBIT backend…' : 'Backend unavailable.'}</b>{' '}
                {IS_HOSTED && !ENV_API
                  ? <>This hosted UI connects to your local Windows ORBIT backend at <code>127.0.0.1:8765</code> (launch via <b>ORBIT.lnk</b>), or set <code>VITE_API_URL</code> on Vercel to your Render URL.</>
                  : <>Checking <code>{API}/health</code>{reconnectCount > 1 ? ` (attempt ${reconnectCount})` : ''}. Launch ORBIT via its Desktop shortcut if it stays offline.</>}
              </div>
              <button type="button" className="mini-toggle" onClick={loadStatus}>Retry now</button>
            </div>
          )}

          {/* Live desktop preview */}
          <div className="panel screen-preview-panel">
            <div className="panel-header">
              <div className="panel-title">
                <span className="panel-icon blue"><Eye size={16} /></span>
                <div>
                  <h2>Live desktop preview</h2>
                  <p>Real Windows desktop capture · streamed locally while preview is enabled</p>
                </div>
              </div>
              <div className="preview-controls">
                <button
                  type="button"
                  className={obsEnabled && previewEnabled ? 'secondary-button' : 'primary-button'}
                  disabled={!connected || busyAction === 'obs-toggle'}
                  onClick={() => handleSetObservation(true, true)}
                >
                  <Play size={13} /> {previewEnabled ? 'Preview Live' : 'Start Preview'}
                </button>
                <button
                  type="button"
                  className="secondary-button"
                  disabled={!connected || busyAction === 'obs-toggle' || !previewEnabled}
                  onClick={() => handleSetObservation(true, false)}
                >
                  <Pause size={13} /> Pause Preview
                </button>
                <button
                  type="button"
                  className="secondary-button"
                  disabled={!connected || busyAction === 'obs-toggle' || !obsEnabled}
                  onClick={() => handleSetObservation(false, false)}
                >
                  <Square size={12} /> Stop Observation
                </button>
              </div>
            </div>
            <div className="screen-preview-frame">
              <span className={`obs-badge${obsEnabled && previewEnabled ? ' live' : ''}`}>
                {obsEnabled && previewEnabled ? 'OBSERVING LIVE' : obsEnabled ? 'OBSERVATION ACTIVE (LOCAL)' : 'OBSERVATION STOPPED'}
              </span>
              {liveFrame && previewEnabled ? (
                <img
                  src={`data:image/jpeg;base64,${liveFrame.jpeg_base64}`}
                  alt={`Live desktop frame ${liveFrame.frame_id}`}
                />
              ) : (
                <div className="screen-preview-placeholder">
                  {obsEnabled ? <Eye size={22} /> : <EyeOff size={22} />}
                  <span>
                    {obsEnabled
                      ? 'Observation is running locally. Click Start Preview to stream the desktop here.'
                      : 'Desktop observation is stopped. Click Start Preview to resume capture.'}
                  </span>
                  <small>Frames stay in memory on this PC. Only relevant frames are sent to Gemini when a vision task requires it.</small>
                </div>
              )}
            </div>
            <div className="screen-preview-meta">
              <span>FRAME #{liveFrame?.frame_id ?? status?.frame_id ?? '—'}</span>
              <span>RES {liveFrame ? `${liveFrame.width}×${liveFrame.height}` : status?.screen_width ? `${status.screen_width}×${status.screen_height}` : '—'}</span>
              <span>APP {liveFrame?.app_name || awareness?.active_app?.app_name || '—'}</span>
              <span>CHANGE {(liveFrame?.change_score ?? awareness?.last_change_score ?? 0).toFixed(1)}</span>
              <span>CAP {awareness?.last_capture_ms ? `${Math.round(awareness.last_capture_ms)} ms` : '—'}</span>
              <span>FPS {awareness?.observed_fps ? awareness.observed_fps.toFixed(1) : '—'}</span>
              <span>AT {timeLabel(liveFrame?.captured_at ?? awareness?.last_observation_at)}</span>
            </div>
          </div>

          {currentTask && currentTask.steps.length > 0 && (
            <div className="panel task-panel">
              <div className="panel-header">
                <div className="panel-title">
                  <span className="panel-icon blue"><Layers size={16} /></span>
                  <div><h2>{currentTask.goal}</h2><p>{currentTask.summary}</p></div>
                </div>
                <span className={`task-status-pill ${currentTask.status}`}>{currentTask.status.toUpperCase()}</span>
              </div>
              <div className="steps-list">
                {currentTask.steps.map((step, idx) => (
                  <div className={`step-row ${step.status}`} key={`${step.id}-${idx}`}>
                    <span className="step-index">{step.status === 'completed' ? '✓' : step.status === 'failed' ? '!' : idx + 1}</span>
                    <div className="step-copy">
                      <div className="step-head">
                        <b>{step.title}</b>
                        <span className="tool-chip">{step.tool}</span>
                        <span className={riskBadgeClass(step.risk)}>{step.risk}</span>
                      </div>
                      {step.result && <p className="step-result">{step.result}</p>}
                      {step.error && <p className="step-error">{step.error}</p>}
                    </div>
                    <span className="step-state">{step.status}</span>
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* ── 2. Activity & History ────────────────────────────────────── */}
          <section id="activity-history" className={`secondary-grid nav-section${highlightedSection === 'activity-history' ? ' section-highlight amber' : ''}`} tabIndex={-1}>
            <div className="panel activity-panel">
              <div className="panel-header">
                <div className="panel-title">
                  <span className="panel-icon amber"><Activity size={16} /></span>
                  <div><h2>Agent activity</h2><p>Real-time routing, inference, and verified OS events</p></div>
                </div>
                <span className="muted-count">{logs.length} EVENTS</span>
              </div>
              <div className="activity-list">
                {logs.length === 0 ? (
                  <div className="empty-state"><Radio size={19} /><span>Events appear here in real time.</span></div>
                ) : (
                  logs.slice(0, 14).map((item, idx) => (
                    <div className="activity-row" key={`${item.at}-${idx}`}>
                      <span className={`activity-marker ${item.level}`}><span /></span>
                      <div className="activity-copy"><b>{item.message}</b><span>{item.component || 'system'}</span></div>
                      <time>{timeLabel(item.at)}</time>
                    </div>
                  ))
                )}
              </div>
            </div>

            <div className="panel approval-panel">
              <div className="panel-header">
                <div className="panel-title">
                  <span className="panel-icon green"><ShieldCheck size={16} /></span>
                  <div><h2>Action approvals</h2><p>Required for high-risk actions</p></div>
                </div>
                <span className="approval-count">{pending.length} PENDING</span>
              </div>
              <div className="approval-body">
                {pending.length === 0 ? (
                  <div className="empty-state approval-empty">
                    <CheckCircle2 size={20} />
                    <span>No actions waiting for approval.</span>
                    <small>Destructive, financial, and communication actions always require review.</small>
                  </div>
                ) : (
                  pending.map(item => (
                    <div className="pending-card" key={item.action_id}>
                      <div className="pending-top">
                        <span className="pending-type">{item.type.replace('_', ' ').toUpperCase()}</span>
                        <span className={riskBadgeClass(item.risk_level)}>{item.risk_level || 'medium'} risk</span>
                      </div>
                      <b>{item.target || item.reason || 'Requested desktop action'}</b>
                      <p className="pending-reason">{item.approval_reason || 'Review before execution.'}</p>
                      <div className="pending-actions">
                        <button type="button" className="approve-button" onClick={() => requestJson(`/api/actions/${item.action_id}/approve`)}><Check size={14} /> Approve</button>
                        <button type="button" className="reject-button" onClick={() => requestJson(`/api/actions/${item.action_id}/reject`)}><X size={14} /> Reject</button>
                      </div>
                    </div>
                  ))
                )}
              </div>
            </div>
          </section>

          <div className="panel history-panel">
            <div className="panel-header">
              <div className="panel-title">
                <span className="panel-icon violet"><History size={16} /></span>
                <div><h2>Task history</h2><p>Executed instructions and verification outcomes (no screenshots stored)</p></div>
              </div>
              <span className="muted-count">{taskHistory.length} TASKS</span>
            </div>
            <div className="history-list">
              {taskHistory.length === 0 ? (
                <div className="inline-empty">Executed instructions appear here automatically.</div>
              ) : (
                taskHistory.slice(0, 10).map(item => (
                  <div className="history-row" key={item.task_id}>
                    <span className={`task-status-pill ${item.status}`}>{item.status}</span>
                    <div className="history-copy">
                      <b>{item.instruction}</b>
                      <span>{item.steps_completed}/{item.steps_total} steps · {item.duration_ms ? `${Math.round(item.duration_ms)} ms` : '—'}{item.error ? ` · ${item.error}` : ''}</span>
                    </div>
                    <time>{timeLabel(item.finished_at || item.started_at)}</time>
                  </div>
                ))
              )}
            </div>
          </div>

          {/* ── 3. Voice & Privacy ───────────────────────────────────────── */}
          <section id="voice-privacy" className={`secondary-grid nav-section${highlightedSection === 'voice-privacy' ? ' section-highlight violet' : ''}`} tabIndex={-1}>
            <div className="panel">
              <div className="panel-header">
                <div className="panel-title">
                  <span className="panel-icon violet"><Mic size={16} /></span>
                  <div><h2>Voice controls</h2><p>Microphone permission, device detection, and local TTS</p></div>
                </div>
                <span className="recording-label">{micState.toUpperCase()}</span>
              </div>
              <div className="safety-content">
                <div className="safety-row">
                  <div><b>Microphone permission</b><span>Allows ORBIT to listen continuously while running.</span></div>
                  <button type="button" className={`toggle ${micPermGranted ? 'on' : ''}`} aria-label="Toggle microphone permission" onClick={() => handleGrantMicPermission(!micPermGranted)}><span /></button>
                </div>
                <div className="safety-row" style={{ marginTop: 14 }}>
                  <div><b>Privacy mute</b><span>Pauses audio capture without revoking permission.</span></div>
                  <button type="button" className={`toggle ${micMuted ? 'on' : ''}`} aria-label="Toggle microphone privacy mute" onClick={() => handleToggleMute(!micMuted)}><span /></button>
                </div>
                <div className="safety-row" style={{ marginTop: 14 }}>
                  <div><b>Spoken confirmations (local TTS)</b><span>Windows SpeechSynthesizer — zero cloud audio calls.</span></div>
                  <button type="button" className="secondary-button" onClick={handleToggleTts}>
                    {ttsEnabled ? <Volume2 size={14} /> : <VolumeX size={14} />}
                    {ttsEnabled ? 'Enabled' : 'Muted'}
                  </button>
                </div>
                <div className="wake-row" style={{ paddingLeft: 0, paddingRight: 0 }}>
                  <label className="wake-check">
                    <input
                      type="checkbox"
                      checked={awareness?.wake_word_enabled ?? false}
                      disabled={!connected}
                      onChange={e => requestJson('/api/audio/control', { wake_word_enabled: e.target.checked, wake_word_phrase: wakePhraseDraft })}
                    />
                    <span>Local wake-word (“{awareness?.wake_word_phrase || 'Hey ORBIT'}”)</span>
                  </label>
                  <input
                    type="text"
                    className="wake-input"
                    value={wakePhraseDraft}
                    onChange={e => setWakePhraseDraft(e.target.value)}
                    onBlur={() => requestJson('/api/audio/control', { wake_word_phrase: wakePhraseDraft })}
                    aria-label="Wake word phrase"
                  />
                </div>
                <div className="safety-row" style={{ marginTop: 10 }}>
                  <div><b>Acknowledgment phrase</b><span>Spoken instantly via local TTS when wake word triggers.</span></div>
                  <select
                    className="model-select"
                    value={awareness?.wake_ack_phrase || 'Hmm?'}
                    aria-label="Wake acknowledgment phrase"
                    disabled={!connected}
                    onChange={e => requestJson('/api/audio/settings', { wake_ack_phrase: e.target.value })}
                  >
                    <option value="Hmm?">Hmm?</option>
                    <option value="Yes?">Yes?</option>
                    <option value="I'm listening.">I&apos;m listening.</option>
                  </select>
                </div>
                <div className="safety-row" style={{ marginTop: 10 }}>
                  <div><b>Subtle interface chimes</b><span>Wake, completion, and error tones (optional).</span></div>
                  <button
                    type="button"
                    className={`toggle ${(awareness?.sound_effects_enabled ?? true) ? 'on' : ''}`}
                    aria-label="Toggle sound effects"
                    onClick={() => requestJson('/api/audio/settings', { sound_effects_enabled: !(awareness?.sound_effects_enabled ?? true) })}
                  ><span /></button>
                </div>
                {ttsVoices.length > 0 && (
                  <div className="safety-row" style={{ marginTop: 10 }}>
                    <div><b>Local TTS voice</b><span>Installed Windows speech voice.</span></div>
                    <select
                      className="model-select"
                      value={awareness?.tts_voice || ''}
                      aria-label="Select local TTS voice"
                      disabled={!connected}
                      onChange={e => requestJson('/api/audio/settings', { tts_voice: e.target.value })}
                    >
                      <option value="">Default system voice</option>
                      {ttsVoices.map(v => <option key={v} value={v}>{v}</option>)}
                    </select>
                  </div>
                )}
                <div className="mic-device-row">
                  <div>
                    <b>Detected microphone:</b> {defaultMic ? defaultMic.name : 'No input device detected'}
                    <br />
                    <span>
                      State: {(awareness?.conversation_state || micState).toUpperCase()}
                      {awareness?.in_conversation_mode ? ` · follow-up ${Math.ceil(awareness.follow_up_remaining_s || 0)}s` : ''}
                      {' · '}Local only (zero audio sent to Gemini)
                    </span>
                  </div>
                  <span>{audioDevices.length} input{audioDevices.length === 1 ? '' : 's'}</span>
                </div>
                <div className="intent-footer" style={{ padding: '10px 0 0' }}>
                  <div className="intent-symbol"><Bot size={17} /></div>
                  <div><b>Last understood instruction</b><span>{status?.intent || 'None yet.'}</span></div>
                </div>
              </div>
            </div>

            <div className="panel safety-panel">
              <div className="panel-header">
                <div className="panel-title">
                  <span className="panel-icon green"><ShieldCheck size={16} /></span>
                  <div><h2>Privacy &amp; execution safety</h2><p>Screen capture, auto-execution guardrails, and memory</p></div>
                </div>
              </div>
              <div className="safety-content">
                <div className="safety-row">
                  <div><b>Screen observation</b><span>Adaptive local capture ({counters?.duplicate_frames_skipped ?? 0} duplicates skipped).</span></div>
                  <button type="button" className={`toggle ${obsEnabled ? 'on' : ''}`} aria-label="Toggle screen observation" onClick={() => handleSetObservation(!obsEnabled, obsEnabled ? false : previewEnabled)}><span /></button>
                </div>
                <div className="safety-row" style={{ marginTop: 14 }}>
                  <div><b>Safe auto-execution (OFF by default)</b><span>Low-risk clicks/scrolls only. High-risk always requires review.</span></div>
                  <button type="button" className={`toggle ${safeAuto ? 'on' : ''}`} aria-label="Toggle safe auto execution" onClick={() => requestJson('/api/control/safe-auto', { enabled: !safeAuto })}><span /></button>
                </div>
                <div className="safety-row" style={{ marginTop: 14 }}>
                  <div><b>Backend Gemini credentials</b><span>Configured exclusively in backend environment variables.</span></div>
                  <span className="mini-badge">BACKEND ONLY</span>
                </div>
                <div className="inline-actions" style={{ marginTop: 16 }}>
                  <span className="muted-count">{preferences?.frequent_workflows?.length ?? 0} saved workflows · no screenshots saved</span>
                  <button type="button" className="mini-toggle" disabled={!connected} onClick={handleClearPreferences}>Clear memory</button>
                </div>
              </div>
            </div>
          </section>

          {/* ── 4. Performance & Benchmarks ──────────────────────────────── */}
          <section id="benchmarks" className={`section-block nav-section${highlightedSection === 'benchmarks' ? ' section-highlight blue' : ''}`} tabIndex={-1}>
            <div className="metrics-grid">
              <MetricCard label="FIRST TOKEN" value={values.first} unit="ms" icon={Activity} hint="Live model TTFT" />
              <MetricCard label="TRANSCRIPTION" value={values.voice} unit="ms" icon={AudioLines} hint="Local Faster-Whisper" />
              <MetricCard label="INFERENCE" value={values.inference} unit="ms" icon={Cpu} hint="Total model stream" />
              <MetricCard label="OS EXECUTION" value={values.execution} unit="ms" icon={MousePointer2} hint={`${counters?.stale_frames_rejected ?? 0} stale · ${counters?.cancelled_inferences ?? 0} cancelled`} />
            </div>

            <div className="bottom-grid">
              <div className="panel benchmark-panel">
                <div className="panel-header">
                  <div className="panel-title">
                    <span className="panel-icon blue"><Timer size={16} /></span>
                    <div><h2>Pipeline latency telemetry</h2><p>Monotonic high-resolution stage timings (perf_counter_ns)</p></div>
                  </div>
                </div>
                <div className="latency-list">
                  {[
                    ['Screen capture', 'screen_capture_ms'],
                    ['Image diff', 'change_detection_ms'],
                    ['Speech end', 'speech_end_detection_ms'],
                    ['Transcription', 'speech_transcription_ms'],
                    ['Intent routing', 'intent_classification_ms'],
                    ['First token', 'first_model_token_ms'],
                    ['Model total', 'command_completion_ms'],
                    ['OS execution', 'execution_completion_ms'],
                    ['Verification', 'final_verification_ms'],
                    ['Voice → Action', 'voice_to_action_ms'],
                    ['End-to-end', 'end_to_end_ms'],
                  ].map(([label, key]) => {
                    const st = status?.latency_stages?.[key]
                    const current = st?.last_ms ?? null
                    const p95 = st?.p95_ms ?? null
                    const denom = Math.max(1, p95 ?? current ?? 1)
                    return (
                      <div className="latency-row" key={key}>
                        <span>{label}</span>
                        <div className="latency-track"><div className="latency-fill" style={{ width: `${current == null ? 0 : Math.max(4, Math.min(100, (current / denom) * 100))}%` }} /></div>
                        <b title={p95 != null ? `p50: ${st?.median_ms}ms · p95: ${p95}ms · n=${st?.count}` : ''}>{current == null ? '—' : `${Math.round(current)} ms`}</b>
                      </div>
                    )
                  })}
                </div>
              </div>

              <div className="panel">
                <div className="panel-header">
                  <div className="panel-title">
                    <span className="panel-icon blue"><Gauge size={16} /></span>
                    <div><h2>Sequential vs concurrent benchmark</h2><p>Clearly separated simulated-inference vs live-model modes</p></div>
                  </div>
                </div>
                <div className="bench-body">
                  <div className="bench-controls">
                    <select value={benchmarkRepeats} onChange={e => setBenchmarkRepeats(Number(e.target.value))} aria-label="Benchmark repeats">
                      <option value={1}>1× (8 tasks)</option>
                      <option value={2}>2× (16 tasks)</option>
                      <option value={3}>3× (24 tasks)</option>
                    </select>
                    <button type="button" className="primary-button" disabled={!connected || busyAction === 'bench-pipeline'} onClick={handleRunPipelineBenchmark}>
                      {busyAction === 'bench-pipeline' ? 'Running…' : 'Run Simulated Wait'}
                    </button>
                    {pipelineBench && (
                      <button type="button" className="secondary-button" onClick={() => handleExportBenchmark(pipelineBench, 'orbit-architecture-benchmark.json')}>
                        Export JSON
                      </button>
                    )}
                  </div>
                  {pipelineBench ? (
                    <>
                      <div className="bench-results">
                        <div className="bench-card">
                          <small>SEQUENTIAL</small>
                          <b>{pipelineBench.sequential.median_ms ?? '—'} ms</b>
                          <span>p95 {pipelineBench.sequential.p95_ms ?? '—'} · p99 {pipelineBench.sequential.p99_ms ?? '—'} · {pipelineBench.sequential.throughput_ops_s}/s</span>
                        </div>
                        <div className="bench-card">
                          <small>CONCURRENT</small>
                          <b>{pipelineBench.concurrent.median_ms ?? '—'} ms</b>
                          <span>p95 {pipelineBench.concurrent.p95_ms ?? '—'} · p99 {pipelineBench.concurrent.p99_ms ?? '—'} · {pipelineBench.concurrent.throughput_ops_s}/s</span>
                        </div>
                        <div className="bench-card">
                          <small>STALE / CANCEL</small>
                          <b>{pipelineBench.median_time_reduction_percent != null ? `${pipelineBench.median_time_reduction_percent}%` : '—'}</b>
                          <span>{pipelineBench.concurrent.stale_frames_rejected} stale · {pipelineBench.concurrent.cancelled_inferences} cancelled</span>
                        </div>
                      </div>
                      <div className="bench-compare-bars">
                        <div className="bench-bar-row">
                          <span>Seq p50</span>
                          <div className="latency-track"><div className="latency-fill amber" style={{ width: '100%' }} /></div>
                          <b>{pipelineBench.sequential.median_ms} ms</b>
                        </div>
                        <div className="bench-bar-row">
                          <span>Con p50</span>
                          <div className="latency-track">
                            <div
                              className="latency-fill"
                              style={{
                                width: `${pipelineBench.sequential.median_ms ? Math.max(4, Math.min(100, ((pipelineBench.concurrent.median_ms ?? 0) / pipelineBench.sequential.median_ms) * 100)) : 50}%`,
                              }}
                            />
                          </div>
                          <b>{pipelineBench.concurrent.median_ms} ms</b>
                        </div>
                      </div>
                      <p className="policy-note">{pipelineBench.disclosure}</p>
                    </>
                  ) : (
                    <div className="inline-empty">Runs real MSS capture, diffing, and deterministic routing with a fixed 120 ms simulated model wait.</div>
                  )}

                  <div className="bench-divider" />
                  <div className="bench-controls">
                    <input type="text" value={benchmarkInstruction} onChange={e => setBenchmarkInstruction(e.target.value)} aria-label="Live model benchmark instruction" />
                    <button type="button" className="secondary-button" disabled={!connected || busyAction === 'benchmark'} onClick={handleRunBenchmark}>
                      {busyAction === 'benchmark' ? 'Running…' : 'Run Live Gemini'}
                    </button>
                  </div>
                  {benchmarkReport && (
                    <div className="bench-results">
                      <div className="bench-card"><small>LIVE FULL</small><b>{benchmarkReport.sequential.median_ms ?? '—'} ms</b><span>{benchmarkReport.sequential.success_rate}% valid</span></div>
                      <div className="bench-card"><small>LIVE STREAM TTFA</small><b>{benchmarkReport.streaming.median_ms ?? '—'} ms</b><span>{benchmarkReport.streaming.success_rate}% valid</span></div>
                      <div className="bench-card"><small>TOKENS / STALE</small><b>{benchmarkReport.tokens.total_tokens}</b><span>{benchmarkReport.stale_actions_rejected} stale blocked</span></div>
                    </div>
                  )}
                </div>
              </div>
            </div>
          </section>
        </div>
      </main>
    </div>
  )
}

export default App
