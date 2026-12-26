export interface UserIdentity {
  displayName: string
  spaceLabel: string
  avatarText: string
}

/** M-052：用户署名/空间标签支持环境变量覆盖，默认保持毕设个人空间文案，避免硬编码不可配 */
export function resolveUserIdentity(env?: Record<string, unknown>): UserIdentity {
  const nameRaw = env?.VITE_USER_DISPLAY_NAME
  const labelRaw = env?.VITE_USER_SPACE_LABEL
  const displayName = (typeof nameRaw === 'string' ? nameRaw.trim() : '') || '李'
  const spaceLabel = (typeof labelRaw === 'string' ? labelRaw.trim() : '') || '本科生 · 毕设空间'
  return { displayName, spaceLabel, avatarText: displayName.slice(0, 1) }
}
