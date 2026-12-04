export type LifecycleStatus = 'CREATED' | 'WORKTREE_READY' | 'PATCH_GENERATED' | 'PATCH_APPLIED' | 'VERIFYING' | 'VERIFIED' | 'FAILED' | 'INCOMPLETE' | 'BLOCKED' | 'REJECTED' | 'HUMAN_REVIEW_REQUIRED'
export type CheckStatus = 'PASS' | 'FAIL' | 'ERROR' | 'SKIPPED'
export type ReportStatus = 'VERIFIED' | 'FAILED' | 'INCOMPLETE' | 'BLOCKED'
export type VgroDecision = 'ACCEPT' | 'RETRY' | 'REPAIR' | 'OPTIMIZE' | 'REJECT' | 'HUMAN_REVIEW'

export interface Task {
  task_id: string; title: string; description: string; repository_name: string
  status: LifecycleStatus; base_commit_sha?: string; created_at: string
  metadata: Record<string, unknown> & { task_generation?: TaskGenerationInfo }
}
export interface TaskGenerationInfo {
  provider_id: string
  provider_version?: string
  model_id?: string | null
  status: string
  duration_ms?: number
  error_category?: string | null
  safe_message?: string | null
  context_file_count?: number
  context_bytes?: number
}
export interface TaskProviderStatus { provider_id: string; provider_version: string; model_id?: string | null; available: boolean; message: string }
export interface VerificationCheck { check_id: string; check_name: string; status: CheckStatus; mandatory: boolean; exit_code: number | null; failure_classification: string }
export interface VerificationReport { task_id: string; status: ReportStatus; summary: string; generated_at: string; checks: VerificationCheck[]; docker_available: boolean; image_available: boolean }
export interface Patch { task_id: string; patch_id: string; patch_sha256: string; patch_size: number; diff: string; changed_files: string[]; summary: string; version: number }
export interface Decision {
  task_id: string; decision: VgroDecision; explanation: string; reason_codes: string[]; reasons: Array<{code:string; explanation:string; evidence_references:string[]}>;
  evidence_references: string[]; policy_version: string; another_attempt_permitted: boolean; remaining_retry_budget: number; remaining_repair_budget: number; human_approval_required: boolean; decision_id?: string; created_at?: string
}
export interface RecoveryAttempt { attempt_id?: string; task_id: string; attempt_number: number; attempt_type: 'RETRY'|'REPAIR'; previous_decision: VgroDecision; result: 'STARTED'|'SUCCEEDED'|'FAILED'|'ABORTED'|'BLOCKED'; timestamp: string; provider_id?: string; verification_report_id?: string; subsequent_decision_id?: string; failure_reason?: string }
export interface RecoveryState { task_id: string; remaining_retry_budget: number; remaining_repair_budget: number; attempts: RecoveryAttempt[] }
export interface Evidence { task: Task; worktree: {task_id:string; repository_name:string;base_commit_sha:string;created_at:string;dirty_repository:boolean;cleanup_completed:boolean}|null; patch: Patch|null; verification: VerificationReport|null; latest_vgro_decision: Decision|null }
export interface ExecutionResult { task_id:string; status:LifecycleStatus; task:Task; plan:Record<string,unknown>; patch:Patch|null; verification:VerificationReport|null; latest_vgro_decision:Decision|null; recovery:{attempts:RecoveryAttempt[];latest_decision:Decision|null;stop_reason:string}|null; final_outcome:string }
export interface ExecutionAttempt { execution_id:string; task_id:string; attempt_number:number; status:'RUNNING'|'COMPLETED'|'FAILED'|'ABANDONED'; started_at:string; heartbeat_at:string; lease_expires_at:string; finished_at:string|null }
export interface Experiment { experiment_id:string; task_id:string; name:string; status:string; evaluation_fingerprint:string; metadata:Record<string,unknown>; created_at:string }
export interface QueueTask {
  task_id:string; title:string; status:LifecycleStatus; queue_state:string; priority:number
  cancellation_requested:boolean; created_at:string
}
export interface WorkerStatus { worker_id:string; capacity:number; active:boolean; last_heartbeat_at:string }
export interface QueueRunResult {
  claimed:boolean; worker_id:string; task_id:string|null; status:LifecycleStatus|null
  queue_state:string|null; final_outcome:string|null
}
