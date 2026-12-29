/**
 * Shared TypeScript contracts for Sunday Mobile.
 *
 * Ported from apps/desktop/src/types.ts so mobile and desktop stay
 * contract-aligned with the authoritative Cloud Sunday Core API.
 */

export type Mode = 'local' | 'online' | 'auto'
export type AutonomyMode = 'restricted' | 'full_autonomy'
export type OfflineLock = 'unlocked' | 'locked'
export type TaskType = 'query' | 'research' | 'automation' | 'document' | 'system' | 'unknown'

export type MobileTab = 'home' | 'tasks' | 'sunday' | 'devices' | 'settings'
export type MobileSubView = 'approvals' | 'memory' | null

export type ConnectionState =
  | 'disconnected'
  | 'connecting'
  | 'connected'
  | 'reconnecting'
  | 'unauthorized'
  | 'offline'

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

export interface SystemModesResponse {
  mode: Mode
  autonomy_mode: AutonomyMode
  offline_lock: OfflineLock
  available_modes?: Mode[]
  available_autonomy_modes?: AutonomyMode[]
  available_locks?: OfflineLock[]
  online_ready?: boolean
  active_provider?: string | null
  active_model?: string | null
  mode_routing?: ModeRoutingMap
  allow_local_browser_egress?: boolean
}

export interface TokenValidationResponse {
  valid: boolean
  name: string
  scope: string
  created_at?: string | null
  expires_at?: string | null
  last_used_at?: string | null
}

export interface TokenRotateResponse {
  token: string
  name: string
  message: string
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
  approved_by?: string | null
  approved_from_client?: string | null
  decided_at?: string | null
  expires_at: string
  one_time_use?: boolean
  consumed_at?: string | null
  approval_receipt?: string | null
}

export interface WsEventEntry {
  id: string
  type: string
  task_id: string | null
  payload: Record<string, unknown>
  timestamp: string
}

export interface MemoryItem {
  id: string
  content: string
  memory_type: string
  project_tag?: string | null
  confidence?: number
  importance?: number
  version?: number
  created_at?: string | null
  updated_at?: string | null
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

export interface PairingChallengeResponse {
  challenge_id: string
  challenge: string
  expires_at: string
}

export interface PasswordStatusResponse {
  password_configured: boolean
  quick_pin_active: boolean
  lan_urls: string[]
}

export interface PasswordLoginResponse {
  valid: boolean
  token: string
  name: string
  scope: string
}

export interface PasswordLoginResponse {
  valid: boolean
  token: string
  name: string
  scope: string
  auth_method: 'password' | 'quick_pin' | 'password_setup' | 'token'
  password_configured: boolean
  created_initial_password?: boolean
  expires_at?: string | null
}

export interface QuickPinResponse {
  pin: string
  expires_in_seconds: number
  lan_urls: string[]
}

export interface PasswordUpdateResponse {
  updated: boolean
  password_configured: boolean
  message: string
}

export interface RotatedDeviceCredential {
  device_id: string
  credential: string
  credential_epoch: number
}

export interface MemoryGraphNode {
  id: string
  memory_id?: string
  label: string
  kind: 'root' | 'hub' | 'memory' | 'profile'
  hub_key: string
  sub_cluster?: string
  category: string
  theme: string
  icon?: string
  content: string
  memory_type: string
  project_tag?: string | null
  confidence: number
  importance: number
  version?: number
}

export interface MemoryGraphHub {
  id: string
  key: string
  category: string
  theme: string
  icon: string
  child_count: number
}

export interface MemoryGraphEdge {
  id: string
  source: string
  target: string
  relation_type: string
  confidence: number
  kind: string
}

export interface MemoryGraphResponse {
  available?: boolean
  user_name: string
  nodes: MemoryGraphNode[]
  edges: MemoryGraphEdge[]
  hubs: MemoryGraphHub[]
  core_memory_blocks: Record<string, string>
  stats: {
    total_memories: number
    total_connections: number
    last_sync?: string
  }
}
