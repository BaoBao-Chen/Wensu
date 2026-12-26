import { useToastStore } from '@/store/toastStore'

/**
 * 全局轻提示容器：挂在 AppShell 顶层，右下角堆叠，自动消失可点掉。
 *
 * Q-06 / 环境提示③：容器必须**常驻**渲染。
 * 之前 `items.length === 0 → return null` 会让整个 live region 从 DOM 里消失，
 * 无障碍树里就既查不到 `.toast-host`、也收不到 aria-live 播报，验收时"提示没反应"
 * 有一半是这一步造成的。现在空态也保留容器（只是没有子节点）。
 */
export function ToastHost() {
  const items = useToastStore((s) => s.items)
  const dismiss = useToastStore((s) => s.dismiss)

  return (
    <div
      className="toast-host"
      data-toast-count={items.length}
      role="status"
      aria-live="polite"
      aria-atomic="false"
      aria-label="操作提示"
    >
      {items.map((t) => (
        <button
          key={t.id}
          type="button"
          className={`toast toast-${t.kind}`}
          onClick={() => dismiss(t.id)}
          title="点击关闭"
          aria-label={`${t.text}（点击关闭）`}
        >
          {t.text}
        </button>
      ))}
    </div>
  )
}