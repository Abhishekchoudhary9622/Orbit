import { Component, type ReactNode, Suspense, lazy, useEffect, useState } from 'react'
import type { OrbitVisualState } from './OrbitCore'

const LazyOrbitCanvas = lazy(() => import('./OrbitCore'))

function hasWebGL(): boolean {
  try {
    const canvas = document.createElement('canvas')
    return Boolean(window.WebGLRenderingContext && (canvas.getContext('webgl2') || canvas.getContext('webgl')))
  } catch {
    return false
  }
}

function OrbitFallback({ state }: { state: OrbitVisualState }) {
  return (
    <div className={`orbit-fallback state-${state}`} aria-hidden="true">
      <div className="orbit-fb-ring r1" />
      <div className="orbit-fb-ring r2" />
      <div className="orbit-fb-ring r3" />
      <div className="orbit-fb-core" />
    </div>
  )
}

class WebGLErrorBoundary extends Component<{ fallback: ReactNode; children: ReactNode }, { hasError: boolean }> {
  state = { hasError: false }
  static getDerivedStateFromError() { return { hasError: true } }
  render() { return this.state.hasError ? this.props.fallback : this.props.children }
}

const STATE_LABELS: Record<OrbitVisualState, string> = {
  idle: 'IDLE · Standing by',
  standby: 'STANDBY · Waiting for “Hey ORBIT”',
  wake_detected: 'WAKE DETECTED · Activated',
  acknowledging: 'ACKNOWLEDGING · Responding',
  paused: 'PAUSED · Safe standby',
  disconnected: 'DISCONNECTED · Reconnecting',
  listening: 'LISTENING · Capturing voice',
  understanding: 'UNDERSTANDING · Interpreting speech',
  thinking: 'THINKING · Reasoning',
  processing: 'PROCESSING · Running inference',
  observing: 'OBSERVING · Reading screen',
  planning: 'PLANNING · Structuring steps',
  executing: 'EXECUTING · Running action',
  verifying: 'VERIFYING · Confirming outcome',
  responding: 'RESPONDING · Speaking reply',
  interrupted: 'INTERRUPTED · Cancelled stale work',
  awaiting_approval: 'APPROVAL · Review required',
  success: 'SUCCESS · Task complete',
  error: 'ERROR · Action needed',
}

export function OrbitCore({ state, micLevel }: { state: OrbitVisualState; micLevel: number }) {
  const [webglReady, setWebglReady] = useState<boolean>(true)
  const [reducedMotion, setReducedMotion] = useState<boolean>(false)

  useEffect(() => {
    setWebglReady(hasWebGL())
    const mq = window.matchMedia?.('(prefers-reduced-motion: reduce)')
    if (mq) {
      setReducedMotion(mq.matches)
      const listener = (e: MediaQueryListEvent) => setReducedMotion(e.matches)
      mq.addEventListener?.('change', listener)
      return () => mq.removeEventListener?.('change', listener)
    }
  }, [])

  const fallback = <OrbitFallback state={state} />

  return (
    <div className={`orbit-stage state-${state}`} role="img" aria-label={`ORBIT AI Core status: ${STATE_LABELS[state]}`}>
      <div className="orbit-canvas-wrap">
        {webglReady ? (
          <WebGLErrorBoundary fallback={fallback}>
            <Suspense fallback={fallback}>
              <LazyOrbitCanvas state={state} micLevel={micLevel} reducedMotion={reducedMotion} />
            </Suspense>
          </WebGLErrorBoundary>
        ) : (
          fallback
        )}
      </div>
      <div className="orbit-caption">
        <span className="orbit-state-dot" />
        <b>ORBIT</b>
        <span>{STATE_LABELS[state]}</span>
      </div>
    </div>
  )
}
