"""Build planning/project-management.xlsx from planning/tasks.yaml (planner tool; rerun after each wave).

Sheets: WBS (PERT from complexity), Gantt (by wave), Resource load, RACI, Risk register, Change log, Weekly report.
Actuals (DeepSeek cost / rework rounds) are read from planning/actuals.yaml when present."""

from __future__ import annotations

from pathlib import Path

import yaml
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

ROOT = Path(__file__).resolve().parents[1]
tasks = yaml.safe_load((ROOT / "planning/tasks.yaml").read_text(encoding="utf-8"))["tasks"]
actuals_path = ROOT / "planning/actuals.yaml"
actuals = yaml.safe_load(actuals_path.read_text(encoding="utf-8")) if actuals_path.exists() else {}
actuals = actuals or {}
HEAD = Font(bold=True, color="FFFFFF")
FILL = PatternFill("solid", fgColor="1F4E78")
BAR = PatternFill("solid", fgColor="5B9BD5")


def sheet(wb: Workbook, title: str, header: list[str], rows: list[list], widths: list[int] | None = None):
    ws = wb.create_sheet(title)
    ws.append(header)
    for c in ws[1]:
        c.font, c.fill = HEAD, FILL
    for r in rows:
        ws.append(r)
    for i, w in enumerate(widths or [14] * len(header), start=1):
        ws.column_dimensions[get_column_letter(i)].width = w
    for row in ws.iter_rows(min_row=2):
        for c in row:
            c.alignment = Alignment(wrap_text=True, vertical="top")
    ws.freeze_panes = "A2"
    return ws


def pert(cx: int) -> tuple[float, float, float, float]:
    """Hours of worker wall time: optimistic / most likely / pessimistic / expected (O + 4M + P) / 6."""
    m = 0.25 + 0.12 * cx
    o, p = m * 0.6, m * (2.2 + cx / 10)
    return round(o, 2), round(m, 2), round(p, 2), round((o + 4 * m + p) / 6, 2)


wb = Workbook()
wb.remove(wb.active)
rows = []
for t in tasks:
    cx = int(t.get("complexity", 5))
    o, m, p, e = pert(cx)
    a = actuals.get(t["id"], {})
    rows.append(
        [
            t["id"],
            t["title"],
            t["wave"],
            ", ".join(t.get("depends_on") or []),
            cx,
            t.get("risk", "normal"),
            o,
            m,
            p,
            e,
            round(0.18 + 0.07 * cx, 2),
            a.get("cost_usd"),
            a.get("rework_rounds"),
            a.get("status", "planned"),
            "\n".join(t["owned_paths"]),
        ]
    )
sheet(
    wb,
    "WBS",
    [
        "ID",
        "任务",
        "波次",
        "依赖",
        "复杂度",
        "风险",
        "乐观(h)",
        "最可能(h)",
        "悲观(h)",
        "PERT 期望(h)",
        "预估费用(USD)",
        "实际费用(USD)",
        "返工轮数",
        "状态",
        "目录",
    ],
    rows,
    [7, 34, 6, 12, 7, 8, 8, 9, 8, 10, 11, 11, 9, 10, 40],
)

waves = sorted({t["wave"] for t in tasks})
gantt = wb.create_sheet("Gantt")
gantt.append(["ID", "任务"] + [f"W{w}" for w in waves])
for c in gantt[1]:
    c.font, c.fill = HEAD, FILL
for t in tasks:
    gantt.append([t["id"], t["title"]] + ["" for _ in waves])
    gantt.cell(row=gantt.max_row, column=2 + waves.index(t["wave"]) + 1).fill = BAR
gantt.column_dimensions["B"].width = 34

load = []
for w in waves:
    ws_ = [t for t in tasks if t["wave"] == w]
    load.append(
        [
            f"W{w}",
            len(ws_),
            sum(pert(int(t.get("complexity", 5)))[3] for t in ws_),
            max((pert(int(t.get("complexity", 5)))[3] for t in ws_), default=0),
            sum(1 for t in ws_ if t.get("risk") == "high"),
        ]
    )
sheet(
    wb,
    "资源负载",
    ["波次", "并行 worker 数", "worker 总工时(h)", "关键路径(h)", "高风险任务"],
    load,
    [8, 14, 16, 12, 12],
)

raci = [
    [
        t["id"],
        t["title"],
        "DeepSeek worker",
        "Claude（规划/审查/合并）",
        "Opus 子 agent 逐行审查" if t.get("risk") == "high" else "Haiku 子 agent 初审",
        "用户（UAT）",
    ]
    for t in tasks
]
sheet(wb, "RACI", ["ID", "任务", "R 执行", "A 负责", "C 咨询", "I 知会"], raci, [7, 34, 16, 22, 22, 12])

risks = [
    ["R1", "东财接口字段变更或限流", "中", "高", "适配器隔离 + 录制样本 + 退避", "ingest"],
    [
        "R2",
        "MinerU 在 M1 上慢 / 内存高",
        "中",
        "中",
        "原生 MPS、串行、夜间回填、Docling 兜底",
        "model_server",
    ],
    ["R3", "Docker 8 GB 内存不够", "中", "中", "mem_limit、Neo4j 小 heap、必要时调到 10 GB", "deploy"],
    ["R4", "研报盈利预测表版式多样", "高", "中", "代码解析 + LLM 兜底 + 评测量化", "extract"],
    ["R5", "跨任务接缝（各自绿、合并后红）", "中", "高", "每波合并前集成检查", "全部"],
    ["R6", "worker 越界或提交到 main", "低", "高", "pre-commit 钩子 + 目录所有权 CI", "流程"],
    ["R7", "研报版权", "低", "高", "不提交 PDF，只提交派生数据和截短样本", "全部"],
    ["R8", "DeepSeek 费用超预期", "低", "中", "pipe cost 每波记录；复杂任务拆分", "流程"],
]
sheet(wb, "风险登记", ["ID", "风险", "概率", "影响", "应对", "范围"], risks, [5, 30, 6, 6, 40, 12])
sheet(
    wb,
    "变更记录",
    ["日期", "变更", "原因", "影响的任务", "决策编号"],
    [
        [
            "2026-10-26",
            "研报元数据改用东财 JSON 接口",
            "akshare 丢字段、预测按当前年份重排",
            "ingest, signals",
            "X07",
        ],
        ["2026-10-26", "分析师主键改为东财 author 编号", "SAC 只在 PDF 里", "ingest, extract, graph", "X08"],
    ],
    [12, 30, 30, 18, 10],
)
sheet(
    wb,
    "周报模板",
    ["周", "本周完成", "下周计划", "风险与问题", "需要用户决定", "费用（USD）"],
    [["2026-W44", "", "", "", "", ""]],
    [10, 30, 30, 30, 20, 10],
)
out = ROOT / "planning/project-management.xlsx"
wb.save(out)
print(f"wrote {out} ({len(tasks)} tasks, {len(waves)} waves)")
