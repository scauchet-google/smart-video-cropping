import { useEffect, useRef } from 'react'
import { useParams, useNavigate } from 'react-router-dom'
import { useJobStore } from '@/store/useJobStore'
import { PipelineStepper } from '@/components/PipelineStepper'
import { Activity, Terminal, ArrowRight } from 'lucide-react'

export function JobStatus() {
  const { jobId } = useParams<{ jobId: string }>()
  const navigate = useNavigate()
  const { status, logs, currentModule, resultUrl, connectToJob, disconnect } = useJobStore()
  const logsEndRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (jobId) {
       // Mock the API call to create the job, since we only did WS in NewJob
       fetch('http://localhost:8000/api/v1/jobs', {
         method: 'POST',
         headers: { 'Content-Type': 'application/json' },
         body: JSON.stringify({ source_gs_url: "gs://fsa-smart-crop-raw-input/mock_video.mp4", aggressiveness: 1.0, priority_target: "speaker" })
       }).catch(console.error)
       
       connectToJob(jobId)
    }
    return () => disconnect()
  }, [jobId, connectToJob, disconnect])

  useEffect(() => {
    logsEndRef.current?.scrollIntoView({ behavior: 'smooth' })
  }, [logs])

  const handleAuditClick = () => {
    navigate(`/job/${jobId}/audit`)
  }

  const handleResultClick = () => {
    navigate(`/job/${jobId}/result`)
  }

  return (
    <div className="max-w-6xl mx-auto py-4 animate-in fade-in duration-500">
      <div className="flex justify-between items-end mb-8">
        <div>
           <div className="flex items-center gap-3 mb-2">
             <div className="w-8 h-8 rounded-lg bg-indigo-500/20 flex items-center justify-center">
                <Activity className="w-4 h-4 text-indigo-400" />
             </div>
             <h1 className="text-3xl font-bold tracking-tight text-white">Pipeline Telemetry</h1>
           </div>
           <p className="text-zinc-400 font-mono text-sm">Job ID: {jobId}</p>
        </div>
        
        {status === 'AwaitingAudit' && (
           <button 
             onClick={handleAuditClick}
             className="flex items-center gap-2 px-6 py-2.5 rounded-lg font-semibold text-white bg-indigo-600 hover:bg-indigo-500 transition-all shadow-lg shadow-indigo-500/25 animate-in slide-in-from-right-8"
           >
             Proceed to Human Audit <ArrowRight className="w-4 h-4" />
           </button>
        )}

        {status === 'Completed' && (
           <button 
             onClick={handleResultClick}
             className="flex items-center gap-2 px-6 py-2.5 rounded-lg font-semibold text-white bg-emerald-600 hover:bg-emerald-500 transition-all shadow-lg shadow-emerald-500/25 animate-in slide-in-from-right-8"
           >
             View Final Render <ArrowRight className="w-4 h-4" />
           </button>
        )}
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-8">
         <div className="bg-[#111] border border-white/5 rounded-2xl p-8 backdrop-blur-xl">
            <h3 className="text-lg font-semibold text-white mb-8 tracking-tight">Processing Stages</h3>
            <PipelineStepper currentModule={currentModule} status={status} />
         </div>

         {status === 'Completed' ? (
           <div className="bg-[#0a0a0a] border border-emerald-500/20 rounded-2xl p-6 flex flex-col items-center justify-center h-[500px] overflow-hidden shadow-[0_0_30px_rgba(16,185,129,0.1)] relative group">
             {resultUrl ? (
               <>
                 <h3 className="text-sm font-semibold text-emerald-400 mb-4 uppercase tracking-wider w-full text-left absolute top-6 left-6 z-10 drop-shadow-md">Final Render (9:16)</h3>
                 <video 
                   src={resultUrl} 
                   controls 
                   className="h-full max-h-full rounded-lg object-contain bg-black shadow-2xl ring-1 ring-white/10"
                   autoPlay
                 />
                 <div className="absolute top-6 right-6 z-10 flex items-center gap-2">
                   <span className="relative flex h-2 w-2">
                     <span className="relative inline-flex rounded-full h-2 w-2 bg-emerald-500"></span>
                   </span>
                   <span className="text-xs text-emerald-500 font-mono">STREAMING CDN</span>
                 </div>
               </>
             ) : (
               <div className="flex flex-col items-center text-zinc-500 animate-pulse">
                 <Terminal className="w-8 h-8 mb-4 opacity-50" />
                 <p className="font-mono text-sm">Awaiting video URL...</p>
               </div>
             )}
           </div>
         ) : (
           <div className="bg-[#0a0a0a] border border-white/5 rounded-2xl p-6 flex flex-col items-start h-[500px] overflow-hidden">
              <div className="flex items-center gap-2 mb-4 w-full border-b border-white/5 pb-4">
                 <Terminal className="w-5 h-5 text-zinc-500" />
                 <h3 className="text-sm font-semibold text-zinc-400">Live Console Output</h3>
                 <div className="ml-auto flex items-center gap-2">
                   <span className="relative flex h-2 w-2">
                     {(status === 'Analyzing' || status === 'Rendering') && <span className="animate-ping absolute inline-flex h-full w-full rounded-full bg-emerald-400 opacity-75"></span>}
                     <span className="relative inline-flex rounded-full h-2 w-2 bg-emerald-500"></span>
                   </span>
                   <span className="text-xs text-zinc-500 font-mono">WS_CONNECT</span>
                 </div>
              </div>
              
              <div className="flex-1 w-full overflow-y-auto font-mono text-xs custom-scrollbar">
                 <div className="space-y-2 pb-4">
                    {logs.map((log, i) => (
                      <div key={i} className="flex gap-4">
                         <span className="text-zinc-600 select-none">[{new Date().toISOString().split('T')[1].substring(0,8)}]</span>
                         <span className={
                           log.includes('Error') ? 'text-red-400' :
                           log.includes('Paused') || log.includes('Awaiting') ? 'text-amber-400' :
                           log.includes('successfully') ? 'text-emerald-400' :
                           'text-zinc-300'
                         }>{log}</span>
                      </div>
                    ))}
                    <div ref={logsEndRef} />
                 </div>
              </div>
           </div>
         )}
      </div>
    </div>
  )
}
