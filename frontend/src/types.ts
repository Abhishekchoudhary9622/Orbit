export type Metric = {
  name: string
  value: number
  at: number
  [key: string]: unknown
}

export type LogItem = {
  message: string
  level: string
  at: number
  component?: string
}

export type ActionItem = {
  action_id: string
  type: string
  confidence: number
  target?: string
  reason?: string
  text?: string
  key?: string
  keys?: string[]
  amount?: number
  x?: number
  y?: number
  risk_level?: 'low' | 'medium' | 'high'
  created_at?: number
  approval_reason?: string
}

export type ActiveApp = {
  hwnd?: number
  pid?: number
  title: string
  app_id: string
  app_name: string
  updated_at?: number
}

export type Awareness = {
  observation_enabled: boolean
  preview_enabled: boolean
  mic_enabled: boolean
  mic_permission_granted?: boolean
  mic_muted?: boolean
  offline_mode?: boolean
  push_to_talk_active: boolean
  wake_word_enabled: boolean
  wake_word_phrase: string
  wake_ack_phrase?: string
  sound_effects_enabled?: boolean
  tts_voice?: string
  conversation_state?: string
  in_conversation_mode?: boolean
  follow_up_remaining_s?: number
  follow_up_window_seconds?: number
  wake_activations?: number
  false_wake_rejections?: number
  followup_commands?: number
  last_wake_ms?: number | null
  last_ack_ms?: number | null
  mic_state: 'off' | 'standby' | 'starting' | 'listening' | 'transcribing' | 'muted' | 'permission_needed' | 'error'
  mic_level: number
  active_app: ActiveApp | null
  last_observation_at: number | null
  last_change_score: number
  duplicate_frames_skipped: number
  last_capture_ms?: number
  last_change_detect_ms?: number
  observed_fps?: number
  cancelled_inferences?: number
  barge_ins_detected?: number
  interrupted?: boolean
  agent_phase: string
}

export type ScreenTestResult = {
  ok: boolean
  provider: string
  model: string
  frame_id?: number
  screen?: { width: number; height: number }
  latency_ms: number | null
  description: string
  usage?: { prompt_tokens: number; completion_tokens: number; total_tokens: number }
  error: string | null
  status_code?: number | null
  checked_at?: number
}

export type LiveScreenFrame = {
  frame_id: number
  captured_at: number
  width: number
  height: number
  jpeg_base64: string
  change_score: number
  window_title?: string
  app_name?: string
}

export type AudioDevice = {
  index: number
  name: string
  channels: number
  default_samplerate: number
  is_default: boolean
}

export type ModelStatus = {
  provider_status?: 'Connected' | 'Rate Limited' | 'Temporarily Unavailable' | 'Not Configured'
  connected: boolean
  provider: string
  model: string
  configured_model?: string
  latency_ms: number | null
  last_error: string | null
  error_category?: string | null
  status_code?: number | null
  checked_at: number | null
  last_response?: string | null
  last_screen_test?: ScreenTestResult | null
  compatibility_notes?: string[]
  api_key_configured?: boolean
  api_key_valid?: boolean
  model_listed?: boolean | null
}

export type TaskStep = {
  id: string
  title: string
  tool: string
  params?: Record<string, unknown>
  risk: 'low' | 'medium' | 'high'
  verify_hint?: string
  status: 'pending' | 'running' | 'completed' | 'failed' | 'skipped' | 'cancelled'
  retries?: number
  result?: string | null
  error?: string | null
}

export type TaskDoc = {
  task_id: string
  instruction: string
  intent?: string
  route_category?: string
  requires_llm?: boolean
  goal: string
  summary: string
  status: 'planning' | 'running' | 'completed' | 'failed' | 'cancelled'
  steps: TaskStep[]
  started_at: number
  finished_at?: number | null
  duration_ms?: number | null
  error?: string | null
  verification?: { completed?: boolean; confidence?: number; summary?: string } | null
}

export type TinyFishStatus = {
  configured: boolean
  connected: boolean
  provider: string
  mode: string
  endpoint: string
  latency_ms: number | null
  last_error: string | null
  error_category?: string | null
  checked_at: number | null
  runs_completed: number
  runs_failed: number
}

export type StreamingTestResult = {
  ok: boolean
  model: string
  first_action_ms?: number | null
  total_ms?: number
  action_received?: boolean
  done?: boolean
  say?: string
  usage?: { prompt_tokens: number; completion_tokens: number; total_tokens: number }
  error?: string | null
}

export type PlanningTestResult = {
  ok: boolean
  model: string
  latency_ms?: number
  steps_count?: number
  goal?: string
  error?: string | null
}

export type TaskHistoryItem = {
  task_id: string
  instruction: string
  goal: string
  status: string
  steps_total: number
  steps_completed: number
  summary: string
  error?: string | null
  started_at: number
  finished_at?: number | null
  duration_ms?: number | null
}

export type LatencyStageSummary = {
  stage: string
  count: number
  last_ms: number | null
  median_ms: number | null
  mean_ms: number | null
  p95_ms: number | null
  p99_ms: number | null
  updated_at: number | null
}

export type StatusCounters = {
  actions_executed: number
  stale_actions_rejected: number
  stale_frames_rejected?: number
  cancelled_inferences?: number
  barge_ins_detected?: number
  duplicate_frames_skipped: number
  prompt_tokens: number
  completion_tokens: number
  total_tokens: number
}

export type Status = {
  running: boolean
  paused: boolean
  safe_auto_clicks: boolean
  frame_id: number | null
  screen_width: number | null
  screen_height: number | null
  intent: string
  intent_version: number
  last_action?: Record<string, unknown> | null
  last_error?: string | null
  metrics?: Metric[]
  awareness?: Awareness
  model_status?: ModelStatus
  current_task?: TaskDoc | null
  task_history?: TaskHistoryItem[]
  counters?: StatusCounters
  latency_stages?: Record<string, LatencyStageSummary>
}

export type AppPermission = {
  app_id: string
  display_name: string
  allowed: boolean
  risk_tier: 'low' | 'medium' | 'high'
  supports_uia: boolean
}

export type OpenWindow = {
  hwnd: number
  pid: number
  title: string
  app_id: string
  app_name: string
  is_active: boolean
}

export type AutomationCapabilities = {
  windows_uia: boolean
  windows_uia_backend: string | null
  win32_window_api: boolean
  pywinauto_installed: boolean
  playwright_installed: boolean
  pyautogui_fallback: boolean
  browser_automation_status: string
}

export type AppsResponse = {
  active_app: ActiveApp | null
  open_windows: OpenWindow[]
  permissions: AppPermission[]
  capabilities: AutomationCapabilities
}

export type UIElement = {
  name: string
  control_type: string
  automation_id?: string
  x: number
  y: number
  width: number
  height: number
  window_title?: string
}

export type BenchmarkSummary = {
  samples: number
  median_ms: number | null
  mean_ms: number | null
  p95_ms: number | null
  p99_ms?: number | null
  success_rate: number
}

export type PipelineBenchmarkSummary = {
  samples: number
  median_ms: number | null
  mean_ms: number | null
  p95_ms: number | null
  p99_ms: number | null
  first_action_median_ms: number | null
  total_wall_ms: number
  throughput_ops_s: number
  successful_executions: number
  failed_executions: number
  stale_frames_rejected: number
  cancelled_inferences: number
  peak_memory_kb: number
}

export type PipelineBenchmarkReport = {
  kind: string
  real_desktop_capture: boolean
  simulated_inference_ms: number
  repeats: number
  total_scenarios: number
  disclosure: string
  sequential: PipelineBenchmarkSummary
  concurrent: PipelineBenchmarkSummary
  median_time_reduction_percent: number | null
  ran_at: number
}

export type BenchmarkReport = {
  model: string
  provider: string
  instruction: string
  repeats: number
  screen: { width: number; height: number }
  sequential: BenchmarkSummary
  streaming: BenchmarkSummary
  median_time_reduction_percent: number | null
  tokens: { prompt_tokens: number; completion_tokens: number; total_tokens: number }
  stale_actions_rejected: number
  errors: string[]
  ran_at: number
}

export type DiscoveredWindow = {
  hwnd: number
  pid: number
  title: string
  is_active: boolean
}

export type DiscoveredApp = {
  id: string
  name: string
  app_id: string | null
  exe_path: string | null
  install_location: string | null
  version: string | null
  publisher: string | null
  launch_kind: 'exe' | 'aumid' | 'uri' | 'path' | 'none'
  installed: boolean
  launchable: boolean
  accessible: boolean
  running: boolean
  has_window: boolean
  pids: number[]
  windows: DiscoveredWindow[]
  sources: string[]
  risk_tier: 'low' | 'medium' | 'high'
}

export type DiscoverySummary = {
  total_discovered: number
  installed_count: number
  running_count: number
  windowed_count: number
  launchable_count: number
  last_full_scan_at: number | null
  last_process_scan_at: number | null
  scan_duration_ms: number | null
}

export type Preferences = {
  voice_mode: string
  tts_enabled: boolean
  wake_word_phrase: string
  preferred_model: string
  auto_start_on_login: boolean
  app_aliases: Record<string, string>
  frequent_workflows: { instruction: string; count: number; last_used: number }[]
  updated_at: number | null
}

export type AuditItem = {
  at: number
  event: string
  summary: string
  risk: string
  outcome: string
}

export type SecretStatus = {
  name: string
  configured: boolean
  storage: 'windows_credential_manager' | 'backend_env' | 'none'
}

export type ProviderCircuitBreaker = {
  state: 'open' | 'closed'
  consecutive_failures: number
  cooldown_remaining_s: number
  last_status_code: number | null
  last_error: string | null
}

export type OllamaInfo = {
  installed: boolean
  running: boolean
  connected: boolean
  models: string[]
  selected_model: string
  latency_ms: number | null
  last_error: string | null
}

export type ManagedProvider = {
  provider_id: 'gemini' | 'openai' | 'ollama' | 'custom'
  name: string
  kind: string
  paid: boolean
  configured: boolean
  model: string
  active: boolean
  circuit_breaker: ProviderCircuitBreaker
  ollama: OllamaInfo | null
}

export type GeminiKeyItem = {
  key_id: string
  label: string
  masked: string
  source: 'dpapi' | 'backend_env' | 'windows_credential_manager' | string
  removable: boolean
  enabled: boolean
  eligible: boolean
  active: boolean
  validated: boolean | null
  last_validated_at: number | null
  last_used_at: number | null
  last_latency_ms: number | null
  requests_ok: number
  requests_failed: number
  rate_limit_hits: number
  quota_hint: string | null
  created_at: number
  circuit_breaker: ProviderCircuitBreaker
}

export type GeminiKeysPool = {
  active_key_id: string | null
  total_keys: number
  eligible_keys: number
  storage: string
  strategy: string
  policy_note: string
  keys: GeminiKeyItem[]
}

export type ProvidersStatusResponse = {
  active_provider: string
  allow_paid_failover: boolean
  gemini_keys?: GeminiKeysPool | null
  providers: ManagedProvider[]
}
