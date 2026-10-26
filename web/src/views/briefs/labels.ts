// Brief status / audit labels shared by index.vue and detail.vue.
import type { Schemas } from '@/api/client'

export type BriefStatus = Schemas['BriefStatus']
export type BriefAuditAction = Schemas['BriefAuditEntry']['action']
export type TagType = 'primary' | 'success' | 'info' | 'warning' | 'danger'

export const BRIEF_STATUS_LABEL: Record<BriefStatus, string> = {
  drafting: '生成中',
  pending_review: '待复核',
  published: '已发布',
  rejected: '已驳回',
  failed: '失败',
  expired: '已过期',
}

const BRIEF_STATUS_TAG: Record<BriefStatus, TagType> = {
  drafting: 'warning',
  pending_review: 'primary',
  published: 'success',
  rejected: 'info',
  failed: 'danger',
  expired: 'info',
}

export function briefStatusLabel(status: BriefStatus): string {
  return BRIEF_STATUS_LABEL[status] ?? status
}

export function briefStatusTag(status: BriefStatus): TagType {
  return BRIEF_STATUS_TAG[status] ?? 'info'
}

export const BRIEF_AUDIT_ACTION_LABEL: Record<BriefAuditAction, string> = {
  generate: '生成',
  edit: '编辑',
  approve: '批准',
  reject: '驳回',
  fail: '失败',
}

export function briefAuditActionLabel(action: BriefAuditAction): string {
  return BRIEF_AUDIT_ACTION_LABEL[action] ?? action
}
