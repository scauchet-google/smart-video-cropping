import { CheckCircle2, CircleDashed, Loader2 } from 'lucide-react'
import { cn } from '@/lib/utils'
import type { JobStatus } from '@/store/useJobStore'

const PIPELINE_STEPS = [
  { id: 'Module A (The Eyes)', title: 'The Eyes', description: 'Temporal Segmentation & Indexing' },
  { id: 'Module B (The Brain)', title: 'The Brain', description: 'Gemini 3.0 Analysis' },
  { id: 'Module C (The Touch)', title: 'The Touch', description: 'One Euro Filter & Clamping' },
  { id: 'Module D (The Hands)', title: 'The Hands', description: 'FFmpeg Rendering' },
]

export function PipelineStepper({ 
  currentModule, 
  status 
}: { 
  currentModule: string | null, 
  status: JobStatus 
}) {
  const isCompleted = status === 'Completed'
  const isAwaitingAudit = status === 'AwaitingAudit'

  let activeIndex = -1;
  if(isCompleted) activeIndex = 4;
  else if (currentModule) {
    activeIndex = PIPELINE_STEPS.findIndex(s => s.id === currentModule)
  }

  // If we are awaiting audit, we are between C and D
  if(isAwaitingAudit) activeIndex = 3;

  return (
    <div className="relative">
      <div className="absolute top-5 left-6 bottom-5 w-px bg-white/10" />
      
      <div className="space-y-8 relative">
        {PIPELINE_STEPS.map((step, index) => {
          const isActive = activeIndex === index
          const isDone = activeIndex > index || isCompleted || (isAwaitingAudit && index < 3)
          const isPending = activeIndex < index && !isCompleted && !isAwaitingAudit

          return (
            <div key={step.id} className={cn("flex gap-6 relative", isPending && "opacity-50")}>
              <div className="relative z-10 shrink-0 mt-1">
                {isDone ? (
                  <div className="w-8 h-8 rounded-full bg-emerald-500/20 text-emerald-400 flex items-center justify-center border border-emerald-500/30">
                    <CheckCircle2 className="w-5 h-5" />
                  </div>
                ) : isActive ? (
                  <div className="w-8 h-8 rounded-full bg-indigo-500/20 text-indigo-400 flex items-center justify-center border border-indigo-500/50 shadow-[0_0_15px_rgba(99,102,241,0.5)]">
                    <Loader2 className="w-5 h-5 animate-spin" />
                  </div>
                ) : (
                  <div className="w-8 h-8 rounded-full bg-white/5 text-zinc-500 flex items-center justify-center border border-white/10">
                    <CircleDashed className="w-5 h-5" />
                  </div>
                )}
              </div>
              
              <div className="flex-1 pb-2">
                <h4 className={cn("text-base font-semibold", isActive ? "text-indigo-400" : isDone ? "text-emerald-400" : "text-white")}>
                  {step.title}
                </h4>
                <p className="text-sm text-zinc-400 mt-1">{step.description}</p>
                
                {/* Visualizer for active step */}
                {isActive && (
                   <div className="mt-4 h-12 rounded bg-[#0a0a0a] border border-white/5 flex items-center overflow-hidden">
                      {/* Fake waveform / progress animation to look premium */}
                      <div className="w-full h-full flex items-end gap-[1px] opacity-50 px-2 py-1">
                        {Array.from({length: 40}).map((_, i) => (
                           <div 
                             key={i} 
                             className="w-full bg-indigo-500 rounded-t-sm animate-pulse" 
                             style={{
                                height: `${Math.max(10, Math.random() * 100)}%`,
                                animationDelay: `${i * 0.05}s`,
                                animationDuration: `${0.5 + Math.random()}s`
                             }}
                           />
                        ))}
                      </div>
                   </div>
                )}
              </div>
            </div>
          )
        })}
      </div>
    </div>
  )
}
