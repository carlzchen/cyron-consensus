<script setup lang="ts">
// Brief detail: markdown rendering, review (approve / edit-approve / reject),
// number-mismatch highlighting, audit timeline and markdown export.
import { computed, onMounted, ref, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { api, ApiError, type Schemas } from '@/api/client'
import { dt, errorMessage } from '@/components/shared/format'
import BriefMarkdown from './BriefMarkdown.vue'
import {
  briefAuditActionLabel,
  briefStatusLabel,
  briefStatusTag,
} from './labels'

const props = defineProps<{ id: string }>()

const brief = ref<Schemas['BriefDetail'] | null>(null)
const audit = ref<Schemas['BriefAuditEntry'][]>([])
const loading = ref(false)
const loadError = ref('')
const actionError = ref('')
const numberErrors = ref<string[]>([])
const editing = ref(false)
const editText = ref('')
const comment = ref('')
const submitting = ref<'approve' | 'edit_approve' | 'reject' | null>(null)
const exporting = ref(false)

// Only owners / pm / admin can fetch a pending brief (contract getBrief), so the
// detail page can safely offer the review actions whenever it is pending.
const canReview = computed(() => brief.value?.status === 'pending_review')
const isPublished = computed(() => brief.value?.status === 'published')
const displayMd = computed(() => {
  if (editing.value) return editText.value
  const b = brief.value
  if (!b) return ''
  return b.status === 'published' ? (b.final_md ?? b.draft_md ?? '') : (b.draft_md ?? b.final_md ?? '')
})
const verificationWarning = computed(() => {
  const v = brief.value?.verification
  if (!v || v.ok) return ''
  const parts: string[] = []
  if (v.unverified_numbers.length) parts.push(`未验证数字：${v.unverified_numbers.join('、')}`)
  if (v.bad_citations.length) parts.push(`无效引用：${v.bad_citations.join('、')}`)
  return parts.join('；') || '引用校验未通过'
})

async function load() {
  loading.value = true
  loadError.value = ''
  actionError.value = ''
  try {
    const [detail, entries] = await Promise.all([
      api.get<Schemas['BriefDetail']>(`/briefs/${props.id}`),
      api
        .get<Schemas['BriefAuditEntry'][]>(`/briefs/${props.id}/audit`)
        .catch(() => [] as Schemas['BriefAuditEntry'][]),
    ])
    brief.value = detail
    audit.value = entries
    editText.value = detail.draft_md ?? detail.final_md ?? ''
  } catch (e) {
    loadError.value = errorMessage(e)
  } finally {
    loading.value = false
  }
}

async function loadAudit() {
  if (!brief.value) return
  try {
    audit.value = await api.get<Schemas['BriefAuditEntry'][]>(`/briefs/${brief.value.id}/audit`)
  } catch {
    // Keep the timeline we already have; the review itself succeeded.
  }
}

function startEdit() {
  editing.value = true
  actionError.value = ''
  numberErrors.value = []
  editText.value = brief.value?.draft_md ?? brief.value?.final_md ?? ''
}

function cancelEdit() {
  editing.value = false
  numberErrors.value = []
}

async function submitReview(action: 'approve' | 'edit_approve' | 'reject') {
  if (!brief.value) return
  actionError.value = ''
  if (action !== 'edit_approve') numberErrors.value = []
  submitting.value = action
  try {
    const body: Schemas['BriefReview'] = { action }
    if (comment.value) body.comment = comment.value
    if (action === 'edit_approve') body.final_md = editText.value
    const updated = await api.post<Schemas['BriefDetail']>(
      `/briefs/${brief.value.id}/review`,
      body,
    )
    brief.value = updated
    editing.value = false
    numberErrors.value = []
    ElMessage.success(action === 'reject' ? '晨报已驳回' : '晨报已批准发布')
    await loadAudit()
  } catch (e) {
    if (e instanceof ApiError && e.code === 'BRIEF_NUMBER_MISMATCH') {
      const raw = e.details?.numbers
      const numbers = Array.isArray(raw) ? raw.map((n) => String(n)) : []
      numberErrors.value = numbers
      actionError.value = numbers.length
        ? `数字校验失败：${numbers.join('、')} 未出现在晨报事件数据中，请修正后重新提交`
        : '数字校验失败：提交内容包含未验证的数字，请修正后重新提交'
    } else if (e instanceof ApiError && e.code === 'BRIEF_NOT_PENDING') {
      actionError.value = '该晨报已不在待复核状态，请刷新页面'
    } else {
      actionError.value = errorMessage(e)
    }
    ElMessage.error(actionError.value)
  } finally {
    submitting.value = null
  }
}

async function exportMd() {
  if (!brief.value) return
  exporting.value = true
  actionError.value = ''
  try {
    const text = await api.text(`/briefs/${brief.value.id}/export.md`)
    const blob = new Blob([text], { type: 'text/markdown;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = url
    link.download = `brief-${brief.value.id}.md`
    document.body.appendChild(link)
    link.click()
    link.remove()
    URL.revokeObjectURL(url)
  } catch (e) {
    actionError.value = errorMessage(e)
    ElMessage.error(actionError.value)
  } finally {
    exporting.value = false
  }
}

watch(() => props.id, load)
onMounted(load)
</script>

<template>
  <div v-loading="loading" class="brief-detail">
    <el-alert
      v-if="loadError"
      class="load-error"
      type="error"
      :title="loadError"
      :closable="false"
      show-icon
    />

    <template v-if="brief">
      <header class="detail-header">
        <h2>晨报 #{{ brief.id }}</h2>
        <el-tag :type="briefStatusTag(brief.status)">{{ briefStatusLabel(brief.status) }}</el-tag>
        <el-tag v-if="isPublished" type="info" class="readonly-tag">只读</el-tag>
        <el-tag v-if="brief.used_fallback" type="warning">降级生成</el-tag>
        <span class="meta">作者：{{ brief.username }}</span>
        <span class="meta">生成：{{ dt(brief.created_at) }}</span>
        <span class="meta">
          时间窗：{{ dt(brief.window_start) }} ~ {{ dt(brief.window_end) }}
        </span>
        <span v-if="brief.reviewer_username" class="meta">
          复核：{{ brief.reviewer_username }}（{{ dt(brief.reviewed_at) }}）
        </span>
        <el-button
          v-if="isPublished"
          class="export-btn"
          :loading="exporting"
          @click="exportMd"
        >
          导出 Markdown
        </el-button>
      </header>

      <el-alert
        v-if="brief.error"
        class="brief-error"
        type="error"
        :title="brief.error"
        :closable="false"
        show-icon
      />
      <el-alert
        v-if="verificationWarning"
        class="verification-warning"
        type="warning"
        title="引用校验未通过"
        :description="verificationWarning"
        :closable="false"
        show-icon
      />
      <el-alert
        v-if="actionError"
        class="action-error"
        type="error"
        :title="actionError"
        :closable="false"
        show-icon
      />

      <section v-if="canReview" class="review-panel">
        <el-input
          v-model="comment"
          class="review-comment"
          placeholder="复核意见（可选）"
          maxlength="1000"
        />
        <div class="review-actions">
          <el-button
            type="success"
            :loading="submitting === 'approve'"
            @click="submitReview('approve')"
          >
            批准
          </el-button>
          <el-button type="primary" :disabled="editing" @click="startEdit">
            编辑后批准
          </el-button>
          <el-button
            type="danger"
            :loading="submitting === 'reject'"
            @click="submitReview('reject')"
          >
            驳回
          </el-button>
        </div>

        <div v-if="editing" class="editor-panel">
          <el-input
            v-model="editText"
            class="brief-editor"
            type="textarea"
            :rows="18"
            maxlength="50000"
          />
          <div v-if="numberErrors.length" class="number-errors">
            <span class="number-errors-label">存在问题的数字：</span>
            <mark v-for="n in numberErrors" :key="n" class="bad-number">{{ n }}</mark>
          </div>
          <div class="editor-actions">
            <el-button @click="cancelEdit">取消</el-button>
            <el-button
              type="primary"
              :loading="submitting === 'edit_approve'"
              @click="submitReview('edit_approve')"
            >
              提交
            </el-button>
          </div>
        </div>
      </section>

      <section class="brief-content">
        <BriefMarkdown :markdown="displayMd" :events="brief.events" />
      </section>

      <section class="audit-panel">
        <h3>审计记录</h3>
        <el-timeline v-if="audit.length">
          <el-timeline-item
            v-for="entry in audit"
            :key="entry.id"
            :timestamp="dt(entry.occurred_at)"
          >
            <strong class="audit-action">{{ briefAuditActionLabel(entry.action) }}</strong>
            <span class="audit-actor">{{ entry.actor_username ?? '系统' }}</span>
            <span v-if="entry.comment" class="audit-comment">{{ entry.comment }}</span>
          </el-timeline-item>
        </el-timeline>
        <p v-else class="audit-empty">暂无审计记录</p>
      </section>
    </template>
  </div>
</template>

<style scoped>
.brief-detail {
  min-height: 200px;
}
.detail-header {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
  margin-bottom: 12px;
}
.detail-header h2 {
  margin: 0;
}
.meta {
  color: #6b7280;
  font-size: 13px;
}
.export-btn {
  margin-left: auto;
}
.load-error,
.brief-error,
.verification-warning,
.action-error {
  margin-bottom: 12px;
}
.review-panel {
  margin: 16px 0;
  padding: 16px;
  border: 1px solid #e5e7eb;
  border-radius: 6px;
  background: #fff;
}
.review-comment {
  margin-bottom: 12px;
}
.review-actions {
  display: flex;
  gap: 8px;
}
.editor-panel {
  margin-top: 16px;
}
.number-errors {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 12px;
  color: #b91c1c;
}
.bad-number {
  padding: 0 4px;
  background: #fee2e2;
  color: #b91c1c;
  font-weight: 600;
}
.editor-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 12px;
}
.brief-content {
  padding: 16px 20px;
  border: 1px solid #e5e7eb;
  border-radius: 6px;
  background: #fff;
}
.audit-panel {
  margin-top: 20px;
  padding: 16px 20px;
  border: 1px solid #e5e7eb;
  border-radius: 6px;
  background: #fff;
}
.audit-action {
  margin-right: 8px;
}
.audit-actor {
  margin-right: 8px;
  color: #6b7280;
}
.audit-comment {
  color: #374151;
}
.audit-empty {
  color: #9ca3af;
}
</style>
