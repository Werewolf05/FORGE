import { useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { Plus } from 'lucide-react'
import { api } from '../lib/api'
import type { Task } from '../types'

export default function Tasks(){const [tasks,setTasks]=useState<Task[]>([]);const [query,setQuery]=useState('');const [status,setStatus]=useState('ALL');const [error,setError]=useState('');const [loading,setLoading]=useState(true)
 useEffect(()=>{api.tasks().then(setTasks).catch(e=>setError(e.message)).finally(()=>setLoading(false))},[])
 const filtered=useMemo(()=>tasks.filter(t=>(status==='ALL'||t.status===status)&&(`${t.title} ${t.description} ${t.task_id} ${t.repository_name}`).toLowerCase().includes(query.toLowerCase())),[tasks,query,status])
 return <><div className="page-header"><div><h1>Tasks</h1><p>Repository engineering tasks and lifecycle state</p></div><Link className="button primary" to="/tasks/new"><Plus size={15}/>New Task</Link></div>
 {error&&<div className="error-banner">{error}</div>}<div className="toolbar"><input className="input" placeholder="Search tasks…" value={query} onChange={e=>setQuery(e.target.value)}/><select className="select" value={status} onChange={e=>setStatus(e.target.value)}><option>ALL</option>{['CREATED','WORKTREE_READY','PATCH_APPLIED','VERIFYING','VERIFIED','FAILED','INCOMPLETE','BLOCKED','REJECTED','HUMAN_REVIEW_REQUIRED'].map(s=><option key={s}>{s}</option>)}</select></div>
 <section className="panel table-wrap"><table className="table"><thead><tr><th>Task</th><th>Repository</th><th>Status</th><th>Created</th></tr></thead><tbody>{loading?<tr><td colSpan={4}><div className="loading">Loading tasks…</div></td></tr>:filtered.map(t=><tr key={t.task_id}><td><Link style={{color:'#e7e9ee',textDecoration:'none',fontWeight:600}} to={`/tasks/${t.task_id}`}>{t.title}</Link><div className="muted">{t.task_id}</div></td><td>{t.repository_name}</td><td><span className={`status ${t.status.toLowerCase()}`}>{t.status}</span></td><td className="muted">{new Date(t.created_at).toLocaleString()}</td></tr>)}</tbody></table>{!loading&&!filtered.length&&<div className="empty">No tasks match the current filters.</div>}</section></>
}
