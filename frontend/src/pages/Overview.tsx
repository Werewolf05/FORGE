import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { Plus } from 'lucide-react'
import { api } from '../lib/api'
import type { Decision, Task } from '../types'

export default function Overview() {
  const [tasks, setTasks] = useState<Task[]>([])
  const [decisions, setDecisions] = useState<Decision[]>([])
  const [error, setError] = useState('')
  const [loading, setLoading] = useState(true)

  useEffect(() => {
    let active = true
    async function load() {
      try {
        const items = await api.tasks()
        if (!active) return
        setTasks(items)
        const loaded: Decision[] = []
        await Promise.all(items.slice(0, 20).map(async (task) => {
          try { loaded.push(await api.latestDecision(task.task_id)) } catch { /* optional evidence */ }
        }))
        if (active) setDecisions(loaded)
      } catch (caught) {
        if (active) setError(caught instanceof Error ? caught.message : 'Unable to load dashboard')
      } finally {
        if (active) setLoading(false)
      }
    }
    void load()
    return () => { active = false }
  }, [])

  const accepted = decisions.filter((decision) => decision.decision === 'ACCEPT').length
  const failed = tasks.filter((task) => ['FAILED', 'BLOCKED', 'REJECTED', 'INCOMPLETE', 'HUMAN_REVIEW_REQUIRED'].includes(task.status)).length

  return (
    <>
      <div className="page-header">
        <div><h1>Overview</h1><p>Engineering activity and verification health</p></div>
        <Link className="button primary" to="/tasks/new"><Plus size={15} />New Task</Link>
      </div>
      {error && <div className="error-banner">Backend unavailable: {error}</div>}
      {loading && <div className="loading">Loading dashboard…</div>}
      {!loading && !error && (
        <>
          <div className="grid-4">
            <div className="panel stat"><div className="stat-label">Total tasks</div><div className="stat-value">{tasks.length}</div></div>
            <div className="panel stat"><div className="stat-label">Accepted decisions</div><div className="stat-value">{accepted}</div></div>
            <div className="panel stat"><div className="stat-label">Failed / blocked</div><div className="stat-value">{failed}</div></div>
            <div className="panel stat"><div className="stat-label">VGRO decisions loaded</div><div className="stat-value">{decisions.length}</div></div>
          </div>
          <div className="content-grid">
            <section className="panel">
              <div className="panel-head">Recent tasks <span>{tasks.length} total</span></div>
              {tasks.length ? [...tasks].sort((a, b) => b.created_at.localeCompare(a.created_at)).slice(0, 8).map((task) => (
                <Link className="row" key={task.task_id} to={`/tasks/${task.task_id}`}>
                  <div style={{ flex: 1 }}><div className="task-title">{task.title}</div><div className="muted">{task.task_id}</div></div>
                  <span className={`status ${task.status.toLowerCase()}`}>{task.status}</span>
                </Link>
              )) : <div className="empty">No tasks have been submitted.</div>}
            </section>
            <section className="panel">
              <div className="panel-head">Recent VGRO decisions <span>persisted evidence</span></div>
              {decisions.length ? decisions.slice(0, 8).map((decision) => (
                <div className="row" key={decision.decision_id || decision.task_id}>
                  <div style={{ flex: 1 }}><div className="task-title"><Link style={{ color: 'inherit', textDecoration: 'none' }} to={`/tasks/${decision.task_id}`}>{decision.task_id}</Link></div><div className="muted">{decision.evidence_references.length} evidence references</div></div>
                  <span className={`status ${decision.decision.toLowerCase()}`}>{decision.decision}</span>
                </div>
              )) : <div className="empty">No VGRO decisions available.</div>}
            </section>
          </div>
        </>
      )}
    </>
  )
}
