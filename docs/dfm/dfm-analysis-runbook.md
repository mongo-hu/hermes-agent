---
title: "DFM 运行数据与故障排查"
status: implementation-reference
updated: 2026-12-22
type: runbook
---

# DFM 运行数据与故障排查

[开发导航](README.md) · [安装和 doctor](dfm-deployment-environment.md)

> 当前随仓包为 Worker **3.4.2** / `dfm.geometry/v2` / bundle **2.14.0**，构建指纹以 `d2b3666e59a5` 开头。更新后重启持有旧进程的后台。跨构建处理旧快照前先保留人工修改和恢复记录，详见[部署指南](dfm-deployment-environment.md#34-已有-windows-环境升级)。

本文说明现有实现的数据入口和排查方法，不定义新的分析流程。总体流程见[主流程](dfm-main-workflow-explained.md)，常驻会话与增量编排按[会话接入设计](dfm-geometric-session-contract.md)实施。

引擎 1.13.0、旧 bundle 及 Electron 交互验收记录保留在会话文档第 10、11 节，只用于追溯对应构建。当前验收仍须记录 Hermes 源码、Worker 构建、规则发布身份和样本，不能假定用户安装目录已经更新，也不能用旧端到端通过记录证明新薄钢 G 已被消费。

遇到 `geometry_schema_bundle_invalid`，先比较实际配置的 EXE `capabilities` 与 `tools/dfm/runtime/process.py` 的版本要求，再核对配套 Schema。应安装同版完整运行目录，不通过降低版本校验、改写能力输出或 fallback 绕过。

排查识别耗时时，在后台日志中查找 `DFM recognition project=`。`preparation` 记录外观投影预热，`parallelism.discovery` 和 `parallelism.forming` 分别记录两个阶段的并行配额。`peak_workers` 是线程名额，`peak_branches` 是顶层分支名额。小模型或外观已锁定时可能没有预热项。预算不足时 `SKIPPED` 表示留到正式成型再算。

壁厚场报 `geometry_artifact_invalid` 时，先核对所用 Worker 的 `wall_field_format` 声明和文件身份。紧凑场应含 `packed_triangles` 与 `render_samples`，展开场应含 `samples` 与 `cells`。保留原文件及摘要，检查对应面、三角片数量和编码，避免直接改写证据。

阶段结果 JSON 的原子发布会对 Windows 短暂文件占用做有限重试；持续权限错误仍返回失败并保留旧文件。不要通过忽略发布错误将运行标成成功。

## 1. 先确认排查的是哪次运行

| 标识 | 从哪里取 | 用途 |
| --- | --- | --- |
| `project_id` | 工具应答、项目 Manifest | 定位长期项目，不等于聊天会话 |
| `plan_id` | Manifest 的计划记录 | 查看实际选择的检查、输入和规则 |
| `run_id` | start／status 应答 | 定位此次执行、日志与制品 |
| `snapshot_id` / 拓扑及网格身份 | 当前已提交投影、Worker 结果和制品 | 区分识别语义版本与显示版本；S2 上完成 G 不会自动变成 S3 |
| Worker 版本／构建指纹 | 实际 EXE capabilities 与握手 | 排除源码、安装 EXE、DLL 和 Schema 混用 |
| 输入 SHA256 | InputRecord | 避免把同名文件的不同版本混在一起 |
| 本体发布身份和哈希 | Plan 与本地本体元数据 | 说明使用哪份规则，不是 Worker 几何快照 |

同一项目可以有多次运行，不能仅凭“最新文件夹”判断用户正在查看的结果。优先使用工具应答中的 ID 和 `next_action`。

## 2. 数据保存在哪里

工作区随当前 Hermes profile 的 `HERMES_HOME` 隔离：

```text
<HERMES_HOME>/workspace/dfm/
├─ ontology/
│  ├─ dfm-ontology.sqlite3       # 当前安装的规则投影
│  └─ packages/                  # 远程下载的历史发布物
├─ projects/<project_id>/
│  ├─ project_manifest.json      # 状态检查点，不一定包含最新提交
│  ├─ recovery/
│  │  └─ manifest.events.jsonl   # 检查点之后的可靠增量提交
│  ├─ inputs/                    # 已登记的输入副本
│  ├─ artifacts/geometry_sessions/<identity>/
│  │  ├─ session-recovery.json   # 已提交几何状态的恢复线索
│  │  └─ ...                    # 共享显示网格、拓扑及识别制品
│  └─ runs/<run_id>/
│     ├─ events.jsonl
│     └─ artifacts/              # G 批次、规则结果、定位、Viewer、报告
├─ tmp/
└─ .locks/
```

目录为现有实现的定位参考，不保证每次运行生成所有文件。具体位置以 Manifest 的 `ArtifactRecord.relative_path`、种类、大小和哈希为准；相对路径以项目目录解析，不以当前终端目录解析。

读取当前项目应使用 ManifestStore.load()，它从进程内已提交状态或检查点加日志恢复，不能只打开 project_manifest.json 推断最新确认。原生 OCCT 对象仅在 Worker 内存中；Hermes 内存保存其语义投影、工作流状态、受限的小型 G/判定工作表及少量制品摘要。SQLite 查询本体规则，不存本轮 DFM 会话；不依赖 Redis。Viewer 的 scene_path/topology_path 则相对于 Viewer 文件自身所在目录解析，与 ArtifactRecord 的项目相对路径不要混用。

Desktop 附件路径只是输入来源。登记后应使用项目 `inputs/` 副本和哈希，不依赖聊天临时附件长期存在。相同内容可复用，替代输入和失效计划保留追溯关系。

## 3. 现有工具如何继续运行

不要将这里的 action 名称等同于 Worker RPC 方法：前者是 Agent 工具，后者是几何进程接口。

| 工具返回的阶段 | 后续处理 |
| --- | --- |
| 有待确认事实 | 使用绑定项目与事实名的交互澄清，用户答案由程序保存；不由 Agent 猜测或直接调用 confirm_fact 代答 |
| `agent_interpretation_required` | drawing_context → 使用当前模型整理原文 → submit_observations |
| `agent_fusion_required` | fusion_context → 提议可靠关联 → submit_fusion_links；保留歧义 |
| `discovery_review_required` | 在三维界面审核／修订，使用绑定项目的确认交互；完成后遵循 next_action |
| 已具备有效 Discovery | 按 next_action 生成计划并 start；不要重复创建项目或登记同一附件 |
| `reporting` | 原格式按原 report_context/render_html 协议处理；固定 v2 格式先自动封存事实候选，再按 next_action 读取有界解读上下文并提交 v2 纯文本解读，未启用或失败时交付事实版 |
| `succeeded` | result 获取已登记的最终报告及制品 |

当前 `tools/dfm_tool.py` 的工具约束和 `service.py` 的 action 实现是调用依据。OCR／融合提交使用 Context 返回的来源 ID 和 revision，冲突时重新读取，不覆盖后来的修订。

当前外部链路由 runtime/process.py 管理 `serve --stdio`，通过 snapshots.open、features.discover、geometrics.compute 等 RPC 工作；capabilities CLI 仅供独立探测。模型及不可变快照在健康 Worker 中复用，磁盘 JSON 本身不能恢复原生 OCCT 对象。进程退出后，Hermes 根据已提交恢复状态重新导入并重建逻辑状态，旧进程句柄不能直接使用。

## 4. 用哪些文件回答哪些问题

| 数据 | 回答的问题 |
| --- | --- |
| ManifestStore.load() 的已提交投影 | 当前项目输入、确认事实、特征审核、Plan、Run 和 Finding 是什么；磁盘检查点需加恢复日志 |
| Plan／Run 的 `plan_snapshot` | 当时固定了哪份输入、规则、参数和计算操作 |
| Plan 的片段及 G 批次结果 | 发送了哪些 Feature/G/context，结果绑定到哪些来源片段 |
| `events.jsonl`、Run 进度与错误 | 执行停在哪个阶段，是否完成／取消／失败 |
| Worker 异常中的 stderr_tail、Hermes 日志 | 子进程异常、DLL、编码与消息解析故障；不保证每个 Run 都有独立 stdout/stderr 文件 |
| `geometric_results.json`、`geometric_batch_*.incremental.json` | 累计表随发布窗口更新，增量文件每次调用后保存。按同一 Run、快照和文件名解析 `model_scan_ref`，保留被引用的增量。 |
| `DFM measurement window` | `rpc` 为窗口内 Worker 调用用时，`analyzer` 含调用、校验与增量保存。两者之差可定位适配器开销。 |
| `DFM cumulative results`、`DFM batch` | 分别查看累计表写入、规则判定、Viewer 生成与项目提交。规则和 Viewer 从同一起点计时，发布可与下一窗口计算重叠。端到端耗时按起止时间统计。 |
| `evaluations.json` | 哪条规则、哪些变量、什么数值和判定结果 |
| `scalar_*.json` | 厚度、角度等局部场及有效采样 |
| `render_scene.json`、`topology_map.json` | 显示模型与 B-Rep 面如何对应 |
| `evidence_geometry.json`、`evidence_records.json` | 问题与几何位置、测量、图片的关联 |
| Viewer 制品 | 前端显示哪些特征、问题和高亮；种类及路径看 ArtifactRecord |
| HTML Runtime、`llm_content.jsonl`、`report.html` | 报告输入、Agent 内容与最终 HTML；报告未完成时不保证均存在 |

JSON／MD／PPTX 等其他交付以实际登记的 artifact 为准。不要依赖固定图片数量或旧文件名，也不要将未登记的中间文件当作正式结果。

### 增量计划的诊断补充

G 片段记录所需确认组、参考关系、输入和状态；几何修订产生替代片段，不改写已派发片段。已启动 Run 在确认或输入提交后自动重新规划和续算，只影响依赖闭包；等待某个局部方向不占用执行线程，也不阻塞其它就绪 G。历史结果保留，但当前规则与 Viewer 只选择未被替代片段的有效结果。InputRecord、PlanRecord、RunRecord 的完整字段以 tools/dfm/contracts.py 及对应 Schema 为准。

Viewer 的 issues[].triangle_refs 可缺失：只有面级 geometry_refs 时应展示范围定位，不能声称精确局部高亮。图片预算不等于问题数量，未出图或未进入渲染预算的问题仍应保留在业务统计中。

## 5. HTML 为什么还没出来

`runtime/jobs.py` 准备确定性结果与 HTML Runtime；Agent 通过 `report_context` 的 `context_records` 分页取得完整编辑输入和 `required_issue_ids`（每页不超过 6500 字符，按精确 `next_call` 读至 `context_complete`）。编辑投影保留数值、判定、覆盖缺口、问题身份及全部图纸注释；逐面显示证据转换为数量与归属分类，完整 Runtime 仍由 HTML 渲染器读取。游标绑定项目、run 和原始 Runtime 内容，报告变化后必须重新读取。提交内容后，`service._render_html` 校验问题 ID 并将渲染交给 JobManager。

上述问题全文编辑流程适用于原报告格式。新建独立注塑分析默认使用 `dfm-html-runtime/v2`，根据封存的 `dfm_report_input` 自动生成事实报告。无需在 `config.yaml` 中手动开启 `dfm.report.enabled`。若已有 `false`，重载后台后仍使用原格式。需要恢复默认时删除该键或改为布尔值 `true` 后重载。开关不改变已有 Plan 的格式。遇到 `report_catalog_missing` 时，请核对规则源和固定版本，同步含风险分类的已批准规则包后再新建分析。可选解读复用现有 Agent 的 `report_context`/`render_html` 交换，不新增模型客户端或工具。v2 不接受旧版问题全文内容。数据边界见[固定规则与报告输入](dfm-rule-catalog-database-design.md#82-一次分析固定什么)。

桌面测量条显示步骤、进度与用时。Worker 提供当前对数、候选总数或面号时，长步骤会同时显示明细。查询较慢时保留上次确认的进度，执行任务结束并释放名额后才显示已取消。每个运行时默认只测一个件。进入报告阶段后可开始下一个分析，报告按队列逐份处理，等待 AI 时也不占测量名额。

新版事实构建从本次启动起使用 `dfm.runtime.timeout_seconds`（默认900秒）。在私有子进程中完成公开内容投影、独立证据图片、实际字体子集、统一页计划和 PDF；渲染期间不持有清单写锁。输入与候选的大小、摘要、Run/Plan 归属不符时明确失败，不能当作普通缺图或 AI 失败降级。内部诊断留在候选目录，不进入交付 HTML。

`dfm.report.ai_enabled` 默认 `true`，仅影响可选 AI 解读；设为 `false` 后有效事实候选登记即可收尾，报告显示“AI解读未启用”。启用时先登记可打开的事实版。AI 失败或超时时，优先复用已有的对应回退候选，缺少时按封存事实与相应说明重新排版。登记完毕才启动唯一 `dfm.report.ai_budget_seconds` 总预算（默认180秒），覆盖读取上下文、Agent 生成、渲染与最终清单提交。该预算不会因翻页、提交或浏览器启动而重置。没有 Agent 响应到期属于真实超时，不能写成未启用；明确失败则进入事实回退流程。

提交解读后按 `next_call` 等待报告完成，已提交的上下文不会再次开放。v2 `report_context` 返回 `dfm.report-editor/v2` 的有界 `context_records`，每页不超过6500字符。按 `next_call` 读至 `context_complete`；游标绑定固定事实，`remaining_seconds` 是当前剩余预算。上下文含全量类别、覆盖与缺口，以及按规则/适用上下文/判据/单位分组的摘要；每类别仅取固定顺序前3个代表问题并明确样本属性，不按跨量纲“最严重值”排名。`render_html` 提交 `dfm-html-llm/v2`：类别使用公开 `category_number`，类别与总体 `summary` 各为最多3段 `{text, evidence_issue_numbers}`。只接受纯文本解读；事实、条件、阈值、分类、人工备注和行动项不由 AI 改写。无效段落丢弃，所有段落无效时交付事实版；无法生成时可提交 `status=failed` 立即收尾。生成文字固定标识“AI生成，未经工程确认”。

AI 渲染使用独立候选路径及可终止子进程；超时仲裁不排在 AI 渲染后面，也不等待它退出才交付已就绪事实。最终清单事务再次检查 Run 状态、输入身份、取消与截止时间；在截止前渲染完但提交过期仍采用超时事实版。最终 `report_html`/`report_pdf` 登记成功才完成 Run，迟到结果不能覆盖成功或取消终态。离线编辑、另存及 PDF 导出不延长 Run 生命周期。

程序退出与明确取消分开处理：退出保留中断的 REPORTING；重新启动时，只有有效输入就重建事实版，已有完整有效事实候选则校验后直接收尾，不重新计算几何。所有恢复路径都不打开 AI 等待窗口：仅有输入时，本次重建禁用 AI 并直接事实收尾；已登记 AI 回退候选的中断任务使用“生成失败”事实版。恢复标识只在调度调用中传递，不写入新的可变状态文件。恢复在清单事务内独占认领，其他进程仍存活时不重复构建；已成功、已取消的 Run 不恢复。明确取消立即持久化终态，迟到结果不能覆盖。没有填完必需条件的 Run 仍按现有流程等待输入，不为取得报告而强制完成。

回退保护版本 C0 只保留报告元数据与旧流程，不支持 v2 执行、生成或恢复。遇到 `report_version_unsupported` 时保留选中 Plan/Run，使用支持其固定格式的已验收版本继续，或由用户明确取消；不要删除元数据后送入原渲染器。此保护只作用相关计划，不妨碍旧计划和已完成报告阅读。

新版计划可通过既有 `dfm_analysis` 的 `plan` 操作传入 `report_display_name`。`report_display_name_too_long` / `report_display_name_invalid` 要求调整显示名后重新创建计划；不修改源文件名或截断用户名称。缺字先由本机系统字体补齐，再按实际布局测量。测量使用 Playwright 配套的无界面 Chromium，不依赖桌面 Electron；总预算8秒。浏览器或其依赖不可用、启动失败或超时，采用48号最多60字、36号最多100字的保守判断，不因此卡住分析创建；判断方式、原因、耗时及补字情况固定在 `report_metadata.display_name.preflight`。受控字体损坏或身份错配仍明确报错，不能伪装成普通环境降级。旧计划读取不启动浏览器重新测量，报告号由唯一输入首次物化分配，不使用封面测量占位。

最终报告的分页与 PDF 仍需可用的受控 Chromium，以及 DFM 可选依赖中的固定 fontTools/Brotli。每份报告按实际文字、3500一级常用汉字及必要符号生成静态 WOFF2 子集，待最终字体和图片加载后才测量分页；全量测量字体和字体源不嵌入交付 HTML。部署验证应在隔离环境核对配套依赖与 Playwright 浏览器缓存，不修改其他运行树共享的环境。

新版离线报告允许编辑类别页的已生成解读、人工备注，以及综合说明的已生成解读、人工备注、行动项；工程事实和未生成解读的说明保持只读。文字为纯文本，中文输入结束后重排；长文字完整续页，页码引用随页计划刷新。修改 AI 文字保留“AI 生成 · 人工修改 · 未经工程确认”标识。报告内“另存 HTML”、新版桌面预览的“保存”及工作台的“另存报告”都读取当前已编辑文档，选择新文件名后保存完整单文件。取消不增加本地修订号；无内容变化的重复保存也不增加。仅支持下载的浏览器需在下载完成后确认，不能把触发下载当作成功。保存后的修订号不代表工程批准，也不修改原 Run、原报告或工程审核状态。

工作台顶栏与报告自身另存入口在整理、序列化及写入确认期间显示“正在另存…”，并禁止重复点击；导出的 HTML 不保留忙碌状态。成功确认只更新保存基线，不再重排整份报告。大型报告序列化可能持续数十秒，提示不是完成证据，仍需重新打开保存文件核对。

类别判定图在全貌下未通过不超过12处时始终显示编号点，必要时增至最多4层，不因通过点多改为柱。超过12处按数值分段画柱，屏幕可放大/平移；放大后的有限图高才允许容纳不足时保留柱。三位问题号使用加宽圆角标记，聚合点与柱均支持悬停高亮。打印、PDF和另存均恢复全貌。标注只调整发生冲突的位置，并优先选择距锚点最近的可用位置；工程判定与定位锚点保持不变。

报告的总览支持类别/状态联动，可信位置才带动模型取景；三维资源不可用时继续使用静态图。卡片环由问题页或工具栏主动打开，按实际问题卡及续卡顺序浏览，关闭恢复阅读位置与焦点。暂时的筛选、相机、卡片环和主题不写入另存文档；白黑两套主题共用页计划。使用报告的“导出 PDF”或 Ctrl+P 提交所有编辑并等待排版，默认白色，可选黑色；提示框中“继续打印”会再次提交最新编辑。浏览器原生菜单直接打印无法等待尚未提交的异步重排，应使用报告入口。打印对话框取消及 `afterprint` 事件均不是导出成功证据。复验须重新打开实际保存的 HTML/PDF，核对文字、页数、字体与定位。

文件大小按最终单文件 HTML 的 UTF-8 字节（包含 Base64）测量。超过50 MiB依次去重和清除未使用资源、降低经过可读性保护的模型图片档位、移除可选附录补充视角；有效三维模型、必要事实、定位图和字体始终保留，不因文件大小移除三维。仍超过100 MiB提示大文件并允许交付。资源档位首次生成后固定，离线新增备注不触发重新降档；具体降档说明进入报告及渲染核验记录。历史已省略三维的报告不自动改写，需要恢复时从同次分析固定数据导出独立副本，保留原报告和用户编辑，不重新计算几何。PDF继续使用静态图，单份报告最多一个活跃WebGL实例。报告内容/页计划校验不一致时允许阅读，停用编辑和 PDF 导出，不能作为可编辑原件使用。

```text
确定性结果就绪 → reporting → report_context → Agent 整理内容
  → render_html 接受任务 → 后台渲染 → 登记 report_html → succeeded

v2：封存输入 → 事实候选登记 → 可选 AI 单一预算
  → 合格解读在截止前提交，或选择已就绪事实候选 → 原子登记 HTML/PDF → succeeded
```

- 一直在 reporting：先看 next_action，区分正在等待 Agent 内容、队列中还是渲染中；不要重建项目。
- `report_content_invalid`：原格式中的 issue_id 必须与 required_issue_ids 完整且唯一地对应；v2 只提交有界解读结构，不能混入问题事实、HTML、人工字段或未经依据的数值。
- Playwright／Chromium 不可用：按部署指南在启动 Agent 的同一解释器检查 `html_report.ready`。
- Worker completed 不代表报告完成；HTML 场景需要有效 report_html 登记后才算最终完成。
- 问题与已有高亮应先于报告发布；HTML 慢不能作为前端不展示问题的理由。

## 6. 问题数量和三维高亮如何核对

问题来源是未通过的业务 Check，不按技术指标数量或严重度计数。核对 `dfm_report.json.stats.issue_type_counts` 与 Viewer 的同类统计；未评估、失败计算和未覆盖项不能伪装成通过。

```text
Finding／issue → evaluation_id → 规则与 Operand
  → Measurement／ScalarField → 几何证据
  → topology_map + 匹配网格 → Viewer／HTML
```

只有范围证据时是初步定位；有合格的局部证据后才能声明精确区域。参考对象参与公式不代表参考对象本身违规，不能把参考主壁全部标红。报告实时三维中，同一网格三角形、同一种定位颜色只绘制一层，选中项优先，未选项保持淡色；多个结果共用范围时仍保留全部独立结果和拾取入口，不靠重复叠色表示问题数量。不同面配对可能同属一个部位，点击时仍按各自固定范围取景。

判定分布中的灰点允许按屏幕距离合并；点数不等于通过处数。悬停合并灰点显示所代表的通过处数及显示值或范围，单点保留部位与实测提示。缩放或改变图宽会重新分组，但不得改变判定统计，也不能给通过点分配未通过问题号。

高亮不一致时，依次检查输入哈希、拓扑快照、显示网格快照、evaluation 关联和证据版本。面引用可映射到当前网格，旧 triangle_refs 不能直接套用新网格。静态截图也不能证明交互式定位正确。

识别 Viewer 的文件名为 dfm_discovery_viewer.json，预览/分析 Viewer 使用 dfm_viewer.json；当前 Electron 弹窗入口支持这两种名称并检查内容协议。若三维侧栏正常但识别结果弹出返回 invalid_viewer_manifest，应确认 Electron 主进程已重新打包，而不是只更新 Python。真实窗口验收命令见会话文档第 10.15 节。

## 7. 常用排查命令

在启动 Agent 的同一环境、同一 profile 下执行。PowerShell 中只读取实际记录指向的项目：

```powershell
python .\hermes dfm doctor --json
$dfmProfileRoot = if ($env:HERMES_HOME) { $env:HERMES_HOME } else { Join-Path $env:USERPROFILE '.hermes' }
$dfmWorkspaceRoot = Join-Path $dfmProfileRoot 'workspace/dfm'
Get-ChildItem -LiteralPath (Join-Path $dfmWorkspaceRoot 'projects') -Directory |
    Sort-Object LastWriteTime -Descending | Select-Object -First 5 FullName, LastWriteTime
python -c "from tools.dfm.project.manifest import ManifestStore; from pathlib import Path; print(ManifestStore(Path('<实际项目目录>')).load())"
Get-Content -LiteralPath '<实际Run目录>/events.jsonl' -Encoding UTF8
```

doctor 检查环境和能力，不证明某个 STEP 的工程计算已通过。先核对实际 EXE 的 bundle/build 身份，再核对项目采用的快照和结果来源；远程规则同步是否成功另查安装身份。

## 8. 失败与恢复

| 现象 | 先检查什么 | 处理原则 |
| --- | --- | --- |
| OCCT unhealthy／dependency_missing | 实际 EXE、运行库、Capability 和 stderr | 修复明确的后端依赖，不静默切换 PythonOCC |
| 规则数量少或没有更新 | endpoint、组织／工艺、pinned_snapshot_id、同步日志与安装身份 | 下载成功不等于已选中并安装；同步细节见规则契约 |
| 识别无结果或部分失败 | coverage、目标范围、诊断 | 未完成不等于数量为零，不直接认定没有风险 |
| 计划失效或输入改变 | revision、输入哈希、失效原因与受影响操作 | 按工具生成新计划或运行，不改写已完成结果 |
| 计算失败／取消 | Run 错误、events、stderr、已登记制品 | 保留诊断；部分文件不当作完整分析 |
| 报告失败 | reporting 阶段、内容校验、浏览器日志 | 从有效输入重试报告，避免无关几何重算 |

会话句柄过期时由进程池续租或按已提交恢复状态重建；重建失败应明确报错。人工修改存在 pending 意图而项目尚未提交时，不能采用 Worker 最后返回的分支。详细恢复和局部 stale 约束见会话文档第 10 节。

## 9. 数据保留与维护

输入、Manifest、历次 Run 和已登记制品是项目数据，不随聊天关闭而删除。临时文件清理由既有保留策略管理；不要手工改写运行中的 Manifest、事件或制品。

路径、状态和产物变化时同步更新本手册，并用真实 Run 核对。客户模型和日志可能包含知识产权，应限制访问、脱敏并按项目保留策略备份。

## 缓存容量与结果完整性排查

Worker 的 G 缓存按字节预算淘汰。查看 Worker 响应的 `diagnostics.cache`，按缓存类别核对命中率、淘汰次数和超限跳过次数。Server 的 256 条上限针对活跃及历史 Job，满载时先清理已终结任务。Hermes 应及时消费终态并提交完整结果，缓存淘汰不会截断已提交的测量结果。

发现结果数量少于预期时，依次核对：

1. 固定的计划片段中，实际就绪且去重后的 Feature/G/有效 context 是哪些；待确认、缺输入和被替代项单独统计。
2. 各已完成批次是否为每个请求项保留状态；unsupported、not_applicable、missing_context 等不能直接省略。
3. geometric_batch 与累计 geometric_results 是否按身份汇总，是否只保留了最后批次；不要用 result_cache_hits 或缓存条目数判断结果总数。
4. 对应的源场、拓扑、网格和证据文件是否仍可读取并通过哈希校验；缓存淘汰不应删除仍被引用的文件。
5. 最终 result_manifest 是否选用了全部当前有效绑定，并列出未完成项；缓存未命中只影响是否重算，不代表业务通过。

面归属索引是 Worker 私有派生缓存，不要求从普通快照响应或项目归档中找到它。Hermes 的正向语义投影、用户修订日志与输入身份才是恢复依据。计算前后的语义快照可以相同；新增 G 结果、Job 进度或报告本身不要求产生新 Worker 快照。

当前一个 Worker 的识别／成型／计算 Job 共用执行线程，多个任务就绪不代表同时计算。性能排查需分别记录排队、导入、识别、求解和报告耗时；OCCT 分析网格内部并行与 Job 并行分开观察。源码及访问示例见 Worker 会话文档第 3.4、3.7 节，系统验收见[框架联调清单](注塑件%20DFM%20特征识别与几何计算开发任务清单%20V1.0.md#单轮会话框架联调验收)。
