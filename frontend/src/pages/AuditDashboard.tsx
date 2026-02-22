import { useState, useEffect, useRef } from 'react'
import { useParams, useNavigate } from 'react-router-dom'
import { PenTool, Check, CheckCircle2, PlayCircle } from 'lucide-react'
import { cn } from '@/lib/utils'

interface BoundingBox { time_offset: number; x_min: number; y_min: number; x_max: number; y_max: number }
interface Track { track_id: number; confidence: number; frames: BoundingBox[] }
interface Shot {
  shot_id: string; start_time: number; end_time: number;
  keyframe_url: string; selected_track_id: number | null;
  available_tracks: Track[]
}
interface JobMetadata {
  job_id: string; video_url: string; video_width: number; video_height: number;
  shots: Shot[]
}

export function AuditDashboard() {
  const { jobId } = useParams<{ jobId: string }>()
  const navigate = useNavigate()
  const [metadata, setMetadata] = useState<JobMetadata | null>(null)
  const [activeShotIndex, setActiveShotIndex] = useState(0)
  const [currentTime, setCurrentTime] = useState(0)
  const [isAutoPlay, setIsAutoPlay] = useState(true)
  const videoRef = useRef<HTMLVideoElement>(null)

  useEffect(() => {
    // Fetch mock metadata
    fetch(`http://localhost:8000/api/v1/jobs/${jobId}/metadata`)
      .then(res => res.json())
      .then(data => setMetadata(data))
      .catch(console.error)
  }, [jobId])

  if (!metadata) return <div className="p-10 text-zinc-400 flex justify-center"><div className="animate-pulse">Loading Metadata...</div></div>

  const handleOverride = (shotId: string, trackId: number) => {
    setMetadata(prev => {
      if(!prev) return prev;
      return {
        ...prev,
        shots: prev.shots.map(s => s.shot_id === shotId ? { ...s, selected_track_id: trackId } : s)
      }
    })
  }

  const handleApprove = async () => {
    try {
      await fetch(`http://localhost:8000/api/v1/jobs/${jobId}/metadata`, {
        method: 'PUT',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(metadata)
      });
      // Trigger render
      await fetch(`http://localhost:8000/api/v1/jobs/${jobId}/render`, { method: 'POST' });
      navigate(`/job/${jobId}`)
    } catch (e) {
      console.error(e)
    }
  }

  const activeShot = metadata.shots[activeShotIndex]

  return (
    <div className="max-w-[1400px] mx-auto py-4 h-full flex flex-col animate-in fade-in duration-500">
      <div className="flex justify-between items-end mb-6 shrink-0">
        <div>
           <div className="flex items-center gap-3 mb-1">
             <div className="w-8 h-8 rounded-lg bg-emerald-500/20 flex items-center justify-center">
                <PenTool className="w-4 h-4 text-emerald-400" />
             </div>
             <h1 className="text-2xl font-bold tracking-tight text-white">Director's Audit Mode</h1>
           </div>
           <p className="text-zinc-400 text-sm">Review Gemini 3.0 Set-of-Marks selections and override if necessary.</p>
        </div>
        
        <button 
           onClick={handleApprove}
           className="flex items-center gap-2 px-6 py-2.5 rounded-lg font-semibold text-white bg-emerald-600 hover:bg-emerald-500 transition-all shadow-lg shadow-emerald-500/25"
        >
           <CheckCircle2 className="w-4 h-4" /> Approve & Render
        </button>
      </div>

      <div className="flex gap-6 flex-1 min-h-0">
         {/* Sidebar: Shot List */}
         <div className="w-80 bg-[#111] border border-white/5 rounded-2xl p-4 flex flex-col gap-2 shrink-0 overflow-y-auto custom-scrollbar">
            <h3 className="text-sm font-semibold text-zinc-400 px-2 pt-2 mb-2 uppercase tracking-wider">Detected Shots</h3>
            {metadata.shots.map((shot, idx) => (
               <button
                  key={shot.shot_id}
                  onClick={() => {
                     setIsAutoPlay(false);
                     setActiveShotIndex(idx);
                     if (videoRef.current) {
                        videoRef.current.currentTime = shot.start_time;
                        videoRef.current.play();
                     }
                  }}
                  className={cn(
                    "flex flex-col text-left p-3 rounded-xl border transition-all duration-200 group",
                    activeShotIndex === idx 
                       ? "bg-indigo-500/10 border-indigo-500/30 shadow-[0_4px_20px_-5px_rgba(99,102,241,0.2)]" 
                       : "bg-white/5 border-transparent hover:bg-white/10"
                  )}
               >
                  <div className="flex justify-between w-full items-center mb-1">
                     <span className={cn("font-medium text-sm", activeShotIndex===idx ? "text-indigo-400" : "text-zinc-300")}>Shot {idx+1}</span>
                     <span className="text-xs font-mono text-zinc-500">{shot.start_time}s - {shot.end_time}s</span>
                  </div>
                  <div className="flex items-center space-x-2 text-xs text-zinc-400">
                     <span>Target ID:</span>
                     <span className={cn("font-mono font-bold px-1.5 rounded-sm", activeShotIndex===idx ? "bg-indigo-500/20 text-indigo-300" : "bg-white/10")}>{shot.selected_track_id}</span>
                  </div>
               </button>
            ))}
         </div>

         {/* Main content: Visual Review */}
         {activeShot && (
            <div className="flex-1 bg-[#0a0a0a] border border-white/5 rounded-2xl flex items-center justify-center p-8 relative overflow-hidden group">
               {/* Video frame wrapper */}
               <div className="relative w-full max-w-4xl aspect-video bg-black/50 border border-white/10 rounded-lg shadow-2xl overflow-hidden shadow-black/50 ring-1 ring-white/5">
                  <div className="absolute inset-0 bg-gradient-to-t from-black/80 via-transparent to-transparent z-10 pointer-events-none mix-blend-multiply" />
                  
                  {!isAutoPlay && (
                     <div className="absolute top-4 left-4 z-40">
                        <button 
                           onClick={() => { setIsAutoPlay(true); if (videoRef.current) videoRef.current.play() }}
                           className="bg-indigo-600/90 hover:bg-indigo-500 text-white px-4 py-2 rounded-full text-xs font-bold shadow-[0_0_20px_rgba(99,102,241,0.4)] transition-all flex items-center gap-2 backdrop-blur-md"
                        >
                           <PlayCircle className="w-4 h-4" /> Resume Autoplay
                        </button>
                     </div>
                  )}

                  {/* Real Video playback instead of Keyframe */}
                  {metadata.video_url ? (
                     <video 
                        ref={videoRef}
                        src={metadata.video_url} 
                        autoPlay loop muted playsInline
                        onTimeUpdate={(e) => {
                           const cTime = e.currentTarget.currentTime;
                           setCurrentTime(cTime);
                           if (isAutoPlay) {
                              // Auto-sync active shot
                              const activeIdx = metadata.shots.findIndex(s => cTime >= s.start_time && cTime <= s.end_time);
                              if (activeIdx !== -1 && activeIdx !== activeShotIndex) {
                                  setActiveShotIndex(activeIdx);
                              }
                           } else {
                              // Loop the currently clicked shot
                              const currentShot = metadata.shots[activeShotIndex];
                              if (currentShot && cTime >= currentShot.end_time) {
                                  e.currentTarget.currentTime = currentShot.start_time;
                                  e.currentTarget.play();
                              }
                           }
                        }}
                        className="w-full h-full object-cover opacity-80" 
                     />
                  ) : (
                     <img src={activeShot.keyframe_url} alt="Keyframe" className="w-full h-full object-cover opacity-80" />
                  )}

                  {/* Draw Boundaries (converting normalized coords to %) overlay */}
                  <div className="absolute inset-0 z-20">
                     {activeShot.available_tracks.map(track => {
                        if (track.frames.length === 0) return null;
                        
                        // Find the closest frame to currentTime
                        const box = track.frames.reduce((prev, curr) => {
                           return (Math.abs(curr.time_offset - currentTime) < Math.abs(prev.time_offset - currentTime) ? curr : prev);
                        });
                        
                        // Only draw bounding box if this track actually appears at the current time
                        // (i.e. if the closest frame is within 0.5 seconds)
                        if (Math.abs(box.time_offset - currentTime) > 0.5) return null;
                        
                        // Backend serves normalized coordinates (0.0 to 1.0)
                        const left = box.x_min * 100;
                        const top = box.y_min * 100;
                        const width = (box.x_max - box.x_min) * 100;
                        const height = (box.y_max - box.y_min) * 100;
                        
                        const isSelected = activeShot.selected_track_id === track.track_id;

                        return (
                           <div
                              key={track.track_id}
                              onClick={() => handleOverride(activeShot.shot_id, track.track_id)}
                              className={cn(
                                "absolute border-2 transition-all cursor-pointer flex flex-col",
                                isSelected 
                                   ? "border-emerald-500 bg-emerald-500/10 shadow-[0_0_30px_rgba(16,185,129,0.3)] z-30" 
                                   : "border-zinc-500 bg-zinc-500/10 hover:border-indigo-400 hover:bg-indigo-400/20 hover:z-30 opacity-70 hover:opacity-100"
                              )}
                              style={{ left: `${left}%`, top: `${top}%`, width: `${width}%`, height: `${height}%` }}
                           >
                              <div className={cn(
                                 "absolute -top-3 left-1/2 -translate-x-1/2 px-2 py-0.5 rounded text-[10px] font-bold font-mono text-white shadow-xl flex items-center gap-1",
                                 isSelected ? "bg-emerald-500" : "bg-zinc-700"
                              )}>
                                 {isSelected && <Check className="w-3 h-3" />}
                                 ID:{track.track_id}
                              </div>
                           </div>
                        )
                     })}
                  </div>
<div className="absolute bottom-4 left-4 z-30 pointer-events-none">
                     <p className="text-white/80 font-mono text-sm mix-blend-difference">{metadata.video_width}x{metadata.video_height}</p>
                     <p className="text-white/60 text-xs mix-blend-difference">Mid-point keyframe representation</p>
                  </div>
               </div>
            </div>
         )}
      </div>
    </div>
  )
}
