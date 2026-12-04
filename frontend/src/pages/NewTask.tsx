import { FormEvent, useEffect, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { ArrowRight } from 'lucide-react'
import { api, ApiError } from '../lib/api'
import type { TaskProviderStatus } from '../types'

export default function NewTask() {
  const [title, setTitle] = useState('')
  const [description, setDescription] = useState('')
  const [repo, setRepo] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [provider, setProvider] = useState<TaskProviderStatus | null>(null)
  const navigate = useNavigate()

  useEffect(() => {
    api.taskProvider().then(setProvider).catch(() => setProvider(null))
  }, [])

  async function submit(event: FormEvent) {
    event.preventDefault()
    setBusy(true)
    setError('')
    try {
      const result = await api.execute(title, description, repo)
      navigate(`/tasks/${result.task_id}`)
    } catch (caught) {
      if (caught instanceof ApiError && caught.detail && typeof caught.detail === 'object' && 'task_id' in caught.detail) {
        navigate(`/tasks/${String(caught.detail.task_id)}`)
      } else {
        setError(caught instanceof Error ? caught.message : 'Task submission failed')
      }
    } finally {
      setBusy(false)
    }
  }

  return (
    <>
      <div className="page-header">
        <div><h1>New engineering task</h1><p>Submit a task for isolated, Docker-verified execution</p></div>
      </div>
      {provider && !provider.available && (
        <div className="error-banner">
          Task-generation provider unavailable ({provider.provider_id}). Submission will be recorded as failed; no patch will be fabricated.
        </div>
      )}
      {!provider && <div className="muted" style={{ marginBottom: 12 }}>Provider availability could not be checked. Backend will decide safely.</div>}
      <section className="panel form-panel">
        <form onSubmit={submit} style={{ padding: '20px' }}>
          {error && <div className="error-banner">{error}</div>}
          <div className="field">
            <label htmlFor="task-title">Task title</label>
            <input id="task-title" className="input" required minLength={1} maxLength={200} value={title} onChange={(event) => setTitle(event.target.value)} placeholder="Fix email validation during registration" />
          </div>
          <div className="field">
            <label htmlFor="task-description">Task description</label>
            <textarea id="task-description" className="textarea" required minLength={10} maxLength={12000} value={description} onChange={(event) => setDescription(event.target.value)} placeholder="Describe the bug or required engineering change…" />
          </div>
          <div className="field">
            <label htmlFor="repository-path">Repository path</label>
            <input id="repository-path" className="input" required value={repo} onChange={(event) => setRepo(event.target.value)} placeholder="/absolute/path/to/repository" />
            <div className="muted" style={{ marginTop: 7 }}>ASEP validates this path against configured allowed roots.</div>
          </div>
          <button className="button primary" disabled={busy} type="submit">
            {busy ? 'Executing task…' : 'Submit task'}<ArrowRight size={15} />
          </button>
        </form>
      </section>
    </>
  )
}
