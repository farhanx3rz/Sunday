export type Mode = 'local' | 'online' | 'auto'
export type AutonomyMode = 'restricted' | 'full_autonomy'
export type OfflineLock = 'unlocked' | 'locked'
export type VisualizerState =
  | 'IDLE'
  | 'ACTIVATING'
  | 'LISTENING'
  | 'THINKING'
  | 'RETRIEVING'
  | 'RESPONDING'
  | 'SPEAKING'
  | 'EXECUTING'
  | 'COMPLETED'
  | 'ERROR'
export type TaskType = 'query' | 'research' | 'automation' | 'document' | 'system' | 'unknown'
export type NavSection = 'dashboard' | 'tasks' | 'live' | 'memory' | 'models' | 'orb' | 'security'

export interface MemoryTriple {
  subject: string
  predicate: string
  object: string
  category?: string
  confidence?: number
  memory_id?: string
}

export interface MemoryGraphNode {
  id: string
  memory_id?: string
  label: string
  kind: 'root' | 'hub' | 'memory' | 'profile'
  hub_key: string
  sub_cluster?: string
  category: string
  theme: 'orange' | 'cyan' | string
  icon?: string
  content: string
  memory_type: string
  project_tag?: string | null
  confidence: number
  importance: number
  version?: number
  created_at?: string | null
  updated_at?: string | null
  entities?: string[]
  triples?: MemoryTriple[]
}

export interface MemoryGraphEdge {
  id: string
  source: string
  target: string
  relation_type: string
  confidence: number
  kind: 'hub_spoke' | 'branch' | 'relation' | 'cobweb'
}

export interface MemoryGraphHub {
  id: string
  key: string
  category: string
  theme: 'orange' | 'cyan' | string
  icon: string
  child_count: number
}

export interface MemoryGraphResponse {
  available?: boolean
  user_name: string
  nodes: MemoryGraphNode[]
  edges: MemoryGraphEdge[]
  hubs: MemoryGraphHub[]
  core_memory_blocks: Record<string, string>
  triples: MemoryTriple[]
  stats: {
    total_memories: number
    total_connections: number
    sql_memories?: number
    sql_relations?: number
    last_sync?: string
  }
}

export interface Task {
  id: string
  user_request: string
  task_type: string
  status: string
  parent_task_id: string | null
  created_at: string
  updated_at: string
  result: string | null
  error: string | null
  cancelled: boolean
  metadata: Record<string, unknown>
  is_past_session?: boolean
}

const PAST_LOG_TERMINAL_STATUSES = new Set(['completed', 'failed', 'cancelled', 'interrupted', 'created'])

export function isPriorSessionTask(task: Task): boolean {
  return Boolean(task.is_past_session || task.metadata?.prior_session === true)
}

export function isPastLogTask(task: Task): boolean {
  return isPriorSessionTask(task) || PAST_LOG_TERMINAL_STATUSES.has(task.status.toLowerCase())
}

const NAIVE_ISO_RE = /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?$/

/** Parse backend ISO timestamps, treating timezone-naive strings as UTC so local time renders accurately. */
export function parseUtcDate(iso: string | null | undefined): Date {
  if (!iso) return new Date(NaN)
  const trimmed = iso.trim()
  if (NAIVE_ISO_RE.test(trimmed)) {
    return new Date(`${trimmed.replace(' ', 'T')}Z`)
  }
  return new Date(trimmed)
}

export interface ModeRoutingTarget {
  provider: string | null
  model: string | null
}

export interface AutoModeRoutingTarget extends ModeRoutingTarget {
  prefer_local?: boolean
  allow_cloud_fallback?: boolean
  enable_collaborative_stacking?: boolean
}

export interface ModeRoutingMap {
  local: ModeRoutingTarget
  online: ModeRoutingTarget
  auto: AutoModeRoutingTarget
}

export interface SystemStatus {
  mode: Mode
  autonomy_mode?: AutonomyMode
  offline_lock: OfflineLock
  online_ready?: boolean
  active_provider?: string | null
  active_model?: string | null
  mode_routing?: ModeRoutingMap
  tasks: {
    total: number
    running: number
    by_status: Record<string, number>
  }
}

export interface StackedProviderKey {
  id: string
  masked_key: string
  is_primary: boolean
  index: number
}

export interface OnlineProviderInfo {
  id: string
  name: string
  label?: string
  description: string
  implemented: boolean
  requires_base_url?: boolean
  base_url?: string | null
  configured: boolean
  masked_key: string | null
  stacked_keys?: StackedProviderKey[]
  key_count?: number
  healthy: boolean
  health_status: string
  status_detail: string
  models: string[]
  active_model: string | null
}

export interface ProviderConfigStatus {
  online_ready: boolean
  active_provider: string | null
  active_model: string | null
  active_providers?: string[]
  provider_priority?: string[]
  providers: OnlineProviderInfo[]
}

export interface AuthStatus {
  hasToken: boolean
  tokenName?: string
  backendUrl: string
}

export interface ModelRoutingInfo {
  eligible: boolean
  provider: string
  selected_provider?: string
  model: string
  is_local: boolean
  reason: string
  error?: string
}

export interface RoutingPreferences {
  prefer_local: boolean
  prefer_fast?: boolean
  prefer_cost?: boolean
  allow_cloud_fallback: boolean
  allow_cloud_for_sensitive?: boolean
  preferred_provider?: string | null
  preferred_model?: string | null
  provider_priority?: string[]
  enable_collaborative_stacking?: boolean
  adaptive_complexity_routing?: boolean
  max_cost_per_request?: number | null
}

export interface ProviderDetail {
  name: string
  display_name: string
  is_local: boolean
  capabilities: string[]
  base_url: string | null
}

export interface CatalogModel {
  id: string
  provider: string
  name: string
  display_name?: string
  is_local?: boolean
  enabled?: boolean
  capabilities?: string[]
  context_length?: number
  estimated_vram_mb?: number
  health?: string
  health_status?: string
}

export interface ProviderHealthEntry {
  healthy: boolean
  status: string
  message: string | null
  latency_ms: number | null
  checked_at: string | null
}

export interface ModelHealthResponse {
  provider: string
  base_url: string | null
  healthy: boolean
  status: string
  message: string | null
  latency_ms: number | null
  checked_at: string | null
  providers: Record<string, ProviderHealthEntry>
}

export interface RoutingHistoryEntry {
  timestamp?: string
  prompt?: string
  selected_provider?: string
  selected_model?: string
  is_local?: boolean
  reason?: string
  eligible?: boolean
  operating_mode?: string
}

export interface OfflineLockSecurityStatus {
  offline_lock: OfflineLock
  locked_at: string | null
  reason: string | null
  enforcement_state: string
  enforcement_level: string
  firewall?: {
    rule_active?: boolean
    is_elevated?: boolean
    enforcement_state?: string
    enforcement_level?: string
  }
  blocked_attempts: Array<{
    timestamp?: string
    host?: string
    destination?: string
    reason?: string
    source?: string
  }>
}

export interface WsEventEntry {
  id: string
  type: string
  task_id: string | null
  payload: Record<string, unknown>
  timestamp: string
}

export interface DeviceCapabilityStatus {
  capability_id: string
  healthy: boolean
  name?: string
  execution_location?: string
  available?: boolean
  policy_decision?: 'allow' | 'require_approval' | 'deny'
  requires_approval?: boolean
  blocked_reason?: string | null
}

export interface CapabilitySummary {
  total: number
  available: number
  allowed: number
  requires_approval: number
  blocked: number
  autonomy_mode: AutonomyMode | string
  operating_mode: Mode | string
  offline_lock: OfflineLock | string
}

export interface DeviceEnvironment {
  os_name?: string
  user_home?: string
  desktop?: string | null
  downloads?: string | null
  documents?: string | null
  cwd?: string | null
  drives?: string[]
}

export interface PairedDevice {
  id: string
  name: string
  revoked: boolean
  revoked_at?: string | null
  last_seen_at?: string | null
  worker_version?: string | null
  os_version?: string | null
  session_id?: number | null
  interactive_session?: boolean
  credential_epoch?: number
  credential_expires_at?: string | null
  online?: boolean
  environment?: DeviceEnvironment | null
  capabilities: DeviceCapabilityStatus[]
}

export interface ProposalApproval {
  approval_id: string
  task_id: string
  step_id: string
  account_id: string
  owner_id: string
  tool_id: string
  tool_version: string
  arguments: Record<string, unknown>
  target_binding?: string | null
  execution_location?: string
  proposal_hash: string
  bound_hash: string
  status: 'pending' | 'approved' | 'rejected' | 'revoked' | 'expired' | 'consumed' | 'invalidated'
  reason?: string
  human_summary?: string
  reversible?: boolean
  overwrite?: boolean
  impact_preview?: string
  approved_by?: string | null
  approved_from_client?: string | null
  decided_at?: string | null
  expires_at: string
  one_time_use?: boolean
  consumed_at?: string | null
  approval_receipt?: string | null
  simulated_evidence?: SimulatedEvidence
}

export interface SimulatedEvidence {
  sandbox_isolated?: boolean
  predicted_verification_passed?: boolean
  approval_summary?: string
  files_created?: string[]
  files_modified?: string[]
  files_deleted?: string[]
  diff_previews?: Record<string, string>
}

export interface AutonomyDemotionNotice {
  reason?: string
  from_level?: number
  to_level?: number
  evidence_hash?: string
  timestamp?: string
}

export interface AutonomyCategoryCard {
  category: string
  level: number
  level_label: string
  score: number
  sample_size: number
  clean_streak: number
  last_n: number[]
  trend: 'improving' | 'stable' | 'declining' | string
  recommendation: string
  demotion_notice: AutonomyDemotionNotice | null
  post_graduation_total: number
  post_graduation_failure_rate: number
  updated_at: string
}

export interface AutonomyDashboardResponse {
  cards: AutonomyCategoryCard[]
  chain?: {
    valid: boolean
    entries: number
    head_hash?: string
  }
  verification?: {
    valid: boolean
    entries: number
    head_hash?: string
  }
  calibration_check?: {
    post_graduation_outcomes: number
    post_graduation_failures: number
    post_graduation_failure_rate: number
  }
}

export interface CalibrationReport {
  sample_size: number
  brier_score: number
  naive_baseline_brier: number
  beats_baseline: boolean
  ece: number
  per_class: Record<
    string,
    {
      count: number
      empirical_success_rate: number
      avg_predicted: number
      brier_score: number
      current_prediction: number
    }
  >
}

export interface PairingChallengeResponse {
  challenge_id: string
  challenge: string
  expires_at: string
}

export interface RotatedDeviceCredential {
  device_id: string
  credential: string
  credential_epoch: number
}
