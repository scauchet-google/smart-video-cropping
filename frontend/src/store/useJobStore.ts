import { create } from 'zustand'

export type JobStatus = 'Pending' | 'Analyzing' | 'AwaitingAudit' | 'Rendering' | 'Completed' | 'Error'

export interface JobState {
  jobId: string | null
  status: JobStatus
  logs: string[]
  currentModule: string | null
  resultUrl: string | null
  connectToJob: (id: string) => void
  disconnect: () => void
}

let ws: WebSocket | null = null;

export const useJobStore = create<JobState>((set) => ({
  jobId: null,
  status: 'Pending',
  logs: [],
  currentModule: null,
  resultUrl: null,

  connectToJob: (id: string) => {
    if (ws) ws.close()
    
    // reset state
    set({ jobId: id, status: 'Pending', logs: [], currentModule: null, resultUrl: null })

    // Build WS URL. Fallback to localhost:8000 for local dev
    const wsUrl = `ws://localhost:8000/ws/jobs/${id}`
    ws = new WebSocket(wsUrl)

    ws.onmessage = (event) => {
      try {
        const data = JSON.parse(event.data)
        set((state) => {
           let updatedLogs = [...state.logs]
           if(data.log && data.log !== state.logs[state.logs.length - 1]) {
               updatedLogs.push(data.log)
           }
           return {
             status: data.status || state.status,
             currentModule: data.module || state.currentModule,
             logs: updatedLogs,
             resultUrl: data.result_url || state.resultUrl
           }
        })
      } catch (e) {
        console.error("Failed to parse WS message", e)
      }
    }

    ws.onclose = () => {
      console.log('WS Disconnected')
    }
  },

  disconnect: () => {
    if (ws) {
      ws.close()
      ws = null
    }
    set({ jobId: null })
  }
}))
