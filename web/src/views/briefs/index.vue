<script setup lang="ts">
// Brief list: my briefs / team published / (pm) pending review; generate + 409 handling.
import { computed, onMounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { ElMessage } from 'element-plus'
import { api, ApiError, type Schemas } from '@/api/client'
import { useAuth } from '@/stores/auth'
import { dt, errorMessage } from '@/components/shared/format'
import {
  BRIEF_STATUS_LABEL,
  briefStatusLabel,
  briefStatusTag,
  type BriefStatus,
} from './labels'

type Scope = 'me' | 'team' | 'review'

const auth = useAuth()
const router = useRouter()

const scope = ref<Scope>('me')
const status = ref<BriefStatus | ''>('')
const items = ref<Schemas['BriefSummary'][]>([])
const total = ref(0)
const page = ref(1)
const size = ref(20)
const loading = ref(false)
const generating = ref(false)
const loadError = ref('')
const notice = ref('')

const showReviewTab = computed(() => auth.isPm)
const statusOptions = Object.entries(BRIEF_STATUS_LABEL).map(([value, label]) => ({
  value: value as BriefStatus,
  label,
}))

async function load() {
  loading.value = true
  loadError.value = ''
  try {
    const result = await api.get<Schemas['BriefPage']>('/briefs', {
      scope: scope.value,
      status: status.value || undefined,
      page: page.value,
      size: size.value,
    })
    items.value = result.items
    total.value = result.total
    page.value = result.page
  } catch (e) {
    loadError.value = errorMessage(e)
  } finally {
    loading.value = false
  }
}

function onScopeChange() {
  page.value = 1
  void load()
}

function onStatusChange() {
  page.value = 1
  void load()
}

function onPageChange(next: number) {
  page.value = next
  void load()
}

async function generate() {
  generating.value = true
  notice.value = ''
  loadError.value = ''
  try {
    const created = await api.post<Schemas['BriefSummary']>('/briefs')
    await router.push({ name: 'brief', params: { id: String(created.id) } })
  } catch (e) {
    if (e instanceof ApiError && e.code === 'BRIEF_IN_PROGRESS') {
      notice.value = '已有进行中的晨报，请等待当前晨报生成完成后再试'
    } else {
      notice.value = errorMessage(e)
    }
    ElMessage.error(notice.value)
  } finally {
    generating.value = false
  }
}

function openBrief(row: Schemas['BriefSummary']) {
  void router.push({ name: 'brief', params: { id: String(row.id) } })
}

onMounted(load)
</script>

<template>
  <div class="briefs-page">
    <div class="toolbar">
      <el-button type="primary" :loading="generating" class="generate-btn" @click="generate">
        生成晨报
      </el-button>
      <el-select
        v-model="status"
        class="status-filter"
        placeholder="全部状态"
        clearable
        @change="onStatusChange"
      >
        <el-option
          v-for="option in statusOptions"
          :key="option.value"
          :label="option.label"
          :value="option.value"
        />
      </el-select>
    </div>

    <el-alert
      v-if="notice"
      class="brief-notice"
      type="warning"
      :title="notice"
      :closable="false"
      show-icon
    />
    <el-alert
      v-if="loadError"
      class="load-error"
      type="error"
      :title="loadError"
      :closable="false"
      show-icon
    />

    <el-tabs v-model="scope" class="scope-tabs" @tab-change="onScopeChange">
      <el-tab-pane label="我的" name="me" />
      <el-tab-pane label="团队已发布" name="team" />
      <el-tab-pane v-if="showReviewTab" label="待我复核" name="review" />
    </el-tabs>

    <el-table
      v-loading="loading"
      :data="items"
      class="brief-table"
      empty-text="暂无晨报"
      @row-click="openBrief"
    >
      <el-table-column prop="id" label="#" width="80" />
      <el-table-column prop="username" label="用户" width="120" />
      <el-table-column label="状态" width="110">
        <template #default="{ row }">
          <el-tag :type="briefStatusTag(row.status)">{{ briefStatusLabel(row.status) }}</el-tag>
        </template>
      </el-table-column>
      <el-table-column label="时间窗" min-width="320">
        <template #default="{ row }">{{ dt(row.window_start) }} ~ {{ dt(row.window_end) }}</template>
      </el-table-column>
      <el-table-column label="生成时间" width="180">
        <template #default="{ row }">{{ dt(row.created_at) }}</template>
      </el-table-column>
      <el-table-column label="复核人" width="120">
        <template #default="{ row }">{{ row.reviewer_username ?? '—' }}</template>
      </el-table-column>
      <el-table-column label="操作" width="100">
        <template #default="{ row }">
          <el-button link type="primary" @click.stop="openBrief(row)">查看</el-button>
        </template>
      </el-table-column>
    </el-table>

    <el-pagination
      v-if="total > size"
      class="pager"
      layout="total, prev, pager, next"
      :total="total"
      :page-size="size"
      :current-page="page"
      @current-change="onPageChange"
    />
  </div>
</template>

<style scoped>
.toolbar {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-bottom: 12px;
}
.status-filter {
  width: 160px;
}
.brief-notice,
.load-error {
  margin-bottom: 12px;
}
.brief-table {
  cursor: pointer;
}
.pager {
  margin-top: 16px;
  justify-content: flex-end;
}
</style>
