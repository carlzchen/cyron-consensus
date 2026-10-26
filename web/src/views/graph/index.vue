<script setup lang="ts">
// Company graph page: Cytoscape subgraph, related companies, themes and shortest path.
import cytoscape, { type Core } from 'cytoscape'
import { ElMessage } from 'element-plus'
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { api, type Schemas } from '@/api/client'
import CitationLink from '@/components/shared/CitationLink.vue'
import { errorMessage } from '@/components/shared/format'

type EdgeDatum = Schemas['GraphEdge'] & { id: string }

const RELATIONS: Schemas['Relation'][] = ['customer', 'supplier', 'competitor', 'peer', 'partner']
const relationLabel: Record<string, string> = {
  customer: '客户',
  supplier: '供应商',
  competitor: '竞争对手',
  peer: '同业',
  partner: '合作伙伴',
  in_theme: '主题',
}

const route = useRoute()
const router = useRouter()

function initialCode(): string {
  const value = route.query.code
  return typeof value === 'string' ? value : ''
}

const code = ref(initialCode())
const codeInput = ref(code.value)
const activeTab = ref('graph')

// ---------------------------------------------------------------- graph
const cyContainer = ref<HTMLElement | null>(null)
let cy: Core | null = null
const graph = ref<Schemas['Subgraph']>({ nodes: [], edges: [] })
const graphLoading = ref(false)
const graphError = ref('')
const hops = ref<1 | 2>(1)
const minEvidence = ref(1)
const relations = ref<Schemas['Relation'][]>([])

// ---------------------------------------------------------------- evidence drawer
const drawerVisible = ref(false)
const selectedEdge = ref<EdgeDatum | null>(null)
const evidence = ref<Schemas['Evidence'][]>([])
const evidenceLoading = ref(false)

// ---------------------------------------------------------------- related companies
const relatedRelation = ref<Schemas['Relation']>('supplier')
const related = ref<Schemas['RelatedCompany'][]>([])
const relatedLoading = ref(false)
const relatedSearched = ref(false)
const relatedError = ref('')

// ---------------------------------------------------------------- themes
const themes = ref<Schemas['ThemeSummary'][]>([])
const themesLoading = ref(false)
const themesLoaded = ref(false)
const themeError = ref('')
const themeDetail = ref<Schemas['ThemeDetail'] | null>(null)
const themeDetailLoading = ref(false)

// ---------------------------------------------------------------- path
const pathFrom = ref(code.value)
const pathTo = ref('')
const pathResult = ref<Schemas['Subgraph'] | null>(null)
const pathLoading = ref(false)
const pathSearched = ref(false)
const pathError = ref('')

function isNodeNotFound(e: unknown): boolean {
  return typeof e === 'object' && e !== null && (e as { code?: string }).code === 'GRAPH_NODE_NOT_FOUND'
}

function edgeKey(source: string, target: string, relation: string): string {
  return `${source}|${target}|${relation}`
}

function toElements(subgraph: Schemas['Subgraph']) {
  return [
    ...subgraph.nodes.map((node) => ({ data: { ...node } })),
    ...subgraph.edges.map((edge) => ({ data: { ...edge, id: edgeKey(edge.source, edge.target, edge.relation) } })),
  ]
}

function renderGraph(subgraph: Schemas['Subgraph']) {
  if (!cy) return
  cy.elements().remove()
  if (!subgraph.nodes.length) return
  cy.add(toElements(subgraph))
  cy.layout({ name: 'cose', animate: false }).run()
}

async function loadGraph() {
  if (!code.value) {
    graph.value = { nodes: [], edges: [] }
    graphError.value = ''
    renderGraph(graph.value)
    return
  }
  graphLoading.value = true
  graphError.value = ''
  try {
    const data = await api.get<Schemas['Subgraph']>(`/graph/companies/${code.value}`, {
      hops: hops.value,
      min_evidence: minEvidence.value,
      relations: relations.value.length ? [...relations.value] : undefined,
    })
    graph.value = data
    renderGraph(data)
  } catch (e) {
    graph.value = { nodes: [], edges: [] }
    renderGraph(graph.value)
    graphError.value = isNodeNotFound(e) ? '图谱中暂无该公司' : errorMessage(e)
  } finally {
    graphLoading.value = false
  }
}

function applyCode() {
  const next = codeInput.value.trim()
  if (!/^\d{6}$/.test(next)) {
    ElMessage.warning('请输入 6 位股票代码')
    return
  }
  code.value = next
  pathFrom.value = next
  void router.push({ name: 'graph', query: { ...route.query, code: next } })
  void loadGraph()
}

function nodeName(nodeId: string): string {
  return graph.value.nodes.find((node) => node.id === nodeId)?.name ?? nodeId
}

function companyCode(nodeId: string): string | null {
  const prefix = 'company:'
  return nodeId.startsWith(prefix) ? nodeId.slice(prefix.length) : null
}

async function loadEvidence(from: string, to: string, relation: Schemas['Relation']) {
  evidenceLoading.value = true
  try {
    evidence.value = await api.get<Schemas['Evidence'][]>('/graph/evidence', { from, to, relation })
  } catch (e) {
    evidence.value = []
    ElMessage.error(errorMessage(e))
  } finally {
    evidenceLoading.value = false
  }
}

function openEdge(edge: EdgeDatum) {
  selectedEdge.value = edge
  evidence.value = []
  drawerVisible.value = true
  const from = companyCode(edge.source)
  const to = companyCode(edge.target)
  if (!from || !to || edge.relation === 'in_theme') {
    evidenceLoading.value = false
    return
  }
  void loadEvidence(from, to, edge.relation)
}

// ---------------------------------------------------------------- related
async function loadRelated() {
  if (!code.value) return
  relatedLoading.value = true
  relatedSearched.value = true
  relatedError.value = ''
  try {
    related.value = await api.get<Schemas['RelatedCompany'][]>(`/graph/companies/${code.value}/related`, {
      relation: relatedRelation.value,
      min_evidence: minEvidence.value,
    })
  } catch (e) {
    related.value = []
    relatedError.value = errorMessage(e)
  } finally {
    relatedLoading.value = false
  }
}

// ---------------------------------------------------------------- themes
async function loadThemes() {
  themesLoading.value = true
  themeError.value = ''
  try {
    themes.value = await api.get<Schemas['ThemeSummary'][]>('/graph/themes')
    themesLoaded.value = true
  } catch (e) {
    themes.value = []
    themeError.value = errorMessage(e)
  } finally {
    themesLoading.value = false
  }
}

async function selectTheme(themeCode: string) {
  themeDetailLoading.value = true
  themeError.value = ''
  try {
    themeDetail.value = await api.get<Schemas['ThemeDetail']>(`/graph/themes/${encodeURIComponent(themeCode)}`)
  } catch (e) {
    themeDetail.value = null
    themeError.value = isNodeNotFound(e) ? '图谱中暂无该主题' : errorMessage(e)
  } finally {
    themeDetailLoading.value = false
  }
}

// ---------------------------------------------------------------- path
async function loadPath() {
  const from = pathFrom.value.trim()
  const to = pathTo.value.trim()
  if (!/^\d{6}$/.test(from) || !/^\d{6}$/.test(to)) {
    ElMessage.warning('请输入 6 位股票代码')
    return
  }
  pathLoading.value = true
  pathSearched.value = true
  pathError.value = ''
  try {
    pathResult.value = await api.get<Schemas['Subgraph']>('/graph/path', { from, to })
  } catch (e) {
    pathResult.value = null
    pathError.value = isNodeNotFound(e) ? '图谱中暂无该公司' : errorMessage(e)
  } finally {
    pathLoading.value = false
  }
}

function goStock(stockCode: string) {
  void router.push({ name: 'stock', params: { code: stockCode } })
}

function pathNodeName(nodeId: string): string {
  return pathResult.value?.nodes.find((node) => node.id === nodeId)?.name ?? nodeId
}

onMounted(() => {
  if (!cyContainer.value) return
  const instance = cytoscape({
    container: cyContainer.value,
    elements: [],
    style: [
      {
        selector: 'node',
        style: {
          label: 'data(name)',
          'font-size': 10,
          'text-valign': 'bottom',
          'text-margin-y': 4,
          color: '#1f2937',
          'background-color': '#93c5fd',
          width: 26,
          height: 26,
        },
      },
      { selector: 'node[label = "Theme"]', style: { 'background-color': '#fbbf24', shape: 'round-rectangle' } },
      {
        selector: 'edge',
        style: {
          width: 1.5,
          'line-color': '#9ca3af',
          'target-arrow-color': '#9ca3af',
          'target-arrow-shape': 'triangle',
          'curve-style': 'bezier',
          label: 'data(relation)',
          'font-size': 8,
          color: '#6b7280',
        },
      },
    ],
    layout: { name: 'cose', animate: false },
  })
  cy = instance
  instance.on('tap', 'edge', (event) => {
    openEdge(event.target.data() as EdgeDatum)
  })
  instance.on('tap', 'node', (event) => {
    const node = event.target.data() as Schemas['GraphNode']
    if (node.label === 'Company' && node.code) {
      code.value = node.code
      codeInput.value = node.code
      pathFrom.value = node.code
      void router.push({ name: 'graph', query: { ...route.query, code: node.code } })
      void loadGraph()
    }
  })
  if (code.value) void loadGraph()
})

onBeforeUnmount(() => {
  cy?.destroy()
  cy = null
})

watch(activeTab, (tab) => {
  if (tab === 'themes' && !themesLoaded.value && !themesLoading.value) void loadThemes()
  if (tab === 'related' && !relatedSearched.value) void loadRelated()
  if (tab === 'path' && !pathFrom.value && code.value) pathFrom.value = code.value
})

watch(
  () => route.query.code,
  (value) => {
    const next = typeof value === 'string' ? value : ''
    if (next === code.value) return
    code.value = next
    codeInput.value = next
    pathFrom.value = next
    if (next) void loadGraph()
  },
)
</script>

<template>
  <div class="graph-page">
    <div class="page-head">
      <h2>公司关系图谱</h2>
      <div class="code-search">
        <el-input
          v-model="codeInput"
          placeholder="股票代码，如 000333"
          maxlength="6"
          clearable
          style="width: 200px"
          @keyup.enter="applyCode"
        />
        <el-button type="primary" @click="applyCode">查看</el-button>
      </div>
    </div>

    <el-tabs v-model="activeTab">
      <el-tab-pane label="关系图" name="graph">
        <div class="controls">
          <el-radio-group v-model="hops" size="small" @change="loadGraph">
            <el-radio-button :value="1">1 跳</el-radio-button>
            <el-radio-button :value="2">2 跳</el-radio-button>
          </el-radio-group>
          <span class="label">最少证据</span>
          <el-input-number
            v-model="minEvidence"
            :min="1"
            :max="50"
            size="small"
            controls-position="right"
            @change="loadGraph"
          />
          <span class="label">关系</span>
          <el-checkbox-group v-model="relations" size="small" class="rel-checks">
            <el-checkbox v-for="relation in RELATIONS" :key="relation" :value="relation">
              {{ relationLabel[relation] }}
            </el-checkbox>
          </el-checkbox-group>
          <el-button type="primary" size="small" @click="loadGraph">刷新图谱</el-button>
        </div>

        <div v-if="!code" class="state">请输入股票代码查看图谱</div>
        <div v-else-if="graphLoading" class="state">加载中…</div>
        <div v-else-if="graphError" class="state error">{{ graphError }}</div>
        <div v-else-if="!graph.nodes.length" class="state">图谱中暂无数据</div>

        <div ref="cyContainer" class="cy" />
        <p class="hint">点击边查看原文证据，点击公司节点以它为中心重新展开。</p>
      </el-tab-pane>

      <el-tab-pane label="相关公司" name="related">
        <div class="controls">
          <span class="label">关系</span>
          <el-radio-group v-model="relatedRelation" size="small">
            <el-radio-button v-for="relation in RELATIONS" :key="relation" :value="relation">
              {{ relationLabel[relation] }}
            </el-radio-button>
          </el-radio-group>
          <el-button type="primary" size="small" :loading="relatedLoading" @click="loadRelated">查询</el-button>
        </div>
        <div v-if="relatedError" class="state error">{{ relatedError }}</div>
        <div v-else-if="relatedLoading" class="state">加载中…</div>
        <div v-else-if="relatedSearched && !related.length" class="state">暂无相关公司</div>
        <ul v-else-if="related.length" class="company-list">
          <li v-for="company in related" :key="`${company.code}-${company.relation}`">
            <a class="stock-link" :href="`/stocks/${company.code}`" @click.prevent="goStock(company.code)">
              {{ company.name }}
            </a>
            <span class="mono">{{ company.code }}</span>
            <span>证据 {{ company.evidence_count }} · {{ company.broker_count }} 家券商</span>
            <span class="muted">{{ company.last_seen }}</span>
          </li>
        </ul>
      </el-tab-pane>

      <el-tab-pane label="主题" name="themes">
        <div v-if="themeError" class="state error">{{ themeError }}</div>
        <div v-if="themesLoading" class="state">加载中…</div>
        <div v-else-if="themesLoaded && !themes.length" class="state">暂无主题</div>
        <div v-else-if="themes.length" class="theme-list">
          <el-button
            v-for="theme in themes"
            :key="theme.code"
            link
            type="primary"
            class="theme-item"
            @click="selectTheme(theme.code)"
          >
            {{ theme.name }}（{{ theme.company_count }} 家公司 / {{ theme.evidence_count }} 条证据）
          </el-button>
        </div>

        <div v-if="themeDetailLoading" class="state">加载中…</div>
        <div v-else-if="themeDetail" class="theme-detail">
          <h4>{{ themeDetail.name }}</h4>
          <ul class="company-list">
            <li v-for="company in themeDetail.companies" :key="company.code">
              <a class="stock-link" :href="`/stocks/${company.code}`" @click.prevent="goStock(company.code)">
                {{ company.name }}
              </a>
              <span class="mono">{{ company.code }}</span>
              <span>证据 {{ company.evidence_count }}</span>
              <span class="muted">{{ company.last_seen }}</span>
            </li>
          </ul>
        </div>
      </el-tab-pane>

      <el-tab-pane label="路径" name="path">
        <div class="controls">
          <el-input v-model="pathFrom" placeholder="起点代码" maxlength="6" style="width: 140px" />
          <span class="label">→</span>
          <el-input v-model="pathTo" placeholder="终点代码" maxlength="6" style="width: 140px" />
          <el-button type="primary" size="small" :loading="pathLoading" @click="loadPath">查询路径</el-button>
        </div>
        <div v-if="pathError" class="state error">{{ pathError }}</div>
        <div v-else-if="pathLoading" class="state">加载中…</div>
        <div v-else-if="pathSearched && (!pathResult || !pathResult.nodes.length)" class="state">3 跳内无关系</div>
        <div v-else-if="pathResult && pathResult.nodes.length" class="path-result">
          <div class="path-chain">{{ pathResult.nodes.map((node) => node.name).join(' → ') }}</div>
          <ul class="company-list">
            <li v-for="edge in pathResult.edges" :key="edgeKey(edge.source, edge.target, edge.relation)">
              {{ pathNodeName(edge.source) }} - {{ relationLabel[edge.relation] }} -
              {{ pathNodeName(edge.target) }}
            </li>
          </ul>
        </div>
      </el-tab-pane>
    </el-tabs>

    <el-drawer v-model="drawerVisible" title="边证据" size="440px">
      <template v-if="selectedEdge">
        <div class="edge-head">
          <strong>{{ nodeName(selectedEdge.source) }} → {{ nodeName(selectedEdge.target) }}</strong>
          <el-tag size="small">{{ relationLabel[selectedEdge.relation] }}</el-tag>
          <span class="muted">证据 {{ selectedEdge.evidence_count }} 条 · {{ selectedEdge.broker_count }} 家券商</span>
        </div>
        <div v-if="evidenceLoading" class="state">加载中…</div>
        <div v-else-if="!evidence.length" class="state">暂无原文证据</div>
        <ul v-else class="evidence-list">
          <li v-for="(item, index) in evidence" :key="`${item.report_id}-${index}`">
            <div class="evidence-meta">
              <span>{{ item.broker_name }}</span>
              <span class="muted">{{ item.report_date }}</span>
            </div>
            <blockquote>{{ item.quote }}</blockquote>
            <CitationLink :report-id="item.report_id" :page="item.page" />
          </li>
        </ul>
      </template>
    </el-drawer>
  </div>
</template>

<style scoped>
.graph-page {
  padding: 4px 8px;
}
.page-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}
.page-head h2 {
  margin: 8px 0;
  font-size: 20px;
}
.code-search {
  display: flex;
  gap: 8px;
}
.controls {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 12px;
}
.label {
  color: #6b7280;
  font-size: 13px;
}
.rel-checks {
  display: inline-flex;
  gap: 4px;
}
.cy {
  height: 520px;
  border: 1px solid #e5e7eb;
  border-radius: 8px;
  background: #fff;
}
.hint {
  color: #9ca3af;
  font-size: 12px;
}
.state {
  padding: 10px 0;
  color: #6b7280;
}
.state.error {
  color: #d93026;
}
.company-list {
  margin: 0;
  padding: 0;
  list-style: none;
}
.company-list li {
  display: flex;
  align-items: center;
  gap: 12px;
  padding: 8px 0;
  border-bottom: 1px solid #f0f0f0;
}
.stock-link {
  color: #2563eb;
  text-decoration: none;
  font-weight: 500;
}
.mono {
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
  font-size: 12px;
}
.muted {
  color: #9ca3af;
  font-size: 12px;
}
.theme-list {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 4px;
}
.theme-detail h4 {
  margin: 12px 0 4px;
}
.edge-head {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px;
  margin-bottom: 12px;
}
.evidence-list {
  margin: 0;
  padding: 0;
  list-style: none;
}
.evidence-list li {
  padding: 12px 0;
  border-bottom: 1px solid #f0f0f0;
}
.evidence-meta {
  display: flex;
  justify-content: space-between;
  font-size: 13px;
}
.evidence-list blockquote {
  margin: 8px 0;
  padding-left: 10px;
  border-left: 3px solid #e5e7eb;
  color: #374151;
}
.path-chain {
  font-weight: 600;
  margin-bottom: 8px;
}
</style>
