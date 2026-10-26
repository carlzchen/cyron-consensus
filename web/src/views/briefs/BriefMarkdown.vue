<script setup lang="ts">
// Markdown renderer for a brief: marked -> DOMPurify, with `[eN]` rewritten to
// clickable references that reveal the referenced event's facts.
import { computed, ref } from 'vue'
import { Marked, type TokenizerAndRendererExtension, type Tokens } from 'marked'
import DOMPurify from 'dompurify'
import CitationLink from '@/components/shared/CitationLink.vue'
import type { Schemas } from '@/api/client'

const props = defineProps<{
  markdown: string
  events?: Schemas['BriefEvent'][]
}>()

const selected = ref<Schemas['BriefEvent'] | null>(null)

const eventRefExtension: TokenizerAndRendererExtension = {
  name: 'briefEventRef',
  level: 'inline',
  start(src: string) {
    const i = src.indexOf('[')
    return i < 0 ? undefined : i
  },
  tokenizer(src: string) {
    const m = /^\[(e\d+)\]/.exec(src)
    if (!m) return undefined
    const token: Tokens.Generic = { type: 'briefEventRef', raw: m[0], eventId: m[1] }
    return token
  },
  renderer(token: Tokens.Generic) {
    const id = String(token.eventId)
    return `<a href="#${id}" class="event-ref" data-event-id="${id}">[${id}]</a>`
  },
}

const parser = new Marked({ gfm: true, breaks: true, extensions: [eventRefExtension] })

const html = computed(() => {
  const rendered = parser.parse(props.markdown ?? '') as string
  return DOMPurify.sanitize(rendered, {
    ADD_ATTR: ['data-event-id'],
    FORBID_TAGS: ['img', 'iframe', 'style'],
  })
})

function selectEvent(eventId: string | undefined) {
  selected.value = props.events?.find((e) => e.event_id === eventId) ?? null
}

function onContentClick(event: MouseEvent) {
  const target = event.target as HTMLElement | null
  const anchor = target?.closest?.('a.event-ref') as HTMLElement | null
  if (!anchor) return
  event.preventDefault()
  selectEvent(anchor.dataset.eventId)
}

function factsEntries(e: Schemas['BriefEvent']): [string, string][] {
  return Object.entries(e.facts ?? {}).map(([k, v]) => [k, formatFact(v)])
}

function formatFact(v: unknown): string {
  if (v === null || v === undefined) return '—'
  if (typeof v === 'object') return JSON.stringify(v)
  return String(v)
}
</script>

<template>
  <div class="brief-markdown">
    <!-- eslint-disable-next-line vue/no-v-html -- output is sanitized by DOMPurify -->
    <div class="markdown-body" @click="onContentClick" v-html="html" />
    <div v-if="selected" class="event-facts">
      <div class="event-facts-head">
        <strong>{{ selected.event_id }} · {{ selected.stock_name }}（{{ selected.stock_code }}）</strong>
        <el-tag size="small" type="info">{{ selected.kind }}</el-tag>
      </div>
      <dl class="event-facts-list">
        <template v-for="[key, value] in factsEntries(selected)" :key="key">
          <dt>{{ key }}</dt>
          <dd>{{ value }}</dd>
        </template>
      </dl>
      <CitationLink
        v-if="selected.report_id && selected.page"
        :report-id="selected.report_id"
        :page="selected.page"
      />
    </div>
  </div>
</template>

<style scoped>
.markdown-body :deep(h1),
.markdown-body :deep(h2),
.markdown-body :deep(h3) {
  margin: 1em 0 0.5em;
}
.markdown-body :deep(table) {
  border-collapse: collapse;
}
.markdown-body :deep(th),
.markdown-body :deep(td) {
  border: 1px solid #e5e7eb;
  padding: 4px 8px;
}
.markdown-body :deep(.event-ref) {
  text-decoration: none;
  color: #2563eb;
  font-weight: 600;
}
.event-facts {
  margin-top: 16px;
  padding: 12px 16px;
  border: 1px solid #bfdbfe;
  border-radius: 6px;
  background: #eff6ff;
}
.event-facts-head {
  display: flex;
  align-items: center;
  gap: 8px;
}
.event-facts-list {
  display: grid;
  grid-template-columns: max-content 1fr;
  gap: 4px 12px;
  margin: 12px 0;
}
.event-facts-list dt {
  color: #6b7280;
}
.event-facts-list dd {
  margin: 0;
  word-break: break-all;
}
</style>
