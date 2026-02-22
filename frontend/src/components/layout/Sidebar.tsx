import { Link, useLocation } from 'react-router-dom'
import { LayoutDashboard, PlusCircle, MonitorPlay } from 'lucide-react'
import { cn } from '@/lib/utils'

export function Sidebar() {
  const location = useLocation()
  
  const navItems = [
    { name: 'Dashboard', path: '/', icon: LayoutDashboard },
    { name: 'New Job', path: '/new', icon: PlusCircle },
  ]
  
  return (
    <aside className="w-64 bg-[#0a0a0a] border-r border-white/5 hidden md:flex flex-col shadow-[4px_0_24px_-10px_rgba(0,0,0,0.5)] z-20 relative">
      <div className="h-16 flex items-center px-6 border-b border-white/5">
        <h1 className="font-bold text-xl tracking-tight text-white flex items-center gap-2">
           <div className="w-6 h-6 rounded bg-indigo-500 overflow-hidden flex items-center justify-center">
             <span className="text-[10px] font-black text-white leading-none">9:16</span>
           </div>
           SmartCrop <span className="text-white/30 text-xs font-medium px-1 rounded-sm bg-white/5">V2</span>
        </h1>
      </div>
      
      <nav className="flex-1 py-6 px-3 space-y-1">
        {navItems.map((item) => {
          const isActive = location.pathname === item.path || (item.path !== '/' && location.pathname.startsWith(item.path))
          return (
            <Link
              key={item.path}
              to={item.path}
              className={cn(
                "flex items-center gap-3 px-3 py-2.5 rounded-lg text-sm font-medium transition-all duration-300",
                isActive 
                  ? "bg-indigo-500/10 text-indigo-400 shadow-sm" 
                  : "text-zinc-400 hover:bg-white/5 hover:text-white"
              )}
            >
              <item.icon className={cn("w-[18px] h-[18px]", isActive ? "text-indigo-400" : "opacity-70")} />
              {item.name}
              {isActive && (
                 <div className="absolute left-0 w-1 h-8 bg-indigo-500 rounded-r-auto rounded-l-none top-1/2 -translate-y-1/2 shadow-[0_0_10px_rgba(99,102,241,0.5)]" />
              )}
            </Link>
          )
        })}
      </nav>
      
      <div className="p-6">
         <div className="bg-gradient-to-br from-indigo-500/10 to-purple-500/10 border border-white/5 rounded-xl p-4 text-xs text-zinc-400">
           <MonitorPlay className="w-4 h-4 mb-2 text-indigo-400" />
           <p>GCP Render Engine <span className="text-emerald-400 ml-1">Online</span></p>
         </div>
      </div>
    </aside>
  )
}
