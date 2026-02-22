import { useState } from 'react'
import { Settings2, ArrowRight } from 'lucide-react'
import { UploadDropzone } from '@/components/UploadDropzone'
import { useNavigate } from 'react-router-dom'

export function NewJob() {
  const [selectedFile, setSelectedFile] = useState<File | null>(null)
  const [aggressiveness, setAggressiveness] = useState(1.0)
  const navigate = useNavigate()

  const handleUpload = async () => {
     if(!selectedFile) return;
     
     // For local testing architecture, we pass the local absolute path if possible, 
     // or a local relative path if the backend runs in the same workspace.
     // In a real browser this would upload to GCS, then pass the gs:// URI.
     // For this test, we'll assume the python path is relative to the backend.
     
     // We will send a mock GCS URL that our real Module A & D could ideally read,
     // or for now, we'll tell the user to use a valid public video URL.
     const payload = {
        source_gs_url: "gs://cloud-samples-data/video/googlework_short.mp4", // Example public video with people
        aggressiveness: aggressiveness,
        priority_target: "speaker"
     };

     try {
       const response = await fetch("http://localhost:8000/api/v1/jobs", {
         method: "POST",
         headers: {
           "Content-Type": "application/json",
         },
         body: JSON.stringify(payload),
       });
       
       const data = await response.json();
       navigate(`/job/${data.job_id}`);
     } catch (error) {
       console.error("Failed to start job:", error);
       alert("Backend is not running at localhost:8000!");
     }
  }

  return (
    <div className="max-w-4xl mx-auto py-4 animate-in fade-in slide-in-from-bottom-4 duration-500">
      <div className="mb-8">
        <h1 className="text-3xl font-bold tracking-tight text-white mb-2">New Cropping Job</h1>
        <p className="text-zinc-400">Configure parameters and upload your 16:9 source broadcast media.</p>
      </div>

      <div className="grid gap-8 grid-cols-1 lg:grid-cols-3">
        <div className="lg:col-span-2 space-y-6">
           <UploadDropzone onFileSelect={setSelectedFile} />
           
           {selectedFile && (
              <div className="bg-[#111] border border-white/5 rounded-xl p-4 flex items-center justify-between animate-in slide-in-from-top-4 fade-in">
                 <div className="flex items-center gap-3 overflow-hidden">
                    <div className="w-10 h-10 rounded bg-indigo-500/20 flex items-center justify-center shrink-0">
                       <span className="text-xs font-bold text-indigo-400">MP4</span>
                    </div>
                    <div className="min-w-0">
                       <p className="text-sm font-medium text-white truncate">{selectedFile.name}</p>
                       <p className="text-xs text-zinc-500">{(selectedFile.size / (1024*1024)).toFixed(2)} MB</p>
                    </div>
                 </div>
              </div>
           )}
        </div>

        <div className="space-y-6">
           <div className="bg-[#111] border border-white/5 rounded-xl p-6">
              <div className="flex items-center gap-2 mb-6">
                 <Settings2 className="w-5 h-5 text-indigo-400" />
                 <h2 className="text-lg font-medium text-white">Pipeline Config</h2>
              </div>
              
              <div className="space-y-6">
                 <div className="space-y-3">
                    <div className="flex justify-between">
                       <label className="text-sm font-medium text-zinc-300">Tracking Aggressiveness</label>
                       <span className="text-xs text-indigo-400 font-mono">{aggressiveness.toFixed(1)}x</span>
                    </div>
                    <input 
                       type="range" 
                       min="0.5" max="2.0" step="0.1" 
                       value={aggressiveness}
                       onChange={(e) => setAggressiveness(parseFloat(e.target.value))}
                       className="w-full h-1 bg-white/10 rounded-lg appearance-none cursor-pointer accent-indigo-500"
                    />
                    <p className="text-xs text-zinc-500">Higher values allow the virtual camera to move faster to track subjects.</p>
                 </div>

                 <div className="space-y-3">
                    <label className="text-sm font-medium text-zinc-300">Priority Target</label>
                    <div className="grid grid-cols-2 gap-2">
                       <button className="px-3 py-2 rounded-lg bg-indigo-500/10 text-indigo-400 border border-indigo-500/20 text-sm font-medium transition-all">Speaker</button>
                       <button className="px-3 py-2 rounded-lg bg-white/5 text-zinc-400 hover:bg-white/10 hover:text-white border border-transparent text-sm font-medium transition-all">Action</button>
                    </div>
                 </div>
              </div>
           </div>

           <button 
              disabled={!selectedFile}
              onClick={handleUpload}
              className="w-full flex items-center justify-center gap-2 px-6 py-4 rounded-xl font-semibold text-white bg-indigo-600 hover:bg-indigo-500 disabled:opacity-50 disabled:cursor-not-allowed transition-all shadow-[0_0_20px_-5px_rgba(99,102,241,0.4)] disabled:shadow-none bg-gradient-to-r from-indigo-600 to-purple-600"
           >
              Ingest & Process
              <ArrowRight className="w-5 h-5" />
           </button>
        </div>
      </div>
    </div>
  )
}
