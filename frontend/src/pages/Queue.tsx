import { useCallback, useEffect, useState, type FormEvent } from 'react'
import { api } from '../lib/api'
import type { QueueTask, WorkerStatus } from '../types'

export default function Queue() {
  const [tasks, setTasks] = useState<QueueTask[]>([])
  const [workers, setWorkers] = useState<WorkerStatus[]>([])
  const [workerId, setWorkerId] = useState('dashboard-worker')
  const [title, setTitle] = useState('')
  const [description, setDescription] = useState('')
  const [repository, setRepository] = useState('')
  const [priority, setPriority] = useState(0)
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  const refresh = useCallback(async (clearError = true) => {
    if (clearError) setError('')
    try {
      const [queue, currentWorkers] = await Promise.all([api.queue(), api.workers()])
      setTasks(queue)
      setWorkers(currentWorkers)
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'Unable to load the task queue')
    } finally {
      setLoading(false)
    }
  }, [])

  useEffect(() => { void refresh() }, [refresh])

  async function submitTask(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    setBusy(true)
    setNotice('')
    try {
      await api.queueTask(title, description, repository, priority)
      setTitle('')
      setDescription('')
      setNotice('Task added to the persistent queue.')
      await refresh()
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'Unable to queue task')
    } finally {
      setBusy(false)
    }
  }

  async function runNext() {
    setBusy(true)
    setNotice('')
    try {
      const result = await api.runNext(workerId)
      setNotice(result.claimed ? `Worker processed ${result.task_id}: ${result.final_outcome}` : 'No eligible queued task.')
      await refresh()
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'Queue execution failed')
      await refresh(false)
    } finally {
      setBusy(false)
    }
  }

  async function cancel(task: QueueTask) {
    setBusy(true)
    try {
      await api.cancelTask(task.task_id)
      setNotice(`Cancellation requested for ${task.task_id}.`)
      await refresh()
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : 'Unable to cancel task')
    } finally {
      setBusy(false)
    }
  }

  return <>
    <div className="page-header"><div><h1>Task Queue</h1><p>Persistent scheduling, worker heartbeats and task cancellation</p></div>
      <button className="button primary" disabled={busy} onClick={() => void runNext()}>Run next task</button></div>
    {notice && <div className="panel">{notice}</div>}
    {error && <div className="error-banner">{error}</div>}
    {loading ? <div className="loading">Loading queue…</div> : <>
      <section className="panel">
        <div className="panel-head">Schedule a task <span>Priority ordered, dependencies available through the API</span></div>
        <form className="queue-form" onSubmit={(event) => void submitTask(event)}>
          <label>Title<input required maxLength={200} value={title} onChange={(event) => setTitle(event.target.value)} /></label>
          <label>Description<textarea required minLength={10} maxLength={12000} value={description} onChange={(event) => setDescription(event.target.value)} /></label>
          <label>Repository path<input required value={repository} onChange={(event) => setRepository(event.target.value)} /></label>
          <label>Priority<input type="number" min={-1000} max={1000} value={priority} onChange={(event) => setPriority(Number(event.target.value))} /></label>
          <button className="button primary" disabled={busy}>Add to queue</button>
        </form>
      </section>
      <section className="panel">
        <div className="panel-head">Workers <span>{workers.filter((worker) => worker.active).length} healthy</span></div>
        {workers.length ? workers.map((worker) => <div className="row" key={worker.worker_id}>
          <span style={{flex:1}}>{worker.worker_id}</span><span className={`status ${worker.active ? 'verified' : 'failed'}`}>{worker.active ? 'HEALTHY' : 'STALE'}</span>
          <span className="muted">capacity {worker.capacity}</span>
        </div>) : <div className="empty">Workers register when they claim queued work.</div>}
        <label className="worker-input">Worker ID<input maxLength={64} value={workerId} onChange={(event) => setWorkerId(event.target.value)} /></label>
      </section>
      <section className="panel">
        <div className="panel-head">Scheduled tasks <span>{tasks.length} shown</span></div>
        {tasks.length ? tasks.map((task) => <div className="row" key={task.task_id}>
          <div style={{flex:1}}><div className="task-title">{task.title}</div><div className="muted">{task.task_id} · priority {task.priority}</div></div>
          <span className={`status ${task.queue_state.toLowerCase()}`}>{task.queue_state}</span>
          {!['COMPLETED', 'FAILED', 'CANCELLED'].includes(task.queue_state) &&
            <button className="button" disabled={busy} onClick={() => void cancel(task)}>Cancel</button>}
        </div>) : <div className="empty">The task queue is empty.</div>}
      </section>
    </>}
  </>
}
