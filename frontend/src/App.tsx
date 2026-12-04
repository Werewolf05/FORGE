import { NavLink, Route, Routes, useNavigate } from 'react-router-dom'
import { Activity, Boxes, FlaskConical, LayoutDashboard, Plus, Settings, ShieldCheck, TerminalSquare, Waypoints } from 'lucide-react'
import Overview from './pages/Overview'
import Tasks from './pages/Tasks'
import TaskDetail from './pages/TaskDetail'
import NewTask from './pages/NewTask'
import EvidencePages from './pages/EvidencePages'
import Queue from './pages/Queue'

const nav = [
  ['Overview','/',LayoutDashboard], ['Tasks','/tasks',TerminalSquare], ['Task Queue','/queue',Waypoints], ['New Task','/tasks/new',Plus],
  ['Verification','/verification',ShieldCheck], ['VGRO Decisions','/vgro',Activity], ['Recovery History','/recovery',Waypoints],
  ['Experiments','/experiments',FlaskConical], ['Settings','/settings',Settings]
] as const

export default function App() {
  const navigate = useNavigate()
  return <div className="shell">
    <aside className="sidebar">
      <button className="brand" onClick={() => navigate('/')}><span className="brand-mark"><Boxes size={17}/></span><span>ASEP</span></button>
      <nav>{nav.map(([label,to,Icon]) => <NavLink key={label} to={to} end={to === '/'} className={({isActive}) => `nav-item ${isActive?'active':''}`}><Icon size={17}/><span>{label}</span></NavLink>)}</nav>
      <div className="connection"><span className="status-dot"/><span>Backend</span><strong>8000</strong></div>
    </aside>
    <main className="main"><Routes>
      <Route path="/" element={<Overview/>}/>
      <Route path="/tasks" element={<Tasks/>}/>
      <Route path="/queue" element={<Queue/>}/>
      <Route path="/tasks/new" element={<NewTask/>}/>
      <Route path="/tasks/:taskId" element={<TaskDetail/>}/>
      <Route path="/verification" element={<EvidencePages page="verification"/>}/>
      <Route path="/vgro" element={<EvidencePages page="vgro"/>}/>
      <Route path="/recovery" element={<EvidencePages page="recovery"/>}/>
      <Route path="/experiments" element={<EvidencePages page="experiments"/>}/>
      <Route path="/settings" element={<EvidencePages page="settings"/>}/>
    </Routes></main>
  </div>
}
