import { FormEvent, useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { api, setApiToken } from '../lib/api'
import type { Decision, Experiment, RecoveryAttempt, TaskProviderStatus, VerificationReport } from '../types'

export default function EvidencePages({ page }: { page: 'verification' | 'vgro' | 'recovery' | 'experiments' | 'settings' }) {
  const [rows, setRows] = useState<unknown[]>([])
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)
  const [provider, setProvider] = useState<TaskProviderStatus | null>(null)
  const [token, setToken] = useState('')
  const [databaseReady, setDatabaseReady] = useState<boolean | null>(null)

  useEffect(() => {
    let active = true
    async function load() {
      setLoading(true)
      try {
        if (page === 'settings') {
          const [providerResult, readinessResult] = await Promise.allSettled([
            api.taskProvider(),
            api.readiness(),
          ])
          if (!active) return
          const failures: string[] = []
          if (providerResult.status === 'fulfilled') setProvider(providerResult.value)
          else failures.push(providerResult.reason instanceof Error ? providerResult.reason.message : 'Provider health is unavailable')
          setDatabaseReady(readinessResult.status === 'fulfilled')
          if (readinessResult.status === 'rejected') failures.push(readinessResult.reason instanceof Error ? readinessResult.reason.message : 'Database health is unavailable')
          setError(failures.join(' · '))
          return
        }
        const tasks = await api.tasks()
        let loaded: unknown[] = []
        if (page === 'verification') {
          const data = await Promise.all(tasks.map(async (task) => { try { return await api.verificationHistory(task.task_id) } catch { return [] } }))
          loaded = data.flat()
        } else if (page === 'vgro') {
          const data = await Promise.all(tasks.map(async (task) => { try { return await api.decisions(task.task_id) } catch { return [] } }))
          loaded = data.flat()
        } else if (page === 'recovery') {
          const data = await Promise.all(tasks.map(async (task) => { try { return (await api.recovery(task.task_id)).attempts } catch { return [] } }))
          loaded = data.flat()
        } else if (page === 'experiments') {
          const data = await Promise.all(tasks.map(async (task) => { try { return await api.experiments(task.task_id) } catch { return [] } }))
          loaded = data.flat()
        }
        if (active) setRows(loaded)
      } catch (caught) {
        if (active) setError(caught instanceof Error ? caught.message : 'Unable to load evidence')
      } finally {
        if (active) setLoading(false)
      }
    }
    void load()
    return () => { active = false }
  }, [page])

  const title = { verification: 'Verification', vgro: 'VGRO Decisions', recovery: 'Recovery History', experiments: 'Experiments', settings: 'Settings' }[page]

  function applyToken(event: FormEvent) {
    event.preventDefault()
    setApiToken(token)
    setError('')
    api.taskProvider()
      .then((status) => { setProvider(status); setError('') })
      .catch((caught: unknown) => setError(caught instanceof Error ? caught.message : 'Authentication failed'))
    api.readiness()
      .then(() => setDatabaseReady(true))
      .catch(() => setDatabaseReady(false))
  }

  return (
    <>
      <div className="page-header"><div><h1>{title}</h1><p>{page === 'settings' ? 'Backend and dashboard configuration' : 'Persisted evidence across engineering tasks'}</p></div></div>
      {error && <div className="error-banner">{error}</div>}
      {page === 'settings' ? (
        <section className="panel form-panel">
          <div className="panel-head">Configuration</div>
          <div style={{ padding: '16px' }}>
            <form onSubmit={applyToken}>
              <div className="field"><label htmlFor="api-token">API bearer token</label><input id="api-token" className="input" type="password" autoComplete="off" value={token} onChange={(event) => setToken(event.target.value)} placeholder="Required in production" /></div>
              <button className="button primary" type="submit">Apply token</button>
              <div className="muted" style={{ marginTop: 6 }}>Held in page memory only; it is not saved to browser storage.</div>
            </form>
            <div className="field"><label>Backend API URL</label><input className="input" value={(import.meta.env.VITE_ASEP_API_URL as string | undefined) || 'http://127.0.0.1:8000'} readOnly /></div>
            <div className="field"><label>Database readiness</label><div className={`status ${databaseReady ? 'accept' : 'blocked'}`}>{databaseReady === null ? 'CHECKING' : databaseReady ? 'READY' : 'UNAVAILABLE'}</div></div>
            <div className="field"><label>Task-generation provider</label><div className="task-title">{provider ? `${provider.provider_id} · ${provider.provider_version}` : 'Unavailable status'}</div><div className="muted" style={{ marginTop: 6 }}>{provider ? provider.message : 'Provider status is not available.'}</div><div className={`status ${provider?.available ? 'accept' : 'blocked'}`} style={{ display: 'inline-flex', marginTop: 8 }}>{provider?.available ? 'AVAILABLE' : 'UNAVAILABLE'}</div></div>
            <div className="muted">Set VITE_ASEP_API_URL before starting the frontend. Repository execution remains controlled by the FastAPI backend.</div>
          </div>
        </section>
      ) : (
        <section className="panel table-wrap">
          {loading ? <div className="loading">Loading evidence…</div> : page === 'verification' ? (
            <><table className="table"><thead><tr><th>Task</th><th>Report</th><th>Status</th><th>Checks</th><th>Generated</th></tr></thead><tbody>{(rows as VerificationReport[]).map((report) => <tr key={`${report.task_id}-${report.generated_at}`}><td><Link style={{ color: '#e7e9ee', textDecoration: 'none' }} to={`/tasks/${report.task_id}`}>{report.task_id}</Link></td><td>{report.summary}</td><td><span className={`status ${report.status.toLowerCase()}`}>{report.status}</span></td><td>{report.checks.length}</td><td className="muted">{new Date(report.generated_at).toLocaleString()}</td></tr>)}</tbody></table>{!rows.length && <div className="empty">No verification reports are available.</div>}</>
          ) : page === 'vgro' ? (
            <><table className="table"><thead><tr><th>Task</th><th>Decision</th><th>Policy</th><th>Budgets</th><th>Explanation</th></tr></thead><tbody>{(rows as Decision[]).map((decision) => <tr key={decision.decision_id || decision.created_at || decision.task_id}><td><Link style={{ color: '#e7e9ee', textDecoration: 'none' }} to={`/tasks/${decision.task_id}`}>{decision.task_id}</Link></td><td><span className={`status ${decision.decision.toLowerCase()}`}>{decision.decision}</span></td><td>{decision.policy_version}</td><td>R {decision.remaining_retry_budget} / P {decision.remaining_repair_budget}</td><td className="muted">{decision.explanation}</td></tr>)}</tbody></table>{!rows.length && <div className="empty">No VGRO decisions are available.</div>}</>
          ) : page === 'recovery' ? (
            <><table className="table"><thead><tr><th>#</th><th>Task</th><th>Type</th><th>Provider</th><th>Status</th><th>Timestamp</th></tr></thead><tbody>{(rows as RecoveryAttempt[]).map((attempt) => <tr key={attempt.attempt_id || `${attempt.task_id}-${attempt.attempt_number}`}><td>{attempt.attempt_number}</td><td><Link style={{ color: '#e7e9ee', textDecoration: 'none' }} to={`/tasks/${attempt.task_id}`}>{attempt.task_id}</Link></td><td>{attempt.attempt_type}</td><td>{attempt.provider_id || 'Not recorded'}</td><td><span className={`status ${attempt.result.toLowerCase()}`}>{attempt.result}</span></td><td className="muted">{new Date(attempt.timestamp).toLocaleString()}</td></tr>)}</tbody></table>{!rows.length && <div className="empty">No recovery attempts are available.</div>}</>
          ) : (
            <><table className="table"><thead><tr><th>Experiment</th><th>Task</th><th>Status</th><th>Fingerprint</th><th>Created</th></tr></thead><tbody>{(rows as Experiment[]).map((experiment) => <tr key={experiment.experiment_id}><td>{experiment.name}</td><td><Link style={{ color: '#e7e9ee', textDecoration: 'none' }} to={`/tasks/${experiment.task_id}`}>{experiment.task_id}</Link></td><td><span className={`status ${experiment.status.toLowerCase()}`}>{experiment.status}</span></td><td className="muted">{experiment.evaluation_fingerprint.slice(0, 12) || '—'}</td><td className="muted">{new Date(experiment.created_at).toLocaleString()}</td></tr>)}</tbody></table>{!rows.length && <div className="empty">No experiments are available.</div>}</>
          )}
        </section>
      )}
    </>
  )
}
