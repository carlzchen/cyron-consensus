<script setup lang="ts">
// QA page: POST /qa over SSE (evidence -> token* -> done | error). Answers are markdown rendered
// through marked + DOMPurify; [n] citations become anchors that jump to the evidence cards.
import DOMPurify from 'dompurify'
import { marked } from 'marked'
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { api, postSSE, type Schemas } from '@/api/client'
import CitationLink from '@/components/shared/CitationLink.vue'
import StockSearch from '@/components/shared/StockSearch.vue'
import { errorMessage } from '@/components/shared/format'

interface BrokerOption {
  id: number
  name: string
}

const question = ref('')
const stocks = ref<string[]>([])
const brokers = ref<number[]>([])
const dateRange = ref<[string, string] | null>(null)
const brokerOptions = ref<BrokerOption[]>([])
const citations = ref<Schemas['Citation'][]>([])
const streamedAnswer = ref('')
const result = ref<Schemas['QAResult'] | null>(null)
const errorText = ref('')
const streaming = ref(false)
const asked = ref(false)

/** AbortController of the in-flight stream (a new question aborts the previous one). */
let controller: AbortController | null = null

const canSubmit = computed(() => question.value.trim().length >= 3)
/** `done.citations` is authoritative once the stream finished; evidence event is used while streaming. */
const shownCitations = computed<Schemas['Citation'][]>(() =>
  result.value && result.value.citations.length ? result.value.citations : citations.value,
)
/** Tokens are an unverified draft; the authoritative sanitized answer arrives with `done.answer`. */
const isDraft = computed(() => streaming.value && !result.value)
const answerMarkdown = computed(() => (result.value ? result.value.answer : streamedAnswer.value))

/** Markdown -> sanitized HTML, with `[n]` turned into `<a href="#evidence-n">`. */
function renderAnswer(md: string): string {
  const linked = md.replace(/\[(\d+)\](?!\()/g, (_match, n: string) => `[${n}](#evidence-${n})`)
  const html = marked.parse(linked, { async: false }) as string
  return DOMPurify.sanitize(html, { FORBID_TAGS: ['img', 'iframe', 'style'] })
}
const renderedAnswer = computed(() => renderAnswer(answerMarkdown.value))

function addStock(code: string): void {
  if (code && !stocks.value.includes(code)) stocks.value.push(code)
}
function removeStock(code: string): void {
  stocks.value = stocks.value.filter((c) => c !== code)
}

function buildBody(): Schemas['QARequest'] {
  const body: Schemas['QARequest'] = { question: question.value.trim() }
  if (stocks.value.length) body.stock_codes = [...stocks.value]
  if (brokers.value.length) body.broker_ids = [...brokers.value]
  const [from, to] = dateRange.value ?? []
  if (from && to) {
    body.date_from = from
    body.date_to = to
  }
  return body
}

async function ask(): Promise<void> {
  if (!canSubmit.value) return
  // Edge case: asking again while a stream is running aborts the previous request.
  controller?.abort()
  const current = new AbortController()
  controller = current

  citations.value = []
  streamedAnswer.value = ''
  result.value = null
  errorText.value = ''
  asked.value = true
  streaming.value = true

  try {
    await postSSE(
      '/qa',
      buildBody(),
      {
        evidence: (data) => {
          if (controller !== current) return
          citations.value = (data as Schemas['QAEvidence']).citations ?? []
        },
        token: (data) => {
          if (controller !== current) return
          streamedAnswer.value += (data as { text?: string }).text ?? ''
        },
        done: (data) => {
          if (controller !== current) return
          result.value = data as Schemas['QAResult']
          streaming.value = false
        },
        error: (data) => {
          if (controller !== current) return
          // Contract Error shape: {error: {code, message, details}} (AppError.body()).
          const payload = data as { error?: unknown }
          errorText.value = errorMessage(payload?.error ?? data)
          streaming.value = false
        },
      },
      current.signal,
    )
  } catch (e) {
    if (!current.signal.aborted) errorText.value = errorMessage(e)
  } finally {
    if (controller === current) streaming.value = false
  }
}

function onAnswerClick(event: MouseEvent): void {
  const target = event.target as HTMLElement | null
  const anchor = target?.closest?.('a[href^="#evidence-"]') as HTMLAnchorElement | null
  if (!anchor) return
  event.preventDefault()
  const id = decodeURIComponent((anchor.getAttribute('href') ?? '').slice(1))
  const card = document.getElementById(id)
  if (card && typeof card.scrollIntoView === 'function') card.scrollIntoView({ behavior: 'smooth', block: 'center' })
}

// The contract has no broker directory endpoint; offer the brokers that have recent reports.
onMounted(async () => {
  try {
    const page = await api.get<Schemas['ReportPage']>('/reports', { size: 100 })
    const seen = new Map<number, string>()
    for (const report of page.items) if (!seen.has(report.broker_id)) seen.set(report.broker_id, report.broker_name)
    brokerOptions.value = [...seen.entries()]
      .map(([id, name]) => ({ id, name }))
      .sort((a, b) => a.name.localeCompare(b.name, 'zh-CN'))
  } catch {
    // The broker filter is optional; leave the list empty when reports cannot be loaded.
  }
})

onBeforeUnmount(() => controller?.abort())
</script>

<template>
  <div class="qa-page">
    <el-card shadow="never" class="qa-ask">
      <h2 class="qa-title">研报问答</h2>
      <el-input
        v-model="question"
        type="textarea"
        :rows="3"
        maxlength="500"
        show-word-limit
        placeholder="例如：近 3 个月券商怎么看美的的海外业务？"
        class="qa-question"
        data-testid="question"
        @keydown.enter.ctrl="ask"
      />

      <div class="qa-filters">
        <div class="qa-filter">
          <span class="qa-label">股票</span>
          <el-tag v-for="code in stocks" :key="code" closable class="qa-stock-tag" @close="removeStock(code)">
            {{ code }}
          </el-tag>
          <StockSearch class="qa-stock-search" @select="addStock" />
        </div>
        <div class="qa-filter">
          <span class="qa-label">券商</span>
          <el-select
            v-model="brokers"
            multiple
            filterable
            clearable
            placeholder="全部券商"
            class="qa-brokers"
            data-testid="broker-filter"
          >
            <el-option v-for="b in brokerOptions" :key="b.id" :label="b.name" :value="b.id" />
          </el-select>
        </div>
        <div class="qa-filter">
          <span class="qa-label">日期</span>
          <el-date-picker
            v-model="dateRange"
            type="daterange"
            value-format="YYYY-MM-DD"
            start-placeholder="开始日期"
            end-placeholder="结束日期"
            class="qa-dates"
          />
        </div>
      </div>

      <div class="qa-actions">
        <el-button type="primary" class="qa-submit" data-testid="ask" :disabled="!canSubmit" @click="ask">
          {{ streaming ? '重新提问' : '提问' }}
        </el-button>
        <span v-if="streaming" class="qa-streaming" data-testid="streaming">
          {{ citations.length ? '正在生成答案…' : '正在检索证据…' }}
        </span>
      </div>
    </el-card>

    <el-alert
      v-if="errorText"
      type="error"
      :closable="false"
      :title="errorText"
      class="qa-error"
      data-testid="qa-error"
    />

    <div v-if="asked" class="qa-result">
      <section v-if="shownCitations.length" class="qa-evidence" data-testid="evidence-list">
        <h3>证据</h3>
        <el-card
          v-for="c in shownCitations"
          :id="`evidence-${c.n}`"
          :key="c.n"
          shadow="never"
          class="qa-evidence-card"
          data-testid="evidence-card"
        >
          <div class="qa-evidence-head">
            <strong class="qa-evidence-title">[{{ c.n }}] {{ c.title }}</strong>
            <span class="qa-evidence-meta">{{ c.broker_name }} · {{ c.report_date }} · {{ c.stock_code }}</span>
            <CitationLink :report-id="c.report_id" :page="c.page" />
          </div>
          <p class="qa-snippet">{{ c.snippet }}</p>
        </el-card>
      </section>

      <section class="qa-answer-section">
        <h3>答案</h3>
        <div v-if="result?.fallback" class="qa-fallback" data-testid="fallback">无法生成可靠回答</div>
        <div v-if="isDraft && renderedAnswer" class="qa-draft-label" data-testid="draft-label">草稿·校验中</div>
        <!-- eslint-disable vue/no-v-html -- sanitized by DOMPurify in renderAnswer() -->
        <div
          v-if="renderedAnswer"
          class="qa-answer"
          :class="{ 'qa-answer--draft': isDraft }"
          data-testid="answer"
          @click="onAnswerClick"
          v-html="renderedAnswer"
        />
        <!-- eslint-enable vue/no-v-html -->
        <p v-else-if="!streaming && !errorText" class="qa-no-answer" data-testid="no-answer">暂无答案</p>

        <div v-if="result" class="qa-status" data-testid="status">
          <el-tag v-if="result.verified && !result.fallback" type="success" data-testid="verified">已校验</el-tag>
          <el-tag v-else-if="!result.fallback" type="warning" data-testid="unverified">未通过校验</el-tag>
          <ul v-if="result.issues.length" class="qa-issues" data-testid="issues">
            <li v-for="(issue, index) in result.issues" :key="index">{{ issue }}</li>
          </ul>
        </div>
      </section>
    </div>

    <el-empty v-else description="输入问题，基于研报证据获得带引用的回答" class="qa-empty-state" />
  </div>
</template>

<style scoped>
.qa-page {
  display: flex;
  flex-direction: column;
  gap: 16px;
}
.qa-title {
  margin: 0 0 12px;
}
.qa-filters {
  display: flex;
  flex-wrap: wrap;
  gap: 16px;
  margin-top: 16px;
}
.qa-filter {
  display: flex;
  align-items: center;
  gap: 8px;
}
.qa-label {
  color: var(--el-text-color-secondary);
  font-size: 13px;
}
.qa-stock-tag {
  margin-right: 4px;
}
.qa-brokers {
  width: 240px;
}
.qa-dates {
  width: 280px;
}
.qa-actions {
  display: flex;
  align-items: center;
  gap: 12px;
  margin-top: 16px;
}
.qa-streaming {
  color: var(--el-text-color-secondary);
  font-size: 13px;
}
.qa-evidence-card {
  margin-bottom: 10px;
}
.qa-evidence-head {
  display: flex;
  flex-wrap: wrap;
  align-items: baseline;
  gap: 8px;
}
.qa-evidence-meta {
  color: var(--el-text-color-secondary);
  font-size: 13px;
}
.qa-snippet {
  margin: 8px 0 0;
  white-space: pre-wrap;
}
.qa-fallback {
  margin-bottom: 8px;
  padding: 8px 12px;
  border-left: 3px solid var(--el-color-warning);
  background: var(--el-color-warning-light-9);
  font-weight: 600;
}
.qa-answer {
  line-height: 1.7;
}
.qa-answer--draft {
  color: var(--el-text-color-secondary);
}
.qa-draft-label {
  display: inline-block;
  margin-bottom: 4px;
  padding: 1px 8px;
  border-radius: 10px;
  background: var(--el-fill-color);
  color: var(--el-text-color-secondary);
  font-size: 12px;
}
.qa-answer :deep(a[href^='#evidence-']) {
  margin: 0 2px;
  vertical-align: super;
  font-size: 12px;
}
.qa-status {
  margin-top: 12px;
}
.qa-issues {
  margin: 8px 0 0;
  padding-left: 20px;
  color: var(--el-color-warning);
  font-size: 13px;
}
.qa-no-answer {
  color: var(--el-text-color-secondary);
}
</style>
