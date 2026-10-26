# web（Vue 3 + TS + Element Plus + ECharts + Cytoscape）

规划者已写好：`src/api/client.ts`（api、postSSE、openEventSource、ApiError）、`src/api/schema.d.ts`（契约生成，`Schemas['X']`）、
`src/stores/auth.ts`、`src/router.ts`（全部页面已注册）、`src/App.vue`（布局）、`src/components/shared/`（StockSearch、RatingTag、
CitationLink、format.ts）。**页面任务只改自己的 `src/views/<page>/`**（含 `__tests__/*.spec.ts`），需要的子组件放在自己目录里。

| 页面目录 | 路由 | 内容（契约 operationId） |
|---|---|---|
| login | /login | 用户名密码登录（useAuth().login）；成功跳 `?next=` 或 /；错误码 INVALID_CREDENTIALS / ACCOUNT_LOCKED（显示解锁时间）/ ACCOUNT_DISABLED 分别提示 |
| dashboard | / | 左：我的关注 + 团队关注（getMyWatchlist / getTeamWatchlist，增删 addWatchlistItem / removeWatchlistItem，显示 parse_set_size / parse_limit，409 提示上限）；右：修正流（listRevisions，scope 切换 me/team/all、kind/direction 过滤、分页），每行点股票去 /stocks/:code、点标题去 /reports/:id |
| stock | /stocks/:code | getStock + getConsensus（指标切换 eps/net_profit/revenue，FY1–FY3 表 + 各券商最新预测表，含 RatingTag、目标价）、getConsensusHistory（ECharts 折线：均值 + 高低带，FY 切换）、listRevisions(stock_code)、getUniqueViews、getFirstMovers、listReports(stock_code) |
| report | /reports/:id | getReport：头部（券商、日期、评级 RatingTag + broker_rating_raw、目标价及来源）、预测表（eastmoney vs pdf，em_mismatches 标红）、论点列表（kind 分组，change.label 徽章，点开显示上次原文；verified=false 显示 ⚠）、已删除论点、提及公司（linked 的点击去 /stocks/:code）、主题、issues；右侧原文页（getReportPage，支持 ?page=），CitationLink 打开 PDF |
| graph | /graph?code= | getCompanyGraph（Cytoscape，hops/relations/min_evidence 控件，点击边 → getEdgeEvidence 抽屉，点击节点 → 以它为中心）；getRelatedCompanies（关系选择）；主题页签：listThemes → getTheme；路径页签：getGraphPath |
| briefs | /briefs、/briefs/:id | index.vue：listBriefs（我的 / 团队已发布）、generateBrief（409 提示）；detail.vue：getBrief，markdown 渲染（marked + DOMPurify），`[eN]` 变成可点击的事件引用（显示 facts，有 report_id/page 时 CitationLink），pending_review 时显示 批准 / 编辑后批准（编辑器）/ 驳回（reviewBrief，422 时高亮 details.numbers），getBriefAudit 时间线，exportBrief 下载 |
| qa | /qa | 问题输入 + 过滤（股票多选 StockSearch、日期区间）；postSSE('/qa')：先列证据卡片，流式显示答案，`[n]` 变成指向证据的链接，done 后显示 verified / fallback / issues |
| signals | /signals | listSignalRuns、startSignalRun（pm/admin 可见按钮）、getSignalRun：IC 柱状图 + 累计 IC、五分组柱状图、CAR 曲线；**固定显示 caveats** |
| evals | /evals | listEvalRuns（按 suite 分页签）、startEvalRun（admin），getEvalRun 渲染各 suite 的 metrics（见 src/consensus/evals/README.md） |
| admin | /admin | 用户（listUsers / createUser / updateUser，含解锁）、任务（listJobs、createJob（只列 admin_startable 的 kind）、retryJob、cancelJob、openEventSource(`/jobs/{id}/events`) 进度条）、getPipelineStatus、getStorageUsage、listUnmappedRatings、/healthz |

每页至少：一个 vitest 渲染测试（mock `@/api/client`），覆盖加载态、空态、一个错误码分支。


## 评审修订（2026-10-26，优先于本文前面的内容）
- 错误提示统一用 `components/shared/format.ts` 的 `errorMessage(e)`（模型服务 / 大模型不可用有明确提示）。
- dashboard：`GET /pipeline/status` 所有计数为 0 时顶部显示「数据尚未就绪：管理员需先在管理页运行 股票池同步 → 研报回填 → 行情同步」。
- qa：增加券商过滤；答案用 marked + DOMPurify。briefs：pm 看到「待我复核」页签（scope=review）；状态 expired 显示为「已过期」。
- admin：流水线面板每 10 秒轮询 /pipeline/status（含 stages）；任务进度 EventSource。
