import { useEffect, useState, useRef } from 'react'
import { useParams, useNavigate } from 'react-router-dom'
import { Download, RefreshCw, LayoutTemplate } from 'lucide-react'

// Interfaces copying from AuditDashboard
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

export function ResultComparison() {
  const { jobId } = useParams<{ jobId: string }>()
  const navigate = useNavigate()

  const [resultUrl, setResultUrl] = useState<string | null>(null)
  const [sourceUrl, setSourceUrl] = useState<string | null>(null)
  const [metadata, setMetadata] = useState<JobMetadata | null>(null)
  const [currentTime, setCurrentTime] = useState(0)

  // References for synchronization
  const sourceRef = useRef<HTMLVideoElement>(null)
  const resultRef = useRef<HTMLVideoElement>(null)

  useEffect(() => {
    if (!jobId) return;
    
    const fetchData = async () => {
      try {
        const [statusRes, metaRes] = await Promise.all([
          fetch(`http://localhost:8000/api/v1/jobs/${jobId}`),
          fetch(`http://localhost:8000/api/v1/jobs/${jobId}/metadata`)
        ]);
        
        if (statusRes.ok) {
          const statusData = await statusRes.json();
          if (statusData.result_url) setResultUrl(statusData.result_url);
        }
        
        if (metaRes.ok) {
          const metaData = await metaRes.json();
          if (metaData.video_url) setSourceUrl(metaData.video_url);
          setMetadata(metaData);
        }
      } catch (e) {
        console.error("Failed to fetch job data", e)
      }
    };
    
    fetchData();
  }, [jobId]);

  // Synchronize playback
  const handleSourcePlay = () => { if (resultRef.current) resultRef.current.play() }
  const handleSourcePause = () => { if (resultRef.current) resultRef.current.pause() }
  const handleSourceSeek = (e: any) => { if (resultRef.current) resultRef.current.currentTime = e.target.currentTime }

  // Virtual Camera Logic
  let cropWidthPct = 31.6; // fallback 9:16 ratio on 16:9 screen
  let boxLeftPct = 34.2; // center 

  if (metadata) {
    const activeShot = metadata.shots.find(s => currentTime >= s.start_time && currentTime <= s.end_time);
    
    if (activeShot && activeShot.selected_track_id !== null) {
      const track = activeShot.available_tracks.find(t => t.track_id === activeShot.selected_track_id);
      if (track && track.frames.length > 0) {
        // Find closest frame
        const box = track.frames.reduce((prev, curr) => 
          (Math.abs(curr.time_offset - currentTime) < Math.abs(prev.time_offset - currentTime) ? curr : prev)
        );

        if (Math.abs(box.time_offset - currentTime) <= 0.5) {
          const cropRatio = 9/16;
          const videoRatio = metadata.video_width / metadata.video_height;
          // Crop width relative to full width:
          // W_crop = H * (9/16). Normalized: (1.0 * 9/16) / Ratio
          cropWidthPct = (cropRatio / videoRatio) * 100;

          const center_x = (box.x_min + box.x_max) / 2.0;

          // Clamp left position
          let candidateLeft = (center_x * 100) - (cropWidthPct / 2);
          if (candidateLeft < 0) candidateLeft = 0;
          if (candidateLeft + cropWidthPct > 100) candidateLeft = 100 - cropWidthPct;
          
          boxLeftPct = candidateLeft;
        }
      }
    }
  }

  return (
    <div className="max-w-[1400px] mx-auto py-4 h-full flex flex-col animate-in fade-in duration-500">
      <div className="flex justify-between items-end mb-8 shrink-0">
        <div>
           <div className="flex items-center gap-3 mb-1">
             <div className="w-8 h-8 rounded-lg bg-indigo-500/20 flex items-center justify-center">
                <LayoutTemplate className="w-4 h-4 text-indigo-400" />
             </div>
             <h1 className="text-2xl font-bold tracking-tight text-white">Final Output Review</h1>
           </div>
           <p className="text-zinc-400 text-sm">Compare the "Content-Aware" 9:16 crop with the original 16:9 source. (Job: {jobId})</p>
        </div>
        
        <div className="flex items-center gap-3">
           <button 
             onClick={() => navigate(`/new`)}
             className="px-4 py-2.5 rounded-lg font-medium text-zinc-300 bg-white/5 hover:bg-white/10 transition-all flex items-center gap-2 text-sm"
           >
             <RefreshCw className="w-4 h-4" /> Start New Job
           </button>
           <button className="flex items-center gap-2 px-6 py-2.5 rounded-lg font-semibold text-white bg-indigo-600 hover:bg-indigo-500 transition-all shadow-lg shadow-indigo-500/25">
             <Download className="w-4 h-4" /> Download 9:16 MP4
           </button>
        </div>
      </div>

      <div className="flex-1 grid grid-cols-1 lg:grid-cols-2 gap-8 min-h-0">
         {/* Original Video with Preview Box */}
         <div className="bg-[#111] border border-white/5 rounded-2xl p-6 flex flex-col">
            <h3 className="text-sm font-semibold text-zinc-400 mb-4 uppercase tracking-wider">Source (16:9) & Virtual Camera</h3>
            <div className="relative w-full aspect-video bg-black rounded-xl overflow-hidden shadow-2xl ring-1 ring-white/5 flex items-center justify-center group">
               {sourceUrl ? (
                 <video 
                    ref={sourceRef}
                    src={sourceUrl} 
                    className="w-full h-full object-cover opacity-60 mix-blend-screen grayscale" 
                    autoPlay muted loop playsInline 
                    onTimeUpdate={(e) => setCurrentTime(e.currentTarget.currentTime)}
                    onPlay={handleSourcePlay}
                    onPause={handleSourcePause}
                    onSeeked={handleSourceSeek}
                 />
               ) : (
                 <img src="https://images.unsplash.com/photo-1542204165-65bf26472b9b?q=80&w=1920&h=1080&auto=format&fit=crop" alt="Source" className="w-full h-full object-cover opacity-60 mix-blend-screen grayscale" />
               )}
               
               {/* Dynamic sliding box representing the virtual camera viewport (9:16 aspect ratio box) */}
               <div 
                  className="absolute top-0 bottom-0 border-2 border-indigo-400 bg-indigo-500/10 shadow-[0_0_20px_rgba(99,102,241,0.2)] shadow-[inset_0_0_20px_rgba(99,102,241,0.1)] z-10 transition-all duration-100 ease-linear"
                  style={{ left: `${boxLeftPct}%`, width: `${cropWidthPct}%` }}
               ></div>
            </div>
         </div>

         {/* Final Output */}
         <div className="bg-[#0a0a0a] border border-white/5 rounded-2xl p-6 flex flex-col items-center">
            <h3 className="text-sm font-semibold text-zinc-400 mb-4 uppercase tracking-wider w-full text-left">Final Crop (9:16)</h3>
            <div className="relative h-full max-h-[600px] aspect-[9/16] bg-black rounded-xl overflow-hidden shadow-2xl ring-1 ring-white/10 flex items-center justify-center group">
               {/* Crop from the center of the mock image to simulate the perspective */}
               {resultUrl ? (
                 <video ref={resultRef} src={resultUrl} className="w-full h-full object-cover" autoPlay muted controls loop playsInline />
               ) : (
                 <img src="https://images.unsplash.com/photo-1542204165-65bf26472b9b?q=80&w=1920&h=1080&auto=format&fit=crop" style={{objectPosition: '30% 50%'}} alt="Result" className="w-full h-full object-cover" />
               )}
            </div>
         </div>
      </div>
    </div>
  )
}
