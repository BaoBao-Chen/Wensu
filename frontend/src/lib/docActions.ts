/** 删除确认的两步扣动状态：第一次点击「武装」，TTL 内第二次点击才真正删除 */
export interface DeleteArm {
  docId: string | null
  armedAt: number | null
}

export const DELETE_ARM_TTL = 4000

export function clearDelete(): DeleteArm {
  return { docId: null, armedAt: null }
}

export function armDelete(docId: string, now: number): DeleteArm {
  return { docId, armedAt: now }
}

/** 当前是否处于对该文档的已确认删除窗口内 */
export function canConfirmDelete(
  arm: DeleteArm,
  docId: string,
  now: number,
  ttl: number = DELETE_ARM_TTL,
): boolean {
  return (
    arm.docId === docId && arm.armedAt != null && now - arm.armedAt <= ttl
  )
}
