import { Outlet } from 'react-router-dom'
import { Sidebar } from './Sidebar'
import { Topbar } from './Topbar'
import { ExportDialog } from './ExportDialog'
import { CommandPalette } from './CommandPalette'
import { ToastHost } from './ui/Toast'

/** 全屏骨架：左侧栏 + 顶栏 + 路由出口；不出现页面级滚动条 */
export function AppShell() {
  return (
    <div className="app">
      <Sidebar />
      <div className="main">
        <Topbar />
        <Outlet />
      </div>
      <ExportDialog />
      <CommandPalette />
      <ToastHost />
    </div>
  )
}
