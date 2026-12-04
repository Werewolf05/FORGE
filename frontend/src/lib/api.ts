import type { Decision, Evidence, ExecutionAttempt, ExecutionResult, Experiment, QueueRunResult, QueueTask, RecoveryState, Task, TaskProviderStatus, VerificationReport, WorkerStatus } from '../types'

const base = (import.meta.env.VITE_ASEP_API_URL as string | undefined)?.replace(/\/$/, '') ||
  (import.meta.env.PROD ? '' : 'http://127.0.0.1:8000')
let apiToken = ''

export function setApiToken(token: string) {
  apiToken = token.trim()
}

export class ApiError extends Error {
  constructor(message: string, readonly status: number, readonly detail: unknown) {
    super(message)
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const headers = new Headers(init?.headers)
  headers.set('Content-Type', 'application/json')
  if (apiToken) headers.set('Authorization', `Bearer ${apiToken}`)
  const response = await fetch(`${base}${path}`, { ...init, headers })
  if (!response.ok) {
    let message = `Request failed (${response.status})`
    let detail: unknown = message
    try {
      const body = await response.json()
      detail = body.detail
      if (typeof body.detail === 'string') message = body.detail
      else if (body.detail && typeof body.detail === 'object' && 'error' in body.detail) message = String(body.detail.error)
      else message = JSON.stringify(body.detail)
    } catch { /* use fallback */ }
    throw new ApiError(message, response.status, detail)
  }
  return response.json() as Promise<T>
}

export const api = {
  health: () => request<{status:string;service:string}>('/health'),
  readiness: () => request<{status:string;service:string}>('/readyz'),
  taskProvider: () => request<TaskProviderStatus>('/api/v1/task-generation/provider'),
  tasks: (limit=100) => request<Task[]>(`/api/v1/tasks?limit=${limit}`),
  task: (id: string) => request<Task>(`/api/v1/tasks/${id}`),
  evidence: (id: string) => request<Evidence>(`/api/v1/tasks/${id}/evidence`),
  executions: (id: string) => request<ExecutionAttempt[]>(`/api/v1/tasks/${id}/executions`),
  execute: (title: string, description: string, repositoryPath: string) => request<ExecutionResult>('/api/v1/tasks/execute', {method:'POST', body:JSON.stringify({title, description, repository_path:repositoryPath})}),
  queue: (limit=50) => request<QueueTask[]>(`/api/v1/queue?limit=${limit}`),
  queueTask: (title:string, description:string, repositoryPath:string, priority:number) =>
    request<QueueTask>('/api/v1/tasks/queue', {method:'POST', body:JSON.stringify({title, description, repository_path:repositoryPath, priority})}),
  cancelTask: (id:string) => request<QueueTask>(`/api/v1/tasks/${id}/cancel`, {method:'POST'}),
  runNext: (workerId:string) => request<QueueRunResult>('/api/v1/queue/run-next', {method:'POST', body:JSON.stringify({worker_id:workerId})}),
  workers: () => request<WorkerStatus[]>('/api/v1/workers'),
  verificationHistory: (id: string) => request<VerificationReport[]>(`/api/v1/tasks/${id}/verification-history`),
  decisions: (id: string) => request<Decision[]>(`/api/v1/tasks/${id}/decisions`),
  latestDecision: (id: string) => request<Decision>(`/api/v1/tasks/${id}/decision`),
  recovery: (id: string) => request<RecoveryState>(`/api/v1/tasks/${id}/recovery`),
  experiments: (id: string) => request<Experiment[]>(`/api/v1/tasks/${id}/experiments`),
}
