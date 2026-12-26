import { describe, expect, it } from 'vitest'
import { resolveUserIdentity } from './userIdentity'

describe('M-052 用户身份可配置', () => {
  it('未配置环境变量时使用默认署名与空间标签', () => {
    expect(resolveUserIdentity({})).toEqual({
      displayName: '李',
      spaceLabel: '本科生 · 毕设空间',
      avatarText: '李',
    })
  })

  it('配置 VITE_USER_DISPLAY_NAME / VITE_USER_SPACE_LABEL 后显示自定义值并去首尾空白', () => {
    const id = resolveUserIdentity({
      VITE_USER_DISPLAY_NAME: '  张同学  ',
      VITE_USER_SPACE_LABEL: '硕士 · 课题组空间',
    })
    expect(id.displayName).toBe('张同学')
    expect(id.spaceLabel).toBe('硕士 · 课题组空间')
    expect(id.avatarText).toBe('张')
  })

  it('空白字符串环境变量回退默认值', () => {
    expect(resolveUserIdentity({ VITE_USER_DISPLAY_NAME: '   ' }).displayName).toBe('李')
  })
})
