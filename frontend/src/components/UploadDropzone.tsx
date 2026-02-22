import { useState, useCallback } from 'react'
import { UploadCloud, FileVideo } from 'lucide-react'
import { cn } from '@/lib/utils'

export function UploadDropzone({ onFileSelect }: { onFileSelect: (file: File) => void }) {
  const [isDragging, setIsDragging] = useState(false)

  const handleDrag = useCallback((e: React.DragEvent) => {
    e.preventDefault()
    e.stopPropagation()
    if (e.type === 'dragenter' || e.type === 'dragover') {
      setIsDragging(true)
    } else if (e.type === 'dragleave') {
      setIsDragging(false)
    }
  }, [])

  const handleDrop = useCallback((e: React.DragEvent) => {
    e.preventDefault()
    e.stopPropagation()
    setIsDragging(false)
    if (e.dataTransfer.files && e.dataTransfer.files.length > 0) {
      onFileSelect(e.dataTransfer.files[0])
    }
  }, [onFileSelect])

  return (
    <div
      onDragEnter={handleDrag}
      onDragLeave={handleDrag}
      onDragOver={handleDrag}
      onDrop={handleDrop}
      className={cn(
        "relative rounded-xl border-2 border-dashed transition-all duration-300 ease-in-out cursor-pointer overflow-hidden",
        isDragging 
          ? "border-indigo-500 bg-indigo-500/5 shadow-[0_0_40px_-10px_rgba(99,102,241,0.3)]" 
          : "border-white/10 hover:border-white/20 hover:bg-white/[0.02]"
      )}
    >
      <div className="absolute inset-0 pointer-events-none bg-gradient-to-br from-indigo-500/5 to-purple-500/5 opacity-50" />
      <div className="p-12 md:p-16 flex flex-col items-center justify-center text-center relative z-10">
        <div className={cn(
           "w-20 h-20 rounded-full flex items-center justify-center mb-6 transition-all duration-500 transform",
           isDragging ? "bg-indigo-500 text-white scale-110 shadow-lg shadow-indigo-500/20" : "bg-white/5 text-zinc-400"
        )}>
          {isDragging ? <FileVideo className="w-10 h-10 animate-pulse" /> : <UploadCloud className="w-10 h-10" />}
        </div>
        
        <h3 className="text-xl font-semibold text-white mb-2 tracking-tight">
           {isDragging ? "Drop video to start" : "Upload source video"}
        </h3>
        <p className="text-zinc-400 text-sm max-w-sm mb-8">
          Drag and drop your 16:9 MP4 or MOV broadcast file here, or click to browse your computer.
        </p>
        
        <label className="relative">
          <span className="inline-flex items-center justify-center px-6 py-2.5 text-sm font-medium text-white transition-colors bg-indigo-600 rounded-lg hover:bg-indigo-700 cursor-pointer shadow-lg shadow-indigo-500/25">
            Select File
          </span>
          <input 
            type="file" 
            className="hidden" 
            accept="video/mp4,video/quicktime" 
            onChange={(e) => {
               if(e.target.files?.length) onFileSelect(e.target.files[0])
            }}
          />
        </label>
      </div>
    </div>
  )
}
