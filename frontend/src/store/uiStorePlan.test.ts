import { beforeEach, describe, expect, it, vi } from 'vitest'

function makeSessionStorageMock() {
  const m = new Map<string, string>()
  return {
    getItem: (k: string) => (m.has(k) ? m.get(k)! : null),
    setItem: (k: string, v: string) => void m.set(k, String(v)),
    removeItem: (k: string) => void m.delete(k),
    clear: () => m.clear(),
    _dump: m,
  }
}

async function loadStore(mock = makeSessionStorageMock()) {
  vi.resetModules()
  const win: Record<string, unknown> = { sessionStorage: mock }
  vi.stubGlobal('window', win)
  const mod = await import('./uiStore')
  return { mod, mock }
}

describe('修改计划 ORG 共享 store 回归', () => {
  beforeEach(() => {
    vi.unstubAllGlobals()
  })

  it('M-048: addToCompare 去重且严格限制 4 篇上限，setCompareDocIds 同样截断去重', async () => {
    const { mod } = await loadStore()
    const s = mod.useUiStore.getState()
    ;['a', 'b', 'c', 'd', 'e', 'f'].forEach((id) => s.addToCompare(id))
    expect(mod.useUiStore.getState().compareDocIds).toEqual(['a', 'b', 'c', 'd'])
    s.addToCompare('a')
    expect(mod.useUiStore.getState().compareDocIds).toEqual(['a', 'b', 'c', 'd'])
    s.setCompareDocIds(['x', 'x', 'y', 'z', 'w', 'q'])
    expect(mod.useUiStore.getState().compareDocIds).toEqual(['x', 'y', 'z', 'w'])
  })

  it('M-030: exportPrefill 写入 sessionStorage 并在刷新（模块重载）后恢复，清空时同步移除', async () => {
    const first = await loadStore()
    first.mod.useUiStore.getState().setExportPrefill({ scope: 'selected', ids: ['conv_1', 'conv_2'] })
    expect(first.mock._dump.get('wensu_export_prefill')).toContain('conv_1')

    const second = await loadStore(first.mock)
    expect(second.mod.useUiStore.getState().exportPrefill).toEqual({ scope: 'selected', ids: ['conv_1', 'conv_2'] })
    second.mod.useUiStore.getState().setExportPrefill(null)
    expect(first.mock.getItem('wensu_export_prefill')).toBeNull()

    const third = await loadStore(first.mock)
    expect(third.mod.useUiStore.getState().exportPrefill).toBeNull()
  })
})
