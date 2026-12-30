# Hermes：Geometric 契约接入与模型会话管理

> 当前随仓 Worker **3.4.2** / `dfm.geometry/v2` / bundle **2.14.0** 使用纯 OCCT 后端。本构建声明 11 个特征类别（含派生类别 `isolated`）和 60 项几何指标，支持圆孔和槽的孔芯测量、一般孔指标，以及通过 `review_approvals` 传递已采纳的方案和外观标注。共享指标 `G_HOLE_BOTTOM_THK` 在圆孔上默认测量孔芯底厚，在异形孔上默认测量材料底厚。显式指定 `measurement_mode=material_bottom` 时按材料底厚处理，不参与薄钢分组。环境升级见[部署指南](dfm-deployment-environment.md#34-已有-windows-环境升级)。

旧规则使用 `G_HOLLOW_BOSS_HOLE_BOTTOM_FILLET_R` 时，Hermes 优先使用同名能力。若 Worker 仅提供 `G_HOLLOW_BOSS_FILLET_BOTTOM_R`，且明确支持 `fillet_location=hole_bottom`，Hermes 会带上该参数请求孔底内圆角。缺少此选项时报告能力不足，避免误用外根部圆角。

2026-12-22 更新。当前流程为“一轮识别、统一快照、面归属索引、按组确认后计算”。总体流程见[DFM 主流程](dfm-main-workflow-explained.md)，本篇负责 Hermes 的调用、缓存、确认和计划实现。

引擎 1.12.0 / bundle 2.3.0 的旧联调记录保留在第 10 节，1.13.x 的单轮改造记录保留在第 11 节，第 14、15 节记录后续能力和编排演变。历史通过记录只适用于对应构建；当前包、外部安装和开发构建分别核验，不能仅由相同引擎版本号推定能力相同。正式规则消费范围见[发布与消费核对](dfm-rule-catalog-database-design.md#9-实现核对与迁移边界)。

[开发导航](README.md)

### 识别与壁厚场接入（2026-12-22）

- 单轮发现和主成型按快照依赖顺序提交。Worker 在各阶段内部调节并行度，Hermes 在识别诊断中保留 `preparation` 与分阶段的 `parallelism`。调用与恢复边界见第 4.1、4.4 节。
- `pad` 仍在公开特征类别中。归并到主体壁的凸台随主壁计算，随包 Worker 已移除独立的 `G_PAD_STEP_HEIGHT` 和 `G_PAD_THICKNESS_RATIO`。历史规则引用这两个 ID 时应核对能力，不能用其他测量值替代。
- `analyzers/occt.py` 仅在实时能力声明 `wall_field_format=packed-v1` 时向 `geometrics.compute` 请求紧凑壁厚场。缺少该能力或没有可用显示网格时，仍支持 `samples` 与 `cells` 展开格式。
- `geometry/wall_field.py` 校验 `packed_triangles` 与 `render_samples` 的编码、数量、映射和证据。定位或报告需要逐三角片数据时才在内存展开，原制品和摘要保持不变。三角片显示值与代表采样点的物理厚度分别读取。

### 大模型批次消费与进度（2026-12-16）

- 一个计划冻结各 Worker 快照完整的 `snapshot_review_approvals` 台账，各批次传递同一份确认信息。片段仍只记录自身依赖，用于局部失效；不能把单片段的局部确认集合当作整个模型的确认状态。
- 只有快照、上下文及冻结确认台账一致的任务可以合批。批内完成百分比映射到该批在总计划中的范围，避免首批完成就显示整个计算已到 70%。
- 规则评估在单次冻结输入内索引指标、上下文、计划片段和测量实例；跨评估不复用查询索引。特征归属、来源片段、缺失值、外观规则与聚合条件仍按原规则校验。
- Worker 的阶段、内部 `phase` 和心跳保留在后端日志。薄钢扫描额外记录已处理面片对数及当前两面编号；全局扫描超时必须作为计算失败消费，不能因 HTML 可生成就视为完整验收。
- Worker 的薄钢扫描按快照复用成功或超时状态，避免后续批次重复启动同一次已超时扫描；取消后允许重试，未完成值不能伪装成成功结果。算法筛选与缓存细节由 Worker 仓库的 `docs/gap-width-analysis-design.md` 维护。
- Worker 内部最多使用 8 个线程，按源侧面独立推进薄钢测量，主线程统一发布进度并按固定顺序合并。2026-12-16 起，`geometrics.compute` 和 `fields.prepare` 采用可取消、无固定时间截止的执行策略；Hermes 同样不对这两类 Job 使用 `job_timeout_seconds` 自动取消。用户取消仍生效，状态查询、续租和进度持续运行。指标等待中的暂时性状态查询/续租超时会重试，不重新提交计算；Worker 崩溃、断开及真实计算失败仍正常报告。其他几何任务继续使用原等待预算。

## 1. Hermes 的职责与改造范围

Hermes 负责决定“检查什么、需要算什么、结果是否符合要求”；OCCT Worker 负责识别结构和计算客观几何量。

| Hermes 负责 | 交给 Worker |
| --- | --- |
| 保存上传模型，关联聊天和 DFM 项目 | 加载 STEP，持有实际几何对象 |
| 查询 Feature → Check → Geometric 和规则 | 识别特征，保存内部部位和几何关联 |
| 确认材料、方向等必要输入，固定分析计划 | 按特征和 G ID 选择部位、执行算法 |
| 去重计算需求，管理进度、取消和恢复 | 复用模型与计算资源，逐 G 返回结果 |
| 执行规则，发布问题、定位和 HTML 报告 | 提供数值、测量点、面引用及采样数据 |

`occt.py` 与 `feature_recognition/occt_cpp.py` 现通过项目归属的常驻会话共用 Worker、模型快照和恢复记录；预览、识别、修订与测量不再各自启动短命分析进程。

开发阶段直接切换新契约，不增加旧协议适配器、字段别名或静默 fallback。不修改 Mold 数据库，不自动删除或转换已有项目和运行产物。

## 2. 共同契约与 Hermes 的使用方式

### 指标阶段自动薄钢收尾（2026-12-03）

Hermes 已接入正式 G 校验及现有规则求值链路。计划仍声明 Check 依赖的薄钢 G，与其他指标合并到正常 `geometrics.compute` 批次，不增加专门的薄钢 RPC。同一快照还有未完成的 ready 片段时 `finalize_phase=false`，最后一个就绪批次为 true。Worker 在普通计算之后统一扫描，显式 G 消费与自动收尾共用一次结果，不重复求解。待审核、待输入片段不无限阻塞独立计算；Worker 检查薄钢自身需要的完整识别覆盖。

Worker 在该批普通指标结束后、任务完成返回前自动扫描，进度通过原有 JobManager/Worker 通知传递。`results` 保持请求项覆盖，`automatic_results` 使用标准 Geometric 行并直接采用规则包 ID：

| feature_kind | 最小间隙 t，mm | 同处局部高度 H，mm |
| --- | --- | --- |
| main_wall | G_WALL_SPACING_WID | G_WALL_SPACING_HEIGHT |
| rib | G_RIB_SPACING_WID | G_RIB_SPACING_HEIGHT |
| hollow_boss | G_HOLLOW_BOSS_SPACING_WID | G_HOLLOW_BOSS_SPACING_HEIGHT |

每条局部缝隙的两行以相同 `quality.measurement_instance_id` 配对。H 取同一测量截面的局部高度。[/20 设计](dfm-thin-steel-rule-alignment.md)以实际底面至连续窄段终点为准，缺 H 时禁止补用整根筋高或柱高。t ≥ 10 mm 不保留逐条数据。未完善的凸台、普通柱、卡扣、其他增材暂不发布对应间距 G，其他结果场景后续处理。两类结果分别校验，不为自动行伪造已执行请求或业务规则绑定。

`geometry/automatic_results.py` 按类别校验外部缝隙的宽/高二元组及下述孔/槽自身三元组，并核对实时能力、模型、快照和单位；10 mm 边界仅适用于外部缝隙。不接受未发布 G 或跨类别拼接。自动行按快照保存到 Run 的 `geometric_results.json.automatic_results`，阶段状态保存为 `postprocessing`，增量批次和追加过程保留各快照数据。

规则消费走既有绑定：计划已声明的 G 从 `results` 生成带真实 `plan_fragment_ref` 的测量，交给 EvaluationCase 按 `measurement_instance_id` 配对，再生成判定和问题。`automatic_results` 保存全快照的自动事实，不重复生成同一问题，也不为未计划的特征编造 Check。复用同一快照时命中扫描缓存，新修订快照重新计算；deferred/partial/failed 仍不能当成无风险。

当前验证：67 项 Python 测试、25 项 Desktop 分组流程测试通过。新增真实 STEP 样件均为 1.2 mm 间隙，局部高度分别为 2 mm 和 8 mm，按硬钢分段规则分别通过和失败；一次 RPC、一次模型导入、宽高配对、单一问题和重复扫描缓存均已验证。使用安装目录 EXE 重跑相关端到端文件，12 项用例通过，未设置测试专用 Schema 路径。Python 测试统一通过 `scripts/run_tests.sh` 执行，`DFM_GEOMETRY_E2E_EXECUTABLE` 可指向实际安装的 EXE。此前 52 项为改名前记录，不混入本轮计数。

### 薄钢定位与物理区域展示（2026-12-07）

孔/槽自身的补充接口及消费规则见下节；本节 `gap_region` 为外部缝隙身份，`core_region` 为孔芯身份，两者不相互冒用。

薄钢报告修复（2026-12-07）：报告与 Viewer 均读取 `evidence.geometry_refs`。没有标量场的薄钢结果使用 Hermes 证据模式 `geometric_witness`，`field_ref=null`，保存最窄测量线、原始拓扑及网格身份；不伪造标量场。截图红线是测量见证，黄色支撑面及对应三维高亮仍为 preliminary。

Worker 在 `quality.gap_region` 提供物理区域身份，Hermes 将 `region_id` 投影为 `physical_region_id`，按 `(source_snapshot_id, physical_region_id)` 归组未通过的判定。身份来自两侧支撑面、共同底面、成型归属和通道连通关系，不依赖最窄点是否恰好重合。相同面的独立通道、不同方向、不同审核快照继续分开；跨分面缺少连通证明时保守保留多区。旧历史记录没有此元数据时仍可按原重合见证方式展示，格式错误的新元数据直接拒绝，不静默回退。

`geometry/gap_regions.py::group_gap_issues()` 是报告与 Viewer 共用的展示投影。保留原始 `issues`、测量 ID、规则和证据；另生成 `display_issues` / Viewer `issue_groups`：

| 字段 | 口径 |
| --- | --- |
| `stats.failed_count` / Viewer `failed_evaluation_count` | 原始失败判定数，可追溯，不按展示去重 |
| `stats.issue_count` / Viewer `issue_count` | 展示问题数，薄钢按物理区域只计一次，其他问题维持原口径 |
| `stats.thin_steel_region_count` | 失败的物理缝隙区域数，区别于 Worker 扫描到的候选数 |
| `issue_type_counts` | 对展示分组统计；薄钢统一为 `thin_steel` / 薄钢问题 |
| `related_checks` | 每个关联 Check 一项；相同规则版本、判定值和阈值折叠来源列表，不同判定继续保留 |
| `source_evaluation_ids` | 全部原始失败判定 ID |
| `geometry_refs` / `triangle_refs` | 区域所有来源的支撑并集；Desktop 与 HTML 定位同一范围 |
| `gap_measurements` | 代表实例配对的 t/H 状态与数值，不把不同位置的最小 t 和最大 H 拼接 |

所有展示环节共用该分组：Desktop 列表、计数和定位；Markdown、HTML 摘要、问题页、结论和建议；Agent 报告编辑上下文和 `required_issue_ids`。编辑阶段只要求每个区域一份文案，关联 Check 的数值判定保留在上下文；服务端完整 Runtime 和溯源抽屉仍保留全部原始记录。Desktop 优先消费 `issue_groups`，并在修订失效时与原始问题一起清空，避免旧分组残留。

Worker `thin-steel-projection/6` 延续共同开口的局部 H 口径，不要求两侧等高；孔芯算法为 `hole-core/2`。当时完整运行包 59 个文件已同步，指纹 `61992abb3bcd3a8b5aed61b6ca54197650b283c9ccbd49fffe20b99ed8f5210d`，EXE SHA-256 `bbbf6ee03edbbc354b24346206362fa99848257362e8eccdbfa5b7517e94b89b`；引擎 3.4.2、bundle 2.13.0 不变。旧构建的审核快照及计划需要重新生成。Worker 字段的唯一 Schema 随运行包发布，本仓库不手抄维护第二份。

### 孔/槽自身薄钢接入（2026-12-07）

| 本体类别 | Worker 类别 | Check | 技术指标 |
| --- | --- | --- | --- |
| `hole` | `round_hole` | `C_HOLE_THIN_STEEL` | `G_HOLE_DIA_MIN`、`G_HOLE_HEIGHT`、`G_HOLE_BOTTOM_THK` |
| `slot` | `irregular_hole` | `C_SLOT_THIN_STEEL` | `G_SLOT_WID_MIN`、`G_SLOT_HEIGHT`、`G_SLOT_BOTTOM_THK` |

映射由 `ontology/catalog_contract.py::catalog_feature_kind()` 完成，依据当前规则包“圆孔归 HOLE、非圆孔归 SLOT”的定义；不改写已发布包、数据库内容或哈希。复杂异形孔可以匹配槽检查，但超出当前几何求解范围时必须保留 unsupported，不能当作通过。

圆孔使用自身轴线，无额外方向 context；槽使用已确认的主/局部方向。计划按真实 Feature 和正式 G 编制，三项宽/深/底厚共享测量实例。原有 OR-of-AND 判定表达式照常执行，不在 Agent 重写 0.8 mm 或 2/3/4/6 分支阈值。

普通请求结束前自动计算孔芯事实，放入 `automatic_results`，不额外发起孔芯 RPC。`diagnostics.hole_core` 保存到 `postprocessing[snapshot_id].hole_core`，与既有外部缝隙阶段的完成状态分开读取。只对计划中的结果执行规则，自动副本不重复生成问题。

自动结果校验要求完整三元组、有效能力、同一快照、mm 和有限数值；底厚允许 0，但必须声明 `hole_type=through` 及已验证通孔的零值定义。宽和深不得为 0，孔/槽自身不采用外部间隙的 10 mm 筛选。

Worker 的 `quality.core_region` 映射为展示 `physical_region_id`，`core_section` 提供横向见证线，按快照隔离。报告和 Desktop 继续共用区域分组，文案使用孔径/槽宽、孔深/槽深及底厚；一个孔芯触发多条规则仍只显示一个区域。无标量场时复用测量线截图，不伪造面片数值场。

证据制品的可选 `witness_kind=core_width` 用于区分孔芯横向尺寸与 `gap_width` 外部净距，截图标题和图例分别呈现。区域消费校验 G 与孔类别匹配、身份互斥及有效轴线，避免不同类型数据串用。

原生算法与唯一 Schema 由 Worker 仓库维护。矩形槽使用快速路径，多边形、L 形及平面拔模槽使用底部有效截面；反拔模补充端部截面，曲面在多个高度及局部窄处加密。算法边界详见[规则核对清单](dfm-thin-steel-rule-alignment.md#5-圆孔槽自身规则与测量)。

同一特征可以返回多个局部三元组。Hermes 按 `(feature_id, measurement_instance_id, snapshot_id)` 配对三个 G，再独立执行规则；不能把一个区的宽度与另一个区的高度混用。`core_region` 标识完整物理孔芯，多个局部实例仍可在 Desktop/HTML 中显示为一个孔芯区域并保留全部判定。自动事实只归档，不重复执行规则。

`core_section.section_policy` 区分底部有效截面和补充截面，`section_projection_mm` 记录截取位置。真实槽深不减去截面避让容差；槽底圆角以实际相切证据确定有效侧壁起点。Worker 的算法版本为 hole-core/2，物理区域身份格式仍为 hole-core/1，不新增公开 G 或另一套本体编号。

曲面、斜底或预算不足时，Worker 保留已验证局部数值，并另返回 `_coverage` 实例的三个 unsupported 行。Hermes 保留这些未完成判定，不能仅因其余局部通过就把整个特征写成合格。自动三元组校验同时检查核心区域、测量线与方向一致，槽宽值须与真实测量线长度对应。

### 一般孔指标按加强筋通用链路接入（2026-12-11）

本节区分消费端适配、调试 Worker 和正式随仓运行包；不能把调试模型出值视为正式规则已发布。

沿用加强筋的处理方式：Worker 注册 G 并计算几何；Hermes 从实时 capabilities 建立绑定，按审核后的规则编制计划，保存完整结果与证据，再执行规则和生成报告。不在 Python 重写孔几何算法，不添加 Worker 私有算子映射，不修改本地只读规则副本。

| 调试 Worker 的 G | 测量对象／接入要求 |
| --- | --- |
| `G_HOLE_BOTTOM_THK` | 排除孔底过渡圆角后的底厚；与正式孔芯薄钢三元组使用同一 ID，合并实现必须保留三元组实例和证据契约 |
| `G_HOLE_DRAFT` | 孔壁有符号拔模角；孔轴及可用倒扣退出方向由 Worker 解析，消费端遵循实时 `direction_modes`，不强制注入主方向 |
| `G_HOLE_WALL_REF_THK` | 孔邻近主体壁参考厚度；复用参考 G 的计划及结果链路，不在展示抽样中重新统计 |
| `G_HOLE_SPACING_MIN` | 当前调试实现为孔轴横截面的材料净距；正式发布前核对审核后的工程定义，不能仅按名称认定等同于整件投影外轮廓距离 |
| `G_HOLE_TO_HOLE_MIN` | 当前快照中独立孔之间的最小净距；完整清单依赖服从 capability，不额外继承筋交汇指标的清单条件 |
| `G_HOLE_DIA` | 孔最小直径／净宽；不自动别名为正式薄钢 `G_HOLE_DIA_MIN` 或 `G_SLOT_WID_MIN`，三者口径及实例配对分别验收 |

上述通用孔 G 声明 `feature_kind="*"`、`applicable_feature_kinds=["round_hole","irregular_hole"]`。`geometry_binding_index()` 保留并校验列表；`LocalOntologyStore.geometric_scope_specs()` 和操作数编译都核对发布 Check 的全部适用类别。未声明列表的旧通配能力继续兼容；显式空列表、重复、非字符串和与固定类别冲突的列表报协议声明错误，不能丢弃后扩大适用范围。

`geometry/capability_scope.py` 共用这一解释。`automatic_results.py` 允许显式包含圆孔类别的共享底厚能力，但仍要求完整孔芯三元组、相同测量实例、真实见证线、有限值、单位及通孔零底厚证据。一般孔的单条底厚结果不能冒充自动薄钢结果；普通 G 仍使用原逐项结果保存和规则路径。

Desktop 沿用原审核及报告入口。调试网页此前添加的孔壁／孔底／参考面按钮和六项指标卡片已按用户要求撤销，不向正式 Desktop 新增这些控件。实际状态、近似性、覆盖范围和证据原样归档，不以固定零值补齐失败结果。

本次消费端验证：`test_process_adapters.py`、`test_catalog_alignment.py` 共 155 项通过；`test_automatic_geometric_results.py` 27 项通过。新增 `test_hole_metrics_e2e.py` 经真实 Hermes stdio 客户端访问调试 Worker，圆盲孔、圆通孔 2 项通过，覆盖无需外部方向、底厚／孔径解析值、数值证据和重复计算。测试统一使用 `scripts/run_tests.sh`，真实 Worker 由 `DFM_GEOMETRY_E2E_EXECUTABLE` 显式选择。旧 Worker 未声明一般孔指标时该新增联调跳过，跳过不代表已实现。使用现有随仓 Worker 重跑正式圆孔／槽的盲孔和通孔规则、缓存及报告链路，`test_hole_core_e2e.py -k native_hole_core_rules_and_report` 4 项通过；本轮合计 188 项通过。

**运行包已迁入（2026-12-11）。** 合并源码提交 `4347900` 的完整 59 文件运行包已同步至 `dfm-geometry-exe/windows-x64`，EXE、DLL、Schema 和许可证逐文件 SHA-256 一致；实时 capabilities 与随包快照一致。Worker 仍为 `3.4.2`、bundle `2.13.0`，当前构建指纹为 `7ea2f3228e142b9488ac104f1a3472dd341371a0e1d98926bb4f0fd56d30e296`，EXE SHA-256 为 `ccd75625fe1b275a8ca561629fffb9936d5fdcc8baa1b5ee54dd14e1c84359d9`。此前缺少的 `G_HOLE_DIA_MIN`、`G_HOLE_HEIGHT`、`G_SLOT_WID_MIN`、`G_SLOT_HEIGHT`、`G_SLOT_BOTTOM_THK` 均已保留，当前共声明 55 项受支持 G。

共享 `G_HOLE_BOTTOM_THK` 仅注册一次：圆孔省略 `measurement_mode` 或指定 `hole_core` 时保留正式孔芯三元组、实例 ID 与 `core_region/core_section` 证据；`measurement_mode=material_bottom` 执行一般孔材料底厚算法。异形孔默认仍为一般孔底厚，正式槽芯使用 `G_SLOT_BOTTOM_THK`。两种模式按上下文隔离缓存。发布一般孔材料底厚规则时，应通过已有操作数 `measurement_context` 明确选择 `material_bottom`，不能改变正式孔芯规则的默认值，也不修改本地只读规则包。

远端合并还将旧凸台孔底圆角 ID `G_HOLLOW_BOSS_HOLE_BOTTOM_FILLET_R` 统一为 `G_HOLLOW_BOSS_FILLET_BOTTOM_R` 加 `fillet_location=hole_bottom`；现有消费端优先直传已声明的上下文，保留旧 Worker 的专用 ID 兼容分支。功能口径保留，不将旧 ID 缺失误计为孔芯能力丢失。

本次完整候选包验收：Hermes 194 项通过（能力适配、规则范围、自动结果配对、一般孔和孔芯真实 STEP／规则／报告）；Worker 会话契约 22 项通过。迁入后又从随仓路径复测一般孔与孔芯 12 项通过，这 12 项包含在上述 194 项中，不重复累计。原生合并验证 36 个孔测试、1387 条断言的记录见 Worker 仓库；本轮未重复进行任意模型精度认证。

旧包已完整备份至 `C:/Users/admin/Documents/Codex/2026-12-07/thread-01a239ed-aefb-7530-a114-299b83359892-2/work/worker-before-migration-20261211`。本次更新随仓包及接入测试，没有强制停止或重启用户后台、清除项目、迁移人工修订或修改既有报告；正在运行的后台须正常重启后重新加载消费端代码。旧构建快照遵循现有同构建恢复约束，含人工修订的项目不能直接删除恢复记录。

### 2.1 文档和接口如何维护

两仓库的文档按职责分别编写，不要求全文相同：

| 内容 | 维护位置 | Hermes 的要求 |
| --- | --- | --- |
| G ID 的工程含义、适用部位与取值方法 | 本体规则库 | 使用发布的权威 G ID，不另建 Worker 专用 ID |
| 方法、字段、状态和消息结构 | Worker 仓库 `docs/dfm-geometric-session-contract.md` 第 2 节 | 按同一约定构造请求、校验结果 |
| 可执行契约和联调样例 | Worker 仓库 `schemas/` 及契约测试样例统一维护并随版本发布 | 固定所接入的契约制品版本，运行消费端契约测试 |
| 客户端、计划、规则、Viewer 和报告接入 | 当前 Hermes 文档 | 由 Hermes 实现和验证 |

主契约为 `dfm.geometry/v2`。Worker 仓库发布的 `schemas/session-v2.schema.json` 是会话可执行契约的唯一来源，Hermes 当前要求 `2.14.0` Schema bundle，具体能力以实际握手声明核对；双方确认公共接口变更后更新同一套定义和样例，不在 Hermes 手工维护另一套近似协议。

契约版本用于校验通信格式；引擎构建及依赖指纹用于追溯与缓存。不能只检查 EXE 版本号，也不能以两篇说明文档的内容哈希相同作为兼容证明。

### 2.2 Hermes 保留哪些标识

| 标识 | 在 Hermes 中的用途 |
| --- | --- |
| `project_id` / `run_id` | 项目与一次分析的记录，不作为 Worker 的计算对象编号 |
| `check_id` | 业务指标，如带孔 BOSS 柱“柱壁”；留在规则与问题处理层 |
| `snapshot_id` | Worker 返回的模型及特征状态编号，用于后续识别、修订和计算 |
| `feature_id` / `feature_kind` | 快照内的具体结构及其类别，例如 `BOSS_0007` / `hollow_boss` |
| `geometric_id` | 两端统一的技术指标 G ID |
| `forming_scope_id` | 快照内的运行时成型范围，如MAIN_POS或SIDE_01；不新增本体Region概念 |
| `context` | 该G实际需要的确认输入和算法参数；方向相关项可绑定forming_scope_id与显式用户方向 |
| `job_id` | Worker 一批几何计算的进度、查询和取消编号 |
| `evidence` | 数值的几何依据，包括面、测量点、局部采样数据和对应快照身份 |

普通计算不再使用 `worker_geometric_id`、`operation_id`、`calculator_id`、`metric_id/metric_ids`、`quantity_id` 路由，也不要求构造 Region 或 `face_indices`。传输层请求 ID 仍用于匹配应答，不再为每个 G 增加 `task_id`。

本体通用表中的 `concept_id` 仍保留，值为该技术指标的 G ID；Worker 的技术指标接口称为 `geometric_id`。规则包的 `properties_json`、`qualifiers_json`、`conditions_json`、`acceptance_criteria_json` 沿用数据库设计中的名称。

### 2.3 Hermes 何时调用各接口

| 方法 | 调用时机 | Hermes 保存或处理什么 |
| --- | --- | --- |
| `capabilities.get` | 连接建立后 | 契约版本、G/Feature、scope_modes、direction_modes、requires_complete_inventory与输入要求 |
| `snapshots.open` | 没有有效模型快照时 | 新 `snapshot_id`、导入诊断、预览与拓扑映射引用 |
| `features.discover` | 单轮内按依赖识别全模型结构；后续修订按需定向重评；长任务跟踪job_id | base/结果快照、实例、关联及coverage |
| `snapshots.get` | 读取指定快照的公开语义投影 | 特征、属性、成型范围、关联、coverage；不下载 Worker 面索引 |
| `features.revise` | 用户修正特征部位时 | 新快照及修订记录，不覆盖旧 Run 使用的版本 |
| `annotations.revise` | 用户修正外观、定／动模等属性或选面时 | 新快照及属性记录，独立属性不混入 Feature.kind |
| `forming_scopes.analyze` | 单轮内分析倒扣面、滑块／斜顶成型范围及退出方向候选；长任务返回job_id | base/结果快照、候选范围、覆盖和诊断 |
| `forming_scopes.revise` | 保存倒扣／成型范围、机构候选和退出方向；成型侧属性另走 annotations.revise | 新快照及修订后的成型范围 |
| `snapshots.merge` | 校验共同base、读依赖和写冲突后合并派生结果 | 新快照，冲突返回snapshot_conflict |
| `geometrics.compute` | 计划中仍有未取得的 G 结果 | Worker `job_id` 与本地 Run/JobManager 任务的关联 |
| `jobs.status` / `jobs.cancel` | 查询或取消几何计算批次 | 任务状态；取消不等于强制结束共享 Worker |
| `snapshots.renew` / `snapshots.close` | 使用期间续租、无使用者时释放 | 快照有效性和项目当前引用 |

## 3. 常驻客户端：把多次 EXE 调用改成持续连接

Hermes 管理 `dfm-geometry serve --stdio` 子进程，通过单行 JSON-RPC 2.0 通信。预览、Discovery 和正式计算共用连接，不各自创建短命分析进程。

RPC 即“远程过程调用”：Hermes 把方法名和参数交给另一个进程执行，再接收应答。这里的“远程”可以只是本机 C++ EXE，并不要求联网。例如 `snapshots.open` 是一次调用，提交 `features.discover`、查询 `jobs.status` 又是其它调用；一次业务识别轮次可以包含多次调用，不能把 RPC 次数、EXE 启动次数和识别轮次混为一谈。

客户端需实现：

1. 启动、能力握手和契约校验；缺少 v2 能力时明确报错。
2. 持续读取应答和任务事件，独立收集 stderr 日志；不得将日志当成协议数据。
3. 按请求 ID 分发应答，按 `job_id` 更新 JobManager 的状态和进度。
4. 几何计算期间仍能发送续租、查询和取消消息，不能让等待结果阻塞整个连接。
5. 连接中断或进程退出时，将所属运行句柄标为失效并通知相关任务。

多个项目不能共用一个无归属的“当前模型”变量。Hermes 保存项目、快照及所属 Worker 连接的关联；同一模型的计算由 Worker 排队，多进程调度时请求必须发往持有该快照的进程。

会话超时、内存预算和并发参数使用 `config.yaml`，状态与缓存遵守 Hermes profile 隔离。外部 C++ OCCT 与内部 PythonOCC 保持明确的后端选择，不因接口缺失而悄悄切换。

## 4. 单轮识别、分组确认与增量快照

### 4.1 单轮入口与结果范围

模型可用且用户主出模方向已确认后，Hermes 启动一轮业务识别。全模型的主体壁、筋、Boss、孔、圆角、倒角等结构，外观与定／动模等属性，以及主方向倒扣面、滑块／斜顶成型范围和退出方向候选，都在本轮整理到同一可审核快照。

`feature_recognition/occt_cpp.py` 在 `snapshots.open` 返回的快照上一次请求所有公开特征。`features.discover` 成功后校验父快照，再把发现快照 ID 传给 `forming_scopes.analyze`，以 `MAIN` 和用户确认的主方向完成分析。`runtime/process.py` 核对两段父子关系，最终快照才进入项目审核。未实现或不确定项保留 `coverage` 与原因。

当握手声明 `recognition_preparation=recognition-preparation/1` 时，实时发现请求通过 `prepare.appearance_direction` 提前计算本次主方向的投影。`context` 保持为空，避免改变卡扣识别输入。Hermes 复用原有审核制品，不申请 web-local 的 `review_geometry`。恢复记录移除 `prepare`，正式成型方向仍保留。缺少该能力或预热被跳过时，正式成型照常执行。

不再设置“先确认倒扣范围，再识别该范围内结构”的固定步骤。倒扣范围内结构与其它结构一起识别，范围关联在本轮计算。单轮结束后可以按实际失败、人工修订或依赖变化定向重评，不是第二个必经业务轮次。

### 4.2 同一份结果，三个审核大组

| 大组 | 确认内容 | 解锁条件 |
| --- | --- | --- |
| 结构特征 | 结构实例、组成面、部位和参考关系 | G 使用的 Feature 与参考对象已确认 |
| 属性标注 | 外观、定／动模等值及作用面；型腔／型芯侧独立保留 | 相关规则所需属性已确认 |
| 出模设置 | 按 forming_scope_id 审核倒扣面、成型面、机构候选与退出方向 | 成型方案完整且方向已确认；结构审核另按其真实依赖判断 |

局部方案使用一个 forming_scope 确认组，内容指纹覆盖倒扣面、成型面、mechanism_kind、方向及实际依赖。智能体与 Desktop 共用此边界：stage_forming_direction 的 forming_scope 只保存草稿，省略字段沿用原值，draw_direction=null 明确清空方向；confirm_discovery 或 revise_forming_scopes 才提交整组确认。完整候选可直接确认，用户修改后的完整方案也可一次提交，不要求先保存草稿再确认。不再串行生成 undercut_scope、local_structure、local_direction 三段业务门禁；原局部结构引用回到已有 Feature 的结构审核，不复制实例。

各组可独立编辑、暂存和确认，无固定先后顺序。暂存方案可以缺少方向，不能确认成完整方案；已识别的候选向量不等于用户已确认。确认 SIDE_01 不等待 SIDE_02，普通厚度或尺寸也不因位于倒扣区域就自动等待局部方向。

主方向已由用户确认且与模型输入一致时，可将 MAIN 同步到 Worker，不要求重复确认整件方向。MAIN 是 forming scope，不是主体壁 Feature。

### 4.3 修订、方向确认与任务失效

接受默认结果只更新 Hermes 的审核记录，不调用 Worker 修订、不创建几何快照、不重建 Viewer。结构、属性和完整出模方案可以在同一次确认中提交；缺少成型面、机构或有效方向的方案仍拒绝确认。原快照保留识别来源和候选状态，Desktop、计划编译依据审核记录投影“已确认”状态。

计算时，计划片段固定其依赖的 `review_approvals`，随 `geometrics.compute` 传入 `forming_scope_ids` 和 `annotation_ids`。这些 ID 只表示采纳当前不可变快照已有的方案，不携带选面、方向或规则。Worker 验证对象身份及完整性后建立私有计算视图，保留原快照 ID 和几何对象，复用该视图执行后续批次；未带审核记录的请求仍按原规则阻塞。能力字段 `review_approvals: true` 表示支持此路径。实际修改选面、方向、机构或属性值，继续使用原修订接口、恢复日志和依赖失效机制。

计划另存 `snapshot_review_approvals[snapshot_id]`，固定该快照全部已采纳的完整方案。所有批次统一使用这份记录，包括普通拔模、首次 `model_scan` 和最后一批 `finalize_phase`，让 Worker 复用同一计算视图。例如孔径只依赖 MAIN，但模型出模归属还需要已采纳的 25 个局部退出机构，不能只传 MAIN。片段自己的 `review_approvals` 继续记录局部依赖，用于失效判断；同一快照的片段不因依赖范围不同而拆成许多小作业。执行中不读取项目后来新增的确认，避免改变冻结计划的含义。

指标计算的总进度按已完成计划片段占本次就绪片段的比例映射到 0～70%。单个 G、成型域或批次内部的 100% 只更新当前阶段，不表示整次分析已完成 70%；批次完成后才累计总进度，后续规则判定与报告阶段继续推进。

编辑状态与审核状态分开。Desktop 用当前草稿与打开时的内容比较，显示“未修改／已修改”；前端发送实际变化字段，Hermes 再校验差异，忽略选面顺序并归一化方向。未变化的编辑直接结束；首次接受候选必须保存审核记录，但无需修改 Worker 原对象。实际结构修订保留 `diagnostics.revision_source=user_confirmed`，供特征卡片显示“人工修改”，不能用它替代审核状态。

Desktop 确认请求使用 `compact: true`，响应 `review_update` 只返回已确认组 ID 和待确认数量。前端更新状态并复用原有几何数组；快照确已变化时才读取完整审核上下文。服务端以现有 journal 的字段补丁提交组状态、确认时间及特征状态，不序列化整组几何；恢复时保留原选面、顺序及历史。必要的检查点压缩仍可能写出完整项目文件。

批量确认与几何编辑分别校验。确认请求必须明确列出 `review_group_ids`；若排队期间快照已更新，Hermes 仅在原快照可追溯、模型和拓扑一致、所选组内容未变化且没有重新创建时，接续到当前快照。另一请求已经接受同一成型方案、只改变确认状态和方向来源时，该项视为已完成，不重复提交 Worker。选面、方向、属性值等审核内容改变，或组经历修改后恢复原值，仍返回 `geometry_edit_conflict`，要求刷新后重新确认；几何编辑不走此接续逻辑。

同一快照和同一组列表的并发确认共享正在执行的请求，不因进度写入导致的项目修订号变化重复执行。安全接续成功时，确认响应和审核上下文携带 `review_rebased: true`，Desktop 提示“所选内容未改变，已同步到当前审核版本并完成确认”。该字段仅用于 Hermes 与 Desktop，Worker 契约保持不变。

补充信息经规范化后若与同作用范围下最新已确认用户输入相同，且没有待处理的同项观察／澄清，不新增事实、不使计划失效。真正变化的输入继续按依赖更新计划。默认确认、相同输入保存和真实修订的部署与验收说明见[部署文档](dfm-deployment-environment.md#无变化保存与计算批次开销2026-12-15)。

Feature、属性、范围和参考配对的修订先由 Worker 校验；正向记录、关系和 face_membership_index 一致后一起发布。Hermes 随后提交同版几何投影、审核记录和依赖失效，再应答已保存。

范围改变时重建与已有结构的交集关系；主方向改变时重评相关倒扣、归属和局部方案。只重新处理真实受影响对象，不固定重做一次全量识别。普通尺寸、厚度和无关范围继续复用。

### 4.4 快照合并与任务版本

正常情况下，主成型结果已经包含发现阶段的结构，无需调用 `snapshots.merge`。若提交时项目已有另一独立分支，仍以共同基准快照合并，校验依赖和冲突。最终快照的 `features`、`annotations`、`forming_scopes`、`relationships`、`coverage` 和私有面索引必须同版。

并发修订冲突时保留返回材料并重评相关分支，不采用最后写入覆盖。已派发计划和结果固定原快照；后续修改追加替代片段并撤下过期结论。CAD 几何变化则新建模型与拓扑索引。

### 4.5 聊天、续租与恢复

原始 STEP 保存在项目，模型使用期间续租。聊天关闭只释放对应引用，不释放其它快照或活动 G 所持有的模型。Worker 重启后重新打开输入、验证恢复的对象和拓扑，再取得新句柄。

面索引是 Worker 私有可重建缓存，不以磁盘 JSON 或旧句柄证明原生几何仍在。Hermes 按已验证的新句柄恢复公开语义投影，重新生成当前 UI 导航；字段与存放见第 9 节。

## 5. 分阶段计划与任务依赖

### 5.1 一个分支就绪，就固定一个计划片段

Run 固定原始模型和本体规则发布版本，执行期间可以追加不可变的 `plan_fragments`。每个片段固定自己的几何/特征快照、已确认事实、适用规则、G/context、依赖指纹和能力版本；Worker 批次不接收计划片段 ID 或业务规则。

| Run 内记录 | 用途 |
| --- | --- |
| `plan_fragments` | 各已就绪分支的不可变计划；内部片段编号用于进度和追溯，不是每 G 的 task_id |
| 片段 `supersedes` 关联 | 修订后追加替代片段，旧片段和测量保持原状 |
| 结果有效性记录 | 当前结论仍有效或已 stale，保留失效原因与来源事件 |
| `result_manifest` | 生成某版报告时固定采用的片段、快照、结果绑定、规则、网格、证据和未完成项 |

新确认先追加片段，不修改已派发任务的输入。相关依赖改变时撤下过期结论、追加替代计划；原始结果和历史事件不改写。Run 封存后继续修改则新建 Run。规则发布版本变化进入新 Run，不能混入同一报告。

一个 Run 可引用多个来源快照；最终报告必须核验所有选中结果与最终确认状态一致。跨快照复用保留来源、建立已验证的新结果绑定，不把旧结果的 snapshot_id 改成最新值。

### 5.2 从 Check 生成计算需求

```text
某组 Feature、部位与必要属性确认
  → Feature → Check → USES_OPERAND
  → conditions_json 选择规则，补齐相关 Fact
  → acceptance_criteria_json 取得判定要求
  → 检查能力、确认、方向、对象清单等依赖
  → 固定就绪片段，合并同条件 G 需求并提交
```

柱壁检查的变量绑定不变：`boss_wall_thickness` 对应 `G_HOLLOW_BOSS_WALL_THK_MAX`，`adjacent_main_wall_thickness` 对应 `G_HOLLOW_BOSS_WALL_REF_THK`。两个厚度可各自计算，Check 等二者可用再判断；业务比值留在 Hermes。

Check实例同时绑定Feature、Check、适用成型context与规则版本，避免同一结构的主方向评价被局部结果覆盖。方向无关G可共用空context，但业务评价仍保留其实际适用范围。带孔 BOSS 柱优先使用具体子型规则，同一问题不重复报告普通BOSS结果。

同一 G、特征部位、参考对象和有效参数的请求只执行一次，可供多个 Check 使用。不同参考厚度 G 不因数值相同合并；G 的最大/最小口径不由 Check 临时改变。Operand 仍是变量绑定，不新增 CheckOperand 表。

### 5.3 确认、计算和覆盖三类状态

| 状态层 | 状态/含义 |
| --- | --- |
| Hermes 分组/任务 | `waiting_input/pending_review/ready/running/completed/needs_attention/unavailable/stale/cancelled` |
| Worker 识别覆盖 | `complete/partial/failed`，另保留具体目标、有效范围和未处理范围 |
| Worker 逐 G 结果 | `ok/unsupported/not_applicable/missing_context/ambiguous_scope/failed` |

前置确认或计算缺失时任务不占执行线程，前置失败只阻塞其下游。Check 的可判定条件具备即执行，不等待整批指标和所有区域；规则组合求值按本体规则契约处理。

用户当前区域的修订、失败重试及必要定向重评优先；其它已确认分支正常执行；精细场、全域加密及 HTML 使用后台预算。JobManager 同时映射本地片段与 Worker job，逻辑上独立推进不等于同时并发访问同一 OCCT 上下文。

## 6. 计算请求、局部方向与结果复用

### 6.1 指标按真实依赖解锁

| 指标 | 必须满足的前置条件 |
| --- | --- |
| 主体壁/柱壁/筋厚 | 目标部位、有效几何及必要配对确认；通常不依赖局部方向 |
| 孔深/孔径 | 孔子型、轴线、开口与终端定义明确 |
| 根部圆角 | 过渡面与根部归属明确；R/t 另等参考壁厚 |
| 支撑筋数量/连接 | 父柱和支撑关系明确，相关筋清单搜索完整且已确认 |
| 最近孔/筋距离 | 目标搜索域对象清单完整、有效配对明确 |
| 主方向拔模/倒扣 | 主方向与对应部位/成型侧明确；不等局部退出方向 |
| 局部拔模/方向评价 | 对应 forming scope、结构和用户局部方向确认，且 G 允许该模式 |

### 6.2 请求与 context

```json
{
  "snapshot_id": "snapshot_A2",
  "items": [
    {
      "feature_id": "BOSS_0007",
      "geometric_ids": [
        "G_HOLLOW_BOSS_WALL_THK_MAX",
        "G_HOLLOW_BOSS_WALL_REF_THK"
      ],
      "context": {}
    }
  ]
}
```

局部方向相关 G 使用以下 context：

```json
{
  "forming_scope_id": "SIDE_01",
  "draw_direction": [1, 0, 0],
  "coordinate_system": "model",
  "direction_source": "user_confirmed"
}
```

`forming_scope_id`、方向和作用面须与输入快照一致。严格限定主方向的 G 不可直接套局部方向；只有定义及 `scope_modes/direction_modes` 明确支持才派发分域请求。方向在保存与派发时转为模型坐标单位向量，例如 [2,0,2] 与 [1,0,1] 表示同一方向；Worker 校验后以快照中的标准方向作为有效 context。不得通过向量倍率产生重复 G。G 的有效 context 按声明归一化，不把主方向、材料等无关字段塞入所有厚度缓存键。

### 6.3 接收与复用结果

Hermes 按快照、Feature、G 和有效 context 关联结果，不依赖数组顺序。校验状态、类型、单位、几何身份、路径、清单大小与内容哈希；批次完成不等于所有 G 成功。非 ok 项保留 null 和原因，不填 0。

逐 G 的 `provenance` 记录 `source_snapshot_id/source_result_ref/dependency_fingerprint`。Hermes 直接复用已验证的同快照绑定；跨快照由 Worker 根据实际依赖生成新绑定并保留来源，不能仅因快照变化全量重算，也不能仅因 Feature 编号相同复用。

| 修改 | 保留 | 重新验证/执行 |
| --- | --- | --- |
| 主方向 | 方向无关结构、尺寸、厚度与 R | 主方向区域、相关成型归属、角度和倒扣及下游 |
| SIDE_01 局部方向 | 普通区域、SIDE_02、方向无关测量 | SIDE_01 的方向结果及受影响归属 |
| 外观/纹理标签 | 原始几何采样 | 相关规则、分区统计与判定 |
| 某柱部位或参考主壁 | 无关 Feature 和模型基础资源 | 该柱相关 G、配对和下游 |
| 业务阈值 | 定义与精度仍适用的客观量 | Evaluation、违规定位和报告 |
| 显示网格 | 仍有效的客观几何数据 | 投影、高亮和显示制品 |

超时、失败和取消不写成功缓存。重启后的磁盘恢复须核对引擎和依赖、特征状态与拓扑映射；缺少可验证依据时重算，不冒用旧快照。

## 7. 业务判定、问题定位和异步报告

### 7.1 将有效结果交给规则执行器

本节只规定接入行为；规则字段、OR-of-AND 三态求值和问题计数统一见[本地规则执行](dfm-rule-catalog-database-design.md#55-rule_version)。

显式配置 `comparison_operand_alias` 的 Check 按受检对象分别选规；延迟到测量后的选规用例也包含该别名。两个对象各自保留结果、严重度与证据，一组缺测或无能力不取消另一组。未配置时保持原 Check 级选择，不从测量操作数自动推断分组。

每个 G 结果就绪后，更新依赖它的 Check；已有确定结论即可发布，不等待无关任务。保留数值、单位、来源与失败原因，不能把缺失结果填零，也不能从 Check 严重度推断 pass/fail。

例如柱壁最大厚度 2.1 mm、参考壁厚 3.0 mm，规则判比值时两项都是依据，最终形成一个柱壁业务结论。正文不另维护生产阈值或表达式副本。

### 7.2 定位先显示，报告后完成

相关Check可判定就发布结论；失败时立即发布Finding和已有范围，不等待所有组或整个Worker批次。修订使结论过期时发出stale更新并撤下当前统计，历史记录保留。只有部位范围时显示黄色“初步定位”；局部证据满足要求后更新为红色并提示“精确区域已更新”。颜色表示定位状态，不表示严重度。

本例分母为固定参考厚度，可将柱壁各采样厚度除以 3.0，定位比值超出要求的位置。参考主体壁不是违规柱壁，不能因参与公式就全部标红。两个变化场必须有明确位置配对；证据不足时保留初步范围。

每版报告固定result_manifest，核验选中结果与最终确认状态一致，保存采用的快照来源、规则、网格、证据和未完成组。Desktop按该清单查看相同版本；换网格重新映射，不复用旧三角形编号。

Agent整理内容，JobManager后台渲染HTML，定位完善与内容准备可并行。局部方向未齐时可生成阶段报告，明确列出待确认/未覆盖项；不能把已计算项均通过写成全部通过。已发报告绑定不可变清单，后续确认生成新报告版本，失败从原清单重试。

## 8. Hermes 代码修改与验收

| 代码入口 | 改造内容 |
| --- | --- |
| `tools/dfm/analyzers/occt.py`、`tools/dfm/runtime/process.py` | 常驻客户端、协议握手、应答/事件读取、取消与断线恢复 |
| `tools/dfm/feature_recognition/occt_cpp.py`、`tools/dfm/service.py` | 单轮公开语义投影、成型方案确认、UI 导航、快照合并、续租和恢复 |
| `tools/dfm/processes/occt_injection.py`、Plan/Operand模型 | 按G能力和确认依赖编排，plan_fragments、完整清单前置、去重与局部失效 |
| `tools/dfm/ontology/` 与规则包 Schema | 对齐权威 G ID 和白名单，保持 Rule 字段名称及判定含义 |
| `tools/dfm/runtime/`、结果/证据/Viewer模型 | provenance与stale处理，JobManager关联批次，result_manifest与报告覆盖状态 |
| `tools/dfm/config.py`、doctor、Desktop 与报告接口 | 会话配置和诊断、进度与恢复提示、统一问题和高亮消费 |

接入顺序：取得已验证的 Worker 契约与配套 EXE → 常驻客户端与快照管理 → Plan 与 G 结果处理 → Desktop/HTML 联调。两侧可并行开发，但只发布通过联调的契约组合。

| Hermes 验收场景 | 通过条件 |
| --- | --- |
| 预览、识别、修订、两批测量 | 调用同一有效模型；通过 Worker 计数确认 STEP 只导入一次 |
| 普通组确认，SIDE_01缺方向，SIDE_02已确认 | 普通组和SIDE_02继续，SIDE_01仅相关方向任务等待 |
| 同base派生快照或确认后修订 | 合并不覆盖，冲突显式处理，仅重算受影响分支，旧结论退出当前统计 |
| 生成阶段报告后继续确认 | 旧报告清单不改写，新报告使用新的有效清单并列明覆盖 |
| 两个 Check 使用相同 G | 只提交一次有效需求，两个 Check 各自判定 |
| 部分 G 失败或缺少方向 | 明确展示原因，AND/OR 判定正确，不假合格 |
| 切换聊天或模型 | 项目与快照不串用；有效句柄可接续，失效句柄显式恢复 |
| Worker 退出、取消、超时 | 任务状态准确，旧句柄不继续使用，不误杀仍服务其他任务的进程 |
| 报告变慢或失败 | 已有问题和定位仍可见，报告可独立重试 |
| Desktop 与 HTML 查看同一 Run | 使用同一网格与定位版本，问题位置一致 |

测试使用仓库 `scripts/run_tests.sh`，覆盖真实 Worker 连接和结果制品，不只使用模拟返回。会话接入通过不等于几何算法完成工程认证。

验收结论须绑定实际源码、EXE、Schema 和测试记录；文档中的接口或状态不能代替完整流程验收。Worker 内部几何数值与识别质量仍按各算法自己的工程认证测试管理，不通过兼容层或会话代码掩盖算法失败。

## 9. 会话数据与存放方式

采用“会话内存优先、制品文件共享、关键操作可恢复、结束后固定本地结果”的存放方案。当前实现使用 ManifestStore 的已提交内存状态、恢复日志和阶段检查点，小型 G/判定工作表走第 10.16 节的有界内存入口；不新增会话 SQLite 或 Redis。公共几何记录以 Worker 文档第 2.7、2.13、2.14 节为准；本节展开 Hermes 的消费和提交责任。向外部业务数据库归档仍是后续接入，不是当前已交付能力。

### 9.1 一个分析期间实际保存什么

预览资源按项目与模型输入持有；正式分析状态归属已有 `project_id + run_id`，不再增加一个同义业务会话 ID。聊天 ID、RPC 请求 ID、Worker 连接和 `snapshot_id` 分别承担交互、应答匹配、进程路由和几何状态引用，不能互换。Worker 连接归属仅是运行句柄，重启后重新建立。

```text
Hermes SessionState（按项目与 Run 隔离）
  inputs / import_parameters               原始文件引用、哈希和导入参数
  revision / current_snapshot_id           当前已提交的业务版本与几何快照
  geometry_projection                     与 Worker 同版本的几何记录投影
    features / annotations / forming_scopes / relationships / coverage
  facts / review_groups                    用户输入、确认指纹、来源与状态
  plans / active_plan_ref                  不可变计划及片段
  execution_records                        依赖、就绪/等待、job_id、进度与失败原因
  geometric_results / evaluations          G 结果绑定与确定性 Check 结论
  artifacts                                网格、场、证据及报告的稳定引用
  committed_sequence / checkpoint_sequence 日志提交与检查点边界
```

默认由 Hermes 进程内结构化对象和索引管理，不在每次查询时读取/重写整个项目 JSON。按 `feature_id`、类别、面/边、范围、关系端点、确认组和 G 依赖建立查询投影；通用查询投影从同版记录生成；Worker 的面归属索引不传输到 Hermes；Desktop 从正向面引用派生的导航表仅用于当前界面，不成为可独立修改的几何状态。小型数值、列表、确认与任务记录在内存查询；大网格/数值场按需读取，不能全部复制到每个会话对象中。

几何字段由 Worker 校验和演化，Hermes 的用户确认、事实与计划由 Hermes 演化。通过接口交换小型记录、增量和内容指纹，引用共享目录中的不可变大制品；两进程不共享 C++ 指针。Worker 仅保存计算实际需要的状态，不装载企业规则和整个 Hermes 工作流。

### 9.2 成型方案字段如何消费

forming_scopes 将产品成型面与方向绑定。新字段的完整定义由 Worker 文档第 2.7 节维护；这里规定 Hermes 的使用方式。

| 字段 | Hermes 的使用规则 |
| --- | --- |
| forming_scope_id、kind、mode | 保持范围身份与主／局部角色；MAIN 不计为结构 Feature |
| geometry_refs | 方案拟负责成型的产品面；不能默认等于倒扣面 |
| undercut_geometry_refs | 主方向下的倒扣面，与成型面分别高亮和审核 |
| mechanism_kind | none/slider/lifter/undetermined；slider/lifter 表示产品面的成型方案，不能视为已导入真实模具组件；undetermined 表示机构尚未确定 |
| draw_direction、coordinate_system | 模型坐标退出向量；未知为 null，不填零、主方向或柱轴 |
| direction_source | inferred 可预览与编辑；正式 context 只能使用 user_confirmed |
| candidate_solutions | 显示备选方案及证据；选定前不能把所有备选的面并成正式范围 |
| status | candidate/confirmed/stale，读取对象当前状态；不能只凭向量非空派发 G |
| patch_mask_ref | 有面内片区时保留掩码身份；整面归属索引不替代精确掩码 |

例如 SIDE_01 的倒扣面为 face-101，成型面为 face-101、face-102，机构为 slider，候选方向为 [1,0,0]。Hermes 同时显示四项内容，用户可直接一次确认该方案，或按需修改后一次提交 Worker 新快照；无须先确认范围、再启动局部结构识别、再补方向。若方向未知，保留 null 和缺项说明，不能套用主方向或其他方案的箭头。

外观、定／动模及型腔／型芯侧继续作为独立 annotations 审核。同一个结构可以跨成型范围，同一张面也可以有多个不同维度属性；矛盾方案须显式处理。

### 9.3 用户修订怎样进入可复用状态

1. UI 提交目标对象、修改内容及期望版本；仅备注等无关变化不使几何确认失效。
2. Hermes 在轻量日志中保存修订意图，释放持久化写锁后调用 Worker；确认指纹仅覆盖本组所审内容。
3. Worker 校验几何与关联，在同一原生模型上生成新快照，返回记录变化和实际影响；不覆盖已派发任务所读的旧快照。
4. Hermes 校验当前版本，提交新快照投影、相关确认和计划有效性，再应答“已保存”。冲突时保留意图与返回材料，合并或重新审核，不用最后返回结果覆盖当前状态。
5. 同时更新正向和反向查询索引；只有真实依赖变化的 G、Check 和定位退出当前有效集合。重试根据操作身份/内容实现幂等，RPC id 本身不提供业务去重保证。

只改变 Hermes 审核记录、且 Worker 语义未变化的确认可沿用快照；Feature 部位、范围、参考配对或方向来源/状态改变必须经 Worker 校验。接受候选退出方向也要通过 forming_scopes.revise 将其提交为 user_confirmed，不能只改 UI 状态。单轮内将已有 BOSS_0007 与 SIDE_01 建立关联；后续修订或定向重评仍复用该实例，不覆盖 Feature.kind，不创建“局部 Boss”副本。仅实质拆分/合并时使用新身份并保留来源。

### 9.4 什么时候落盘，什么时候入库

“结束后统一入库”指完整记录归档到最终业务数据库，不是结束前没有任何恢复材料。默认恢复层沿用项目文件机制，不需要把业务数据库置于每次读写的热路径。

| 时机 | 必须保存/可合并内容 |
| --- | --- |
| 上传登记 | 原始文件、哈希及导入参数 |
| 用户输入、修订、确认应答前 | 可恢复的操作提交日志，不等分析结束 |
| 识别、修订或 G 批次完成 | 可恢复语义/结果检查点；保留版本、覆盖与制品引用，未检查点计算可重算 |
| 心跳、百分比、临时查询 | 主要保留内存，可节流合并，不要求每条 fsync 或写业务库 |
| 固定阶段/最终报告 | 先保证所选结果与证据可恢复，再提交不可变 result_manifest |
| 完成、取消或失败 | 归档输入引用、人工内容、有效结果、未完成项和终态；数据库暂不可用时保留恢复材料重试 |

日志采用单写者、提交序号、revision 与幂等操作记录；检查点采用原子发布，不覆盖尚被引用的版本。恢复先读取最近有效检查点，再核对后续已提交日志；Worker 重新打开模型并验证拓扑与修订后，取得新的运行句柄。执行中任务恢复为待核对/可重试，不能仅凭旧 running 状态继续声称正在计算。

日志、检查点和大制品位于项目内；检查点必须包含恢复所需的小型状态或已经持久化的引用，不能指向唯一存在于旧进程内存的对象。完成归档按 Run/提交版本幂等；失败只重试归档，不重新计算仍有效 G。不得在归档完成前删除唯一恢复副本。

### 9.5 Redis 是可选存放方式，不是另一套数据模型

先实现本地内存和恢复日志即可。需要跨 Hermes 进程共享时，可将同一逻辑记录按 profile/项目/Run 分区放入 Redis，仍通过统一状态访问入口、revision 和幂等提交更新；不要同时维护两份可独立写入的内存/Redis 主状态，也不要求 C++ 算法直接访问 Redis。

Redis 不保存可供另一进程直接执行的 OCCT 指针，不反复搬运大网格和数值场。活动会话要有明确的续期和淘汰边界；仅内存写入成功不等于用户修改已可靠保存。需配置并验证持久化/恢复保证，不能将 AOF 每秒同步等同零丢失；本地轻量提交日志可继续承担已确认用户操作的恢复底线。

计划是固定输入的工单，执行记录是实时进度，队列只装就绪任务引用。Redis 即使承接队列，也不能替代依赖判断、Worker 模型归属路由或执行幂等。不存在可执行任务时持久保存等待状态，不占用计算线程；更换队列实现不能改变 Feature/G 数据含义。

新增验收需覆盖：用户确认应答后异常退出可恢复；单轮结构不重复、多范围关联和面归属索引可查询；小型状态走内存而非逐次全量文件读写；归档失败可独立重试；每个报告引用都能定位到已提交的制品。模拟算法与规则只用于验证这些框架性质，明确 fixture 来源，不宣称工程检测通过。

### 9.6 Worker 内部索引与界面定位

face_membership_index 由 Worker 在快照内部派生并维护，不是 Hermes 必须读取的公共字段。识别、修订、snapshots.get、计算结果和 job.event 均不要求携带该索引；首版不实现索引下载、子集查询或跨快照索引同步。

Hermes 的 geometry_projection 只保存同版公开语义记录：

```text
current_snapshot_id
geometry_projection
  features / annotations / forming_scopes / relationships / coverage
artifacts：显示网格、拓扑映射及证据的登记引用
```

Hermes 为确认、计划和显示需要知道正向面引用：例如 BOSS_0007 有哪些自身面、SIDE_01 包含哪些成型面，以及哪个主体壁提供参考。这与复制 Worker 计算用反向索引不同。

Desktop 可从当前语义投影生成仅用于面板导航的 face ID → 界面条目查询表。先匹配结构自身 geometry_refs，再匹配属性，最后匹配出模设置；参考主壁不作为 Boss 自身选中。新投影提交时同步更新或重建该导航表，不混用旧快照或旧显示网格，也不从它推导 G 的实际几何部位。

用户修正结构、属性或范围时，Hermes 提交对应 revise；Worker 负责更新权威对象、关系和内部索引。Hermes 消费返回的语义投影及明确版本，不直接增删 Worker 索引项。正式 G 仍按确认、coverage、适用性、方向和部位依赖解锁。

恢复保存正向语义记录与人工修订，Worker 校验模型／拓扑后重建私有索引；Hermes 从新投影重建 UI 导航。两端不共享可写 Redis 对象。公共消息与内部字段边界由 Worker 会话契约第 2.14、2.15 节维护。

### 9.7 分阶段接收、提交与归档

主流程的数据泳道和阶段表见[主流程](dfm-main-workflow-explained.md#各阶段数据如何变化)。公共字段与结果例子统一见 Worker 会话契约第 2.5、2.15 节；本节规定 Hermes 怎样提交这些数据，不维护第二套消息结构。

| 接收阶段 | Hermes 必须处理 | 不能据此推定 |
| --- | --- | --- |
| snapshots.open / S0 | 关联模型输入、Worker 连接和快照；校验／登记预检、网格、拓扑映射引用 | 已完成特征识别；内存句柄可用于重启恢复 |
| 单轮识别 / S1 | 跟踪内部 jobs，合并到同一语义基线；请求任务终态后发布审核组；保存 coverage、来源及语义检查点 | 单个 Job 完成就是整轮完成；complete 就是人工已确认 |
| 用户修订 / S2 | 意图先落日志；Worker 返回后再次检查当前几何版本，再提交语义投影、审核、依赖有效性和操作终态 | Worker 派生出 S2 就等于 Hermes 已提交成功 |
| G 批次 / 仍为 S2 | 核验逐项 Feature/G/有效 context/状态；校验场文件与清单；按身份汇总并持久提交 | completed 意味着全部 G 为 ok；Worker 缓存含有全部历史结果 |
| Check、问题与 Viewer | 按已就绪数据确定性求值；已过期绑定撤出当前统计；即时显示已有证据 | 参考面全部违规；缓存缺失等于检测通过 |
| 运行终态与 HTML | 固定 result_manifest，保留有效与未完成项、规则身份、证据和恢复检查点；异步渲染可独立重试 | HTML 失败需要重新计算有效 G；业务库暂不可用允许丢弃本地唯一副本 |

重型方法先返回 job_id，终态结果由 jobs.status.result 或 job.event.params.result 消费。事件可能重复、乱于 UI 刷新或晚于项目修订；按 job、来源片段和快照校验，不按到达顺序覆盖当前头。

S0、S1、S2 是 Worker 语义版本；project revision、review_groups、plan_fragments 和 run_id 仍由 Hermes 维护。G 计算读取 S2，结果独立绑定到 S2，正常测量不会仅因新增数值就生成 S3；规则求值与 HTML 也不修改 Worker 的特征快照。

Worker 缓存淘汰只意味着可能重算。Hermes 必须保留本次所有已提交 G 结果，检查请求项与响应项一一对应（包含失败状态），不得只保存最后 256 项或最后一个批次。累计工作表按身份更新，各批次制品保持不可变；已有来源结果不改写成新 snapshot_id。

公开语义恢复材料必须包含实际记录或可靠持久引用。原始 STEP、导入参数、引擎身份、语义状态、人工修订、确认和制品登记共同支持恢复；不能只保存进程退出后失效的 snapshot_id。Worker 已派生但 Hermes 提交失败的分支保留待核对，未提交分支不用于正式规划，重试按操作身份和内容幂等。

当前本地沿用项目文件恢复日志、阶段检查点及有界小型结果工作表；不新增会话 SQLite 或 Redis。结束后业务数据库归档仍为后续消费者。完整内存对象、进程指针、Worker 的 G 加速缓存和面索引不要求直接归档。

## 10. 既有两轮实现与验证记录

本节保留 2026-10 的实现范围、测试数量和两轮流程证据，作为迁移基线。它不表示单轮识别、新成型方案字段或面归属索引已实现。新方案按第 11 节推进和验收；不把旧测试中的“两轮”直接改名为“单轮通过”。

### 10.1 固定的存放方案

当前本地 Desktop 只保留一套运行状态入口：Hermes 进程内按项目缓存已提交状态及索引，Worker 进程内保存原生模型和不可变几何快照。项目文件负责恢复和最终本地归档，现有只读 SQLite 只查询已发布本体规则；不新增会话 SQLite，不引入 Redis，也不把同步远程业务数据库作为几何计算的前置条件。未来业务数据库归档是已有结果的消费者，不重新决定测量或规则结论。

几何修订必须提交 Worker 后再更新 Hermes 投影：`features.revise` 处理结构/部位与必要关联，`forming_scopes.revise` 处理范围和方向；仅审核且内容未变化可只保存 Hermes 确认记录。Worker 返回的 annotations、relationships 同样参与恢复指纹，不能只恢复 features 而丢失多属性或范围关系。

### 10.2 记录与推进约束

- `forming_scopes.kind` 描述范围类别，`mode` 描述主/局部方向角色；外观和定/动模属性放在 annotations。同面允许多个不同维度的属性，不把它们编码成 Feature.kind。
- 第一轮在主方向确认后识别所有已接入结构并分析主方向范围；内部批次数不决定业务轮次。确认倒扣范围后第二轮复用已有 Feature 身份，补关系或确实遗漏的对象。
- Check→G 依赖从规则包取得；G 的 context/方向/完整清单依赖从 Worker 能力取得；本次等待原因固定到计划片段。Worker 内部算法依赖不变成 Hermes 的另一套路由 ID。
- 确认组的所审内容独立指纹化，局部缺方向只等待对应任务。工作流负责自动重新检查依赖，不依赖大模型猜测 next_action。
- 已派发计划不可变，运行进度单独更新；修订追加替代片段。每项有效结果可推动对应 Check，证据和 HTML 后续完善，最终清单固定来源和网格身份。

### 10.3 必须用实测证明的完成条件

| 项目 | 证明 |
| --- | --- |
| 内存状态与恢复 | 重复查询不反复解析完整清单；跨实例版本校验正确；强制中断后已应答的人工修订可恢复 |
| 原生资源复用 | 同一源码构建的真实 Worker 在预览、两轮识别、修订与多批 G 中只导入一次 STEP；重启的恢复导入单独计数 |
| 数据模型 | 快照保留 features、annotations、forming_scopes、relationships、coverage；局部关联不复制 Boss，同面多维属性可查询 |
| 确认与调度 | 用户主方向为首轮必填，匹配的 MAIN 同步确认；SIDE_01 等待方向时其它就绪组运行；仅真实依赖变化使结果 stale |
| 问题与报告 | Check 就绪后推送问题；Desktop 与报告使用相同已登记网格/证据，引用闭包完整；报告失败不重算有效 G |
| 契约与构建 | Worker 发布的 v2 Schema、源码和实际 EXE 一致；不能用旧能力 Schema 检查新协议，也不能以模拟 Worker 代替真实原生导入验证 |

算法覆盖和规则包数据更新不是本轮框架任务。允许显式 fixture 算法测试候选和数值流，但测试值始终标记来源，正式能力不宣称未实现的计算。只有上述项目逐项验证后才将本轮改造标记完成。

### 10.4 实施记录（持续更新，不是发布验收）

2026-10-27：ManifestStore 已使用按项目共享的已提交内存状态、增量恢复日志与阶段检查点，读取避免重复解析完整 JSON。关键提交保留跨进程 revision 检查、flush/fsync、失败不发布及副本隔离。进度更新不重复写入未变化的 Feature/Plan；强制子进程退出、截断尾记录、完整记录损坏拒绝和跨进程交替提交已有专项测试。

范围 kind 已进入 Hermes 数据模型、审核指纹和修订参数；Feature.parts 在转换中保留，恢复指纹包含 annotations 与 relationships。相关状态、契约、工作区、服务与会话回归 86 项通过；原生完整联调项仍须使用匹配的新构建验证，不以跳过结果代替完成。

后续实施记录：已接通源码构建的真实常驻 Worker，模型复用、G 缓存、正式能力 Schema 和第一轮结构／成型状态合并通过专项联调。Feature.parts、annotations、relationships、forming_scopes 进入查询投影和冻结身份；人工几何修订消费 Worker 返回的最终状态，局部补识别按显式关系复用 Feature。能力的完整清单依赖统一为结构类别数组，不再只检查当前 Feature 类别。

独立结构确认、MAIN 范围确认、待输入计划和批次等待已接通。已启动 Run 的确认或业务输入更新，会触发确定性增量规划并唤醒该 Run，不要求 Agent 再次猜测 plan/start；首次启动仍需用户意图及明确计划。已执行片段及结果保留，补全方向以 Feature/G/范围身份替代等待片段，不能以方向值是否变化决定是否是同一待办。

阶段结果先发布问题和 Viewer；还有依赖时显示 partial，保留 waiting_review/waiting_input 状态且不占执行线程。原生联调覆盖预览、第一轮、确认、计算、等待后续算与单次 STEP 导入；另有真实异步 HTML 端到端验证。历史结果可保留用于追溯，当前结论只消费未被替代的片段；规则事实改变时相同 G 的计算缓存仍可复用。

本轮已补齐局部范围编辑/拆分、人工修订的提交冲突与恢复、Feature 选面变化后的范围关联和局部重审，以及等待重审时的问题/Viewer 刷新。参考 G 已接通关系声明、目标审核、逐 G 计划和来源绑定的定向失效。2.3.0 增加独立属性修订、审核和 Desktop 面属性编辑，后续接通有界 G 批次、共享制品元数据及小型结果工作表复用。真实 Electron 两轮确认、局部方向、属性修改、报告前高亮及 HTML 演示已通过，见第 10.15 节。自动属性识别、边线拾取、自然语言聊天全场景和最终发布包不在这些证据范围内；未替换 Hermes 随包 EXE 或用户配置。

### 10.5 项目状态提交与阶段检查点

`ManifestStore` 是项目状态唯一读写入口。`project_manifest.json` 作为阶段检查点，`recovery/manifest.events.jsonl` 保存检查点之后的增量提交；调用方不能直接读取检查点来判断当前确认、计划或运行状态。

每次提交在项目进程锁内读取当前 revision、检查相应版本条件、生成增量、追加带校验和的日志并 flush/fsync，成功后才发布内存版本及应答。数组记录按各自实例 ID 更新；运行进度变化不重复写入未变化的 Feature、Plan 或网格。检查点达到内部批次/大小预算时压缩，也可在阶段结束时显式刷新；压缩失败不撤销已经可靠提交的事件。

读取优先使用进程内已提交状态，并同时检测检查点与日志签名以发现另一进程的提交。冷启动读取检查点后按 revision 连续重放日志。仅最后一条未完整写入的事件可忽略并在下次提交前截除；完整事件的校验和错误、版本断裂或项目不匹配必须报错，不能悄悄恢复成旧的成功状态。

用户确认、输入和几何修订是关键提交，不等正常分析结束才保存；高频进度可以在通知层合并。结束后固定结果清单及阶段检查点。日志不是新的业务数据库，也不要求 Worker 直接读取；Worker 仍通过会话接口接收几何修订并返回权威语义状态。

### 10.6 独立确认与 Desktop 接入

普通结构以 Feature 实例建立确认记录，Desktop 按类别折叠展示并支持选组批量确认；展示分组不等于把所有结构合成一个不可拆的确认门槛。指纹只包含结构、部位、参数及参考关联，不包含 Worker 句柄、进度、时间和确认状态本身。局部补识别仅新增范围关联时，普通结构的原确认不失效。

主成型组确认必须同时把方向与作用范围提交给 Worker，不能只修改 Hermes 确认状态。倒扣范围确认后触发局部补识别；局部结构和局部方向分别确认。Desktop 从当前项目读取组状态、目标几何和阻塞原因，提交时携带 revision；不能直接修改共享缓存或依据旧界面面号自行重建几何结果。

某组确认完成后可以创建包含 ready、pending_review、waiting_input 的阶段计划；未确认的其他组不应成为全局禁行开关。缺失业务事实的 Check 保留待办身份，不得把“还不能选择规则”报告成不适用或全部通过。

### 10.7 等待不等于完成

执行器每完成一批就提交原始制品引用、已执行片段 ID 和可确定的规则结论，立即发布问题及初步定位。还有待审核或缺输入片段时，Run 保持 running，stage 为 waiting_review 或 waiting_input；执行线程退出等待，不轮询、不占用计算槽，也不生成最终报告。缺少规则适用事实的检查以 pending_inputs 保留到计划，不能丢成“不适用”。

2026-12-14：明确区分缺少业务输入与算法识别覆盖不足。若 G 声明的 `requires_complete_inventory` 不满足，其片段冻结为 `unavailable`，保留完整 Feature/G/context、规则引用和 `incomplete_inventory` 原因；`coverage_gaps` 同时记录受影响的 `rule_binding_refs`、`check_ids`、`feature_refs`。这些片段不提交 Worker、不占等待队列，评估为 indeterminate，不能消费其他快照或缓存中的数值而变成通过。独立 ready 指标完成后可生成风险报告，覆盖状态保留 partial，并列出未评估项。若全部适用指标均不可计算，返回 `unsupported_checks / recognition_coverage_incomplete`，不启动空任务。重新识别补齐覆盖后，以新片段替代原 unavailable 片段，历史状态不改写。真正缺少方向、业务条件或人工审核的片段仍等待用户；有效采样值的可用性规则不变。

运行状态使用 `ManifestStore.update_run` 提交单个 Run 的恢复增量；执行过程只读取当前输入、特征与审核保存屏障，最终报告读取完整项目。规则匹配缓存仅在一次评估调用内有效，不保存跨轮次判定缓存。新的测量或确认修改触发下一次评估时必须重新匹配。恢复日志、修订校验、失败保存屏障及 unavailable 语义均保留。实现与分项性能记录见[部署环境说明](dfm-deployment-environment.md#大项目的状态读写与规则评估2026-12-14)。

报告中的 `triangle_ranges`、共享标量资源和图片预览属于 Hermes 的网页展示数据，不增加 Worker 会话字段，也不改写原始几何制品。范围索引还原全部三角形，标量显示保留原最小有限样本值；全量采样明细留在原始文件，以 SHA-256 对应溯源。批量渲染、内存界限和预览策略见部署环境说明的“批量证据图与离线网页”。

pending_inputs 保留 clarification_id、fact_name、check_id、feature_id 及问题内容；completed_fragment_refs 放在 Run 执行记录，不能通过修改旧 Plan 片段来记录完成。自动推进只操作当前 JobManager 拥有的 Run，不接管其它 Hermes 进程的任务。

审核或输入改变后生成替代计划片段；追加操作保留旧片段内容，通过 supersedes 指出替代关系。JobManager 按持久化的 completed_fragment_refs 排除已执行片段，并唤醒等待中的 Run。追加与执行退出之间的竞态必须通过同一调度锁处理，不能丢失唤醒或启动两条执行线程。没有未完成依赖且当前就绪片段都已执行后，才能封版、生成最终结果清单并交给异步 HTML 流程。

局部结构确认指纹只包含范围几何、参与关联和结构内容；变更局部方向不撤销未改变的结构确认。用于规划的范围必须来自所固定 DiscoverySnapshot 的 forming_scopes，不能通过 Worker ID 前缀猜测同一会话。

### 10.8 本轮验证记录

2026-10-28，DFM 模块及审核路由的 54 个 Python 测试文件共 464 项通过，另有 2 项旧可选环境用例跳过；未把跳过项计作完成证明。使用源码构建的 2.2.0 Worker，覆盖上传预览、单次 STEP 导入、独立确认、缺材料等待、补充输入续算、参考目标审核、缓存复用、几何编辑竞争、失败分支不采用、Worker 退出/快照失效恢复，以及异步 HTML。恢复日志测试包含真实子进程异常退出及跨进程交替提交。

Desktop 5 个 DFM 前端测试文件共 22 项通过，包含确认面板实际 DOM 展开、选择、定位、范围编辑入口、方向校验、冲突刷新、项目切换迟到响应隔离及实例级业务输入。测试从 apps/desktop 目录使用其 Vite 配置执行，不能用仓库根目录缺少 @ 别名的配置代替。TypeScript 检查通过。该范围不是完整 Electron 安装包验收，也不替代具体算法的工程质量认证。

原生联调显式使用 `DFM_GEOMETRY_E2E_EXECUTABLE` 指向 Worker 的 `out/build/session-v2/dfm-geometry.exe`；Schema 取 `schemas/session-v2.schema.json`。测试统一由 `scripts/run_tests.sh` 执行，未将联调 EXE 覆盖到用户安装目录。

同一原生构建完整单元测试 119 项、79,138 条断言通过；公共会话契约及文档示例 8 项、内部 JSON 制品契约 16 项、含真实带孔 Boss → Hermes 规则判定的解析模型联调 5 项通过。公共能力验证只消费 v2，不向 Hermes 暴露内部操作目录。等待替代计划的测试验证无需新增几何计算即可撤下旧高亮，同时保留历史数值和失效原因。

真实参考审核用例采用明确标注的 fixture 规则：Boss 确认后先执行自身厚度，主体壁确认后在同一 Run 补算参考厚度；两项 G 各请求一次，STEP 只导入一次。参考关系缺失/歧义被明确拒绝；参考对象无关部位和关系审计属性变化可复用缓存，实际参考选面变化只重算参考 G。结果绑定包含片段身份，历史数值不会因绑定到新片段而复用同一个记录 ID。

### 10.9 人工几何修改的提交与范围编辑

用户提交修改时必须提供读取时的项目 revision。服务先校验并把操作意图写入项目恢复日志，再调用 Worker 生成候选新快照。准备阶段不把该快照切为当前状态；提交时校验模型输入、主方向和几何快照头仍与起点一致，原子保存实际语义投影、审核状态、失效范围及操作终态。心跳、百分比和其它非几何更新不构成几何冲突。发生几何冲突时明确拒绝，不用最后返回结果覆盖较新状态；未提交分支不用于正常计算。

恢复日志中的 geometry_edits 是内部操作记录，不是对外 G task_id：保存 edit_id、输入哈希、基快照、方法/参数、pending/committed/failed 状态及结果快照引用。Worker 自身的恢复步骤可以先登记准备完成的分支，但 current_snapshot_id 只在采用后推进。恢复时以 Hermes 已提交的快照头选择几何状态，不采用最后一个返回的未提交分支。

`update_forming_scope_geometry` 修改一个现有局部范围的面选择，范围保持 candidate，未知方向仍为 null；不能借编辑范围自动确认局部方向。Worker 保留旧快照，并重建/清理受影响的范围成员关联和覆盖状态。Hermes 使该范围的倒扣范围、局部结构及方向确认重新待审，保留未改变的普通结构确认；其它范围和方向无关 G 不受影响。重新确认范围后才补识别与审核局部结构。

拆分/合并通过同一 `forming_scopes.revise` 请求显式传入新范围及 retire_scope_ids，旧范围标为 stale，保留来源；新范围重新审核。不能用字段缺失表示删除，也不能让 stale 范围继续进入就绪/等待任务。`snapshots.get` 只读取某版语义状态，不导入模型，也不移动当前快照头。

### 10.10 Feature 修改与等待期间的显示一致性

Feature 的选面修改同样必须重建其与现有成型范围的成员关联；无交集的旧关系移出当前快照，相关局部识别覆盖改为 partial。Hermes 根据返回的实际结构内容和成员关系重建受影响的局部结构审核组，不能只把旧组标为 stale 而留下不可确认的空缺。方向未变化时保留独立的方向确认；普通结构只重审实际变化的 Feature。

替代计划即使没有新增可计算 G，也必须立即重算当前有效规则结论并刷新 Viewer。等待用户重审不表示旧结论仍有效；历史数值和制品保留用于追溯，当前问题与高亮只采用新计划仍然选择的结果。快照租约到期按会话恢复流程处理，不要求用户重新上传，也不把未提交分支恢复成当前状态。

### 10.11 参考对象依赖的确定性编排

Schema bundle 2.2.0 的 G 能力新增必填 requires_relationships，元素为 type 和 target_feature_kind；空数组表示不依赖参考对象。Hermes 不根据 G 名称猜依赖，也不自行选择参考面，而是解析当前 DiscoverySnapshot 的 relationships。例如 Boss 参考主体壁厚要求 adjacent_main_wall 关系指向 main_wall。

Schema bundle 2.6.0 的 G 能力可声明 `requires_annotations`，缺省为空数组。声明 `appearance` 的 G 从当前快照读取外观标注；
Hermes 将与目标面重叠的待确认属性纳入片段审核依赖。保存、修改或退役此类标注后，使相关计划与 Finding 失效，
保留无关 G 的片段；确认属性后按既有工作流重建计算。已完成运行保留历史，重新分析使用新的几何快照，不原地修改旧报告。

计划逐 G 校验关系唯一性、目标类别和目标结构确认。缺失/歧义保留带关系类型和候选对象的阻塞原因；参考对象未确认时，仅等待使用它的 G。其普通结构确认组、实际关系和参考几何内容进入片段依赖，不能只固定 Boss 自身的确认引用。参考主体壁可位于 SIDE_01 之外；不因此要求它成为该局部范围的成员。

柱壁自身厚度可先执行，参考厚度等待对应主体壁确认，Check 在操作数齐备后判定。参考对象变化后追加替代片段，旧结果保留来源；自身厚度的物理计算缓存仍可复用。业务 Check→G 来自规则库，G→参考关系来自 Capability，本次目标与确认状态来自快照和 Hermes 审核记录，三者不能混在硬编码的阈值判断里。

片段以 Feature + G + 有效 context 为最小依赖单位，不把依赖不同的多个 G 因为当前状态相同就合成一个审核门槛。相同需求的多个 Check 共用该片段。用户界面可继续按结构/范围分组，Worker 计算请求也可批量组织；展示分组、依赖片段和传输批次不是同一概念。追加计划时只替代对应 G 的片段，避免一个就绪片段只替代了旧等待片段，却遗留重复的有效计算结果。

Finding 保存实际采用结果的 plan_fragment_refs。参考对象修订时按这些来源片段的 reference_dependencies 判断影响，不能因为历史 Plan 曾引用某片主体壁，就撤销当前已改用其它主体壁的结论。关系的来源、置信度等审计属性不进入普通结构确认指纹；关联目标和实际参考选面仍参与确认。

### 10.12 产品/成型属性的独立审核

2.3.0 的 annotations 使用 Worker 第 8.7 节记录格式。Hermes 为每个有效 Annotation 建立 surface_attribute 审核组，按 kind 折叠展示，所审内容为类别、值、实际几何引用和 properties。来源、置信度、时间及快照句柄不改变审核指纹；实际内容变化只重审对应属性。已退役记录不再生成待办。

用户确认原内容时，只提交 Hermes 审核记录；修改类别值或选面/选边时，先通过 annotations.revise 提交 Worker，再原子保存返回投影和新审核组。该动作沿用几何修改意图日志、版本冲突和恢复保证。HTTP 与 Agent 使用 revise_annotations，包含 expected_revision、annotations、retire_annotation_ids；Worker 仍持有唯一几何权威状态。

同一张面可以分别确认外观、定/动模及型腔/型芯侧属性，不将这些状态塞进 Feature.kind。分型边界保存 edge 引用；初版 Viewer 可以用相邻面作粗定位，必须标明是关联面而不是精确边线。面属性可在 Viewer 中修改值和选面；边界的边引用通过契约/API 修订，边选择交互与精确曲线制品后续完善。

属性审核不自动伪造规则 Factor；只有明确的本体映射才可把属性转换成业务事实。当前 G 不读取这些属性，因此属性修改不派发一轮无关几何计算；相关规则输入仍按已有缺失事实流程确认。属性自动识别属于后续算法覆盖，本轮用明确标识的候选数据验证接收、修订、审核、重启恢复和复用。

实施记录（2026-10-28，2.3.0）：已接通 revise_annotations、HTTP PATCH discovery/annotations、修改意图提交、独立 surface_attribute 审核及面/边修订恢复。review_context 从已保存的能力元数据读取 annotation_kinds，不为读取审核界面启动识别。Desktop 支持新增面属性、改值和选面；分型边界明确显示关联面粗定位。属性确认不会误确认同名 Feature，也不会触发当前无关 G 的重新计划。

验证：54 个 DFM/审核路由 Python 测试文件共 470 项通过，另有 2 项旧可选环境用例跳过；Desktop 6 个文件、25 项交互测试和 TypeScript 检查通过。真实 Worker 用例覆盖同面多属性、独立确认、修改后重审、非法修改不采用、Worker 异常退出后恢复面/边引用，以及原有测量、规则、证据和异步 HTML 回归。拓扑摘要已包含实际发布的边及其邻面映射，两侧按同一结构校验。

这些属性专项证据不代表总体改造完成，计算批次的后续实施记录见第 10.13 节。完整 Desktop 应用验收及匹配安装包仍需完成。本轮未替换用户配置中的 EXE；接入本轮源码须使用匹配的 2.3.0 构建，不能混用旧 Worker。

### 10.13 依赖片段与计算批次分开

计划片段仍以 Feature/G/context 为最小依赖单位，不因批量调用而合并审核、失效或完成身份。Hermes 从当前就绪且未执行的片段中选择传输批次，只合并同一逻辑快照和同一能力版本的请求；相同 Feature/context 合并 geometric_ids，同一 G 只发送一次。返回结果按 Feature/G/context 找回所有来源片段，分别保留 plan_fragment_ref，不在公共协议中增加 task_id 或 Check 路由。

首批优先选择已具备输入的 Check，例如带孔 Boss 柱的柱壁厚度与参考主体壁厚度。传输批次由 `runtime/geometric_batches.py` 选择，`geometry_batch_max_requests` 默认软预算为 64 个不同的 Feature/G/context 请求。同一特征和上下文的请求尽量放在一起。不同快照、不同能力版本、待审核或缺输入的片段分别处理。

**计算与发布分开调度**

1. JobManager 对一次执行保留一份独立的计划和输入。每个发布窗口开始和计算返回时检查审核保存状态、计划版本和输入是否变化。计划被替换后，旧计划的发布不能写回当前完成状态或问题列表。
2. 首个窗口先发一批。后续按 Worker 实际调用耗时估算约 45 秒内可计算的批数。同一计划、快照、指标组合、能力版本和审核上下文最多合并 4 个传输批次发布。这个目标只控制刷新频率，单次 Worker 请求仍受原批量和超时设置约束。
3. 每个传输批次先保存独立增量，登记到 Run 的恢复日志。窗口结束时冻结累计结果，由一个后台线程依次更新累计表、规则判定、Viewer、完成片段及问题。下一窗口可同时计算。发布线程忙时最多保留下一窗口的计算结果，避免积压多个大模型副本。
4. 发布提交与计划版本核对在同一把锁内完成，保留后续批次已登记的增量。等待审核或封版前先等发布结束。取消、缺项或发布失败的窗口不能标记为完成。已提交的窗口仍可查询。

**数据位置与恢复**

| 数据 | 保存位置与用途 |
|---|---|
| `GeometryRunBuffer` | Hermes 内存，按结果绑定身份更新 G，按快照复用全模型扫描。只在同一个 Run、输入摘要、工作文件路径内复用。恢复执行时从累计表读取一次。 |
| `geometric_batch_*.incremental.json` | 每批独立文件，记录 `snapshot_id`、`fragment_refs`、`results`、`scalar_artifacts` 等。同一次执行内同一快照首次写入 `model_scan`，内容不变时 `model_scan_ref` 指向同目录保存该内容的增量文件名。归档时整组保留。 |
| `geometric_results.json` | 每个发布窗口原子替换一次，包含完整的 `model_scans`。规则判定与最终报告使用累计表。 |
| 进度与项目记录 | 等待报告期间只读取进度摘要，进入报告动作时校验绑定的报告版本。项目提交保留本次变化与已有的未发布增量。最终封版仍校验共享制品和几何证据。 |

验收时检查首批 Viewer 能否在全部计算完成前显示，多个批次是否共用一份扫描数据，计算中修改计划、取消、失败及恢复后是否保留正确的已完成片段。局部发布与最终封版的覆盖信息和三角形定位精度可不同，结果对比应选择同一阶段。

### 10.14 共享几何制品的元数据复用

预览、识别和小批次计算引用同一份 preflight、render_scene 和 topology_map 文件。Hermes 缓存这些文件的 SHA-256、大小及少量快照元数据；不缓存第二份 primitives、faces、edges 或完整 JSON 树。绝对文件路径、文件身份、大小及纳秒时间组成缓存签名，签名变化后重新读取。缓存有数量上限，返回副本，不能让调用方修改缓存内容；不同项目不按文件名复用。

批次期间可复用未变化制品的已验证摘要，Viewer 只取 scene/topology 的快照头，不为两个编号反复解析大型网格。最终封版前对共享文件强制重新计算完整 SHA-256，并与已登记制品描述比较，随后继续既有几何证据内容校验。文件修改、替换、读取期间变化或摘要不符不能靠旧缓存放行；签名缓存不是最终内容证明，也不缓存运行中的结果表、用户确认或规则结论。

本优化仅在 Hermes 进程中保存小型元数据，不引入 Redis、会话 SQLite 或新公共 RPC 字段。性能验证需要记录真实文件读取/JSON 解析次数，覆盖重复调用、文件变化、缓存回收、副本隔离及强制内容校验；不能只看总测试数量或仅用计时宣称所有大型模型已经达标。

共享制品不为每个 Run 再复制一份。Viewer 的 scene_path、topology_path 等路径相对于 Viewer 清单自身所在目录，不能只取原始文件名；引用跨项目子目录时仍须解析到同一项目内部的真实文件。预览、识别和分析三个 Viewer 入口采用同一规则，测试必须实际读取引用目标并核对网格/拓扑身份，不能只断言清单文件存在。

实施记录（2026-10-28）：geometry/artifact_metadata.py 提供有界 LRU，最多保存 64 个文件、每个文件最多 64 KiB 的小型摘要信息。预览、识别、批次校验和 Viewer 共用该入口；运行结果表和人工状态不进入此缓存。Windows 路径 stat 与句柄 fstat 的时间语义不同，因此句柄检查使用文件身份、大小和修改时间，路径自身的完整签名另外作读前/读后检查。

验证：56 个 DFM/审核路由 Python 文件共 492 项通过，2 项旧可选环境用例跳过。真实 Boss 分析证明未变化的 render_scene、topology_map 各解析一次，预览、识别、首批分析 Viewer 的引用目标均可实际读取且快照身份一致；最终封版拒绝缓存签名未变但内容被修改的共享文件。Desktop 6 个文件、25 项交互测试及正式 build 通过。构建包含未提交工作区源码，不能当作可追溯的正式安装包发布。

### 10.15 真实 Electron 三维验收

Viewer 清单携带所属 project_id。嵌入视图优先使用调用方的项目身份，独立弹窗从清单恢复；两者同时提供但不一致时拒绝加载，不能把 A 项目的几何修订发到 B 项目。弹出窗口保留原有分组确认和人工修订入口，仍通过 Hermes API 提交，不直接修改 Worker 或磁盘 JSON。

审核提交同时携带读取时的 revision 和 expected_snapshot_id；后者使用 review_context 已返回的 Hermes snapshot_id，不是新的一套任务或算法 ID。进度、Run 状态和制品登记可以推进项目 revision，但不能改变所审几何快照。快照仍一致时，按内容比较后提交，并保留期间的运行结果；快照或确认组内容变化则明确冲突。人工修订准备与提交两次校验几何身份，不能把允许无关进度更新解释成允许覆盖并发几何修改。

tests/tools/dfm/test_desktop_native_viewer.py 显式启动已构建的 Electron main、真实 preload 和生产 renderer，隐藏窗口并把 userData、Hermes 项目隔离在临时目录。使用真实原生 Worker 导入 STEP、识别主体壁、计算壁厚；仅规则使用标记为 fixture:not_production 的测试阈值，不依赖远程规则包。检查预览、识别和分析三个弹出窗口均能读取共享制品并渲染非空模型，分析画布在尚无 report_html 时已有红色问题像素。

此用例复现并修复 Electron 入口仅接受 dfm_viewer.json、拒绝 dfm_discovery_viewer.json 的问题。入口现在接受两类已使用的文件名，并检查文件大小、Viewer 契约、场景/拓扑路径和问题数组；普通 JSON 不能因为改名就成为 Viewer。启动引导采用假引导以避免下载安装，但不替换 IPC、文件读取、几何数据或三维渲染。

重现命令在 Hermes 根目录执行；需先安装 Desktop 工作区依赖、DFM extra，并完成 npm run build --workspace apps/desktop：

```powershell
$env:DFM_DESKTOP_E2E = '1'
$env:DFM_GEOMETRY_E2E_EXECUTABLE = 'D:/workspace/occt-worker/out/install/session-2.3.0-verification-20261028/bin/dfm-geometry.exe'
& 'C:/Program Files/Git/bin/bash.exe' scripts/run_tests.sh tests/tools/dfm/test_desktop_native_viewer.py -j1 -q
```

该专项已在本机通过；它证明实际 Electron 展示链路，不代替聊天上传交互、两轮逐组点击和最终安装包的完整验收。完整框架验收仍按第 10.3 节逐项核对，不以单个窗口截图宣称所有工作完成。

本轮最终验证（2026-10-28）：开启真实 Electron 验收后，57 个 DFM/审核路由 Python 文件共 493 项通过、0 失败，另有 2 项旧可选环境用例跳过；Desktop 6 个文件、25 项交互测试及最终正式 build 通过。Worker 完整原生测试 120 个用例、79,161 条断言通过；独立安装后的公共会话/文档契约 9 项、内部 JSON 制品契约 16 项通过，精简 PATH 下的解析几何消费端联调 5 项通过。未完成项仍是 Desktop 从聊天上传、两轮逐组操作到报告预览的整段验收及正式发布包验收，不把已通过的三维专项扩称为完整应用验收。

后续实测：test_desktop_two_round_workflow.py 已通过真实 Electron、Hermes HTTP 路由和原生 Worker 完成两轮逐组确认、局部方向提交、面属性修订及异步 HTML 演示。报告摘要和 Viewer 的实际红色高亮均可见，网格/拓扑 ID 相同，STEP 只导入一次。修复了独立弹窗丢失项目身份和无关进度导致审核 409 的问题。最新回归为 58 个 Python 文件、500 项通过，另有 2 项旧可选环境用例跳过；6 个前端文件、26 项通过，TypeScript 检查通过。输入由实际 DFM API 登记，不把此证据扩称为所有自然语言聊天场景已认证。

### 10.16 小型 G 结果与判定工作表的内存复用

runtime/result_documents.py 统一管理 geometric_results 和 evaluations 两类小型工作表。写入者原子落盘并预热结构化内存投影；规则、定位、Viewer 和报告读取者复用该投影，不在每个阶段重新读取和解析同一 JSON。缓存按绝对路径和文件版本隔离，返回独立副本；外部修改或原子替换使旧缓存失效，摘要不匹配不能继续使用旧数据。

缓存只保存小型结构化结果，不装载 scalar_field、render_scene 或 topology_map；最多 32 份文档，单份编码体积 4 MiB、总编码体积 16 MiB，Python 对象开销另计。超过预算照常使用磁盘，不删减记录。阶段制品仍原子写入并 flush/fsync 用于恢复/追溯，最终封版强制读取实际 G 文件并核对摘要；内存命中不是跳过最终校验的理由。累计表可更新，已发布 geometric_batch 和最终结果清单保持不可变。本项不新增 Redis、会话 SQLite 或公共 Worker 字段。

验证（2026-10-29）：结果文档专项 16 项通过，覆盖写后预热、并发独立副本、冷启动、替换/篡改、单份及总量预算、跨项目隔离、原子写失败和非有限数值拒绝。真实 Boss 多批用例记录实际读取次数：累计 G 和判定工作表在规则、证据和 Viewer 阶段不再读取文件；成功最终封版仅对 G 文档强制读取一次，判定文档继续复用内存。重复查询仍检查文件签名，不能把“不重新解析”理解成不检查文件身份。

最终框架回归：59 个 DFM/审核路由 Python 文件，516 项通过、0 失败，另有 2 项旧可选环境用例跳过；其中真实 Electron 两轮确认、局部方向、属性修改、报告前高亮及异步 HTML 演示均实际执行。前端 6 个文件、26 项及 TypeScript 检查已通过，生产 renderer/main 构建已验证。Worker 仍为已验证的 bundle 2.3.0 构建，本次 Hermes 工作表缓存没有改变 C++ 或公共 Schema；原生与独立安装证据见第 10.15 节及 Worker 第 8 节。该结论只覆盖本轮框架范围，不表示全部识别算法、远程规则数据或正式发布包已经认证。

### 10.17 1.12.0 运行包与 V1.0.11 发布规则接入

2026-10-29 已将 `dfm-geometry-exe/windows-x64` 更新为 Worker 1.12.0，包含 EXE、运行库和 bundle 2.3.0 Schema。当前 config.yaml 使用此路径，无须修改 executable。使用 Desktop 的 `HERMES_HOME=C:/Users/developer/.hermes` 执行 doctor，外部 OCCT 可用、常驻会话就绪，HTML 所需 Playwright 和 Chromium 可用；内部 PythonOCC 不在本次所用 .venv 中，不影响配置的外部后端。

远程最新快照和本地安装均为 `RS_INJECTION_MOLDING_BASE@V1.0.11`，87 个概念、183 条关系、64 条规则，原包内容 SHA-256 为 `80e1a88e80cd9f9b098d497e7c48b69f4fe356e900900ca8092dd431a380b33e`。规则包中主体壁 FEATURE_WALL 的 `feature_kind` 为 wall；`ontology/catalog_contract.py::catalog_feature_kind` 将其投影到 Worker 的 main_wall。该映射只用于运行时绑定，不修改原包、发布摘要或 Mold 数据。

解析模型 rounded_boss.step 联调用实际发布条件和 acceptance_criteria_json：ABS、未填充、常规热塑性注塑。柱壁最大厚度为 2 mm，邻近主体壁厚度为 3 mm，比值 0.6667。非外观规则 R_HOLLOW_BOSS_WALL_THK_001 的区间为 0.5～1，判定通过；外观规则 R_HOLLOW_BOSS_WALL_THK_002 的区间为 1/3～0.5，判定不通过。两场景均由包内规则编译，不在 Worker 中定义业务阈值。

上述调用通过 Hermes 的真实识别 Provider、GeometrySessionPool、规则编译器和 EvaluationEngine。STEP 仅导入一次，两个 G 各求解一次；第二次业务判定命中两个 G 结果缓存，证据仍可定位。Hermes 运行目录内的 EXE 另通过 26 项公开 JSON、9 项会话、5 项解析几何与消费端测试。

本次 Hermes 回归覆盖 61 个 DFM/审核路由文件，560 项通过、0 失败，包含新版 Worker 的原生会话、几何修订、参考壁和多批计算；2 项 Electron 专项及 2 项旧可选环境用例未启用。Windows 冷读取用例显式推进外部写入的 mtime，避免同一文件系统时间戳内的等长写入影响签名失效测试；签名伪装时强制读取摘要的独立用例继续保留。

当前 Worker 发布 24 个 G，可对齐本包 45 个 G 中的 21 个。其余指标继续作为未覆盖项处理；本次不补写规则、不迁移 Mold 数据，也不把未实现算法标为可用。Worker 的合并、构建及安装细节维护在其会话文档第 8.11 节。本次未重新执行 Electron 界面专项。

### 10.18 带孔 Boss 柱的显示名称与识别入口

结构类型统一使用 hollow_boss，技术指标使用 G_HOLLOW_BOSS_*，页面显示“带孔 Boss 柱”；规则匹配不要求证明其螺钉用途。当前 Worker 的 10 类公开结构识别及范围，维护在 Worker 会话文档第 8.12 节。Hermes 依据实际 capabilities 请求识别，不以旧静态目录中的 placeholder 状态代替当前能力声明。

2026-10-29 排查确认：Worker 1.12.0 的能力声明、Hermes 确认页源码、问题分类源码及 V1.0.11 规则概念名称已采用新名称；当时本地 Desktop dist 仍包含 8 处旧功能名称标签。已重新构建 Desktop，并补齐三维特征列表中主体壁、实心 Boss 柱的中文标签。

源码更新后，开发模式重新运行 `npm run dev --workspace apps/desktop`；使用 dist 的启动方式需执行 `npm run build --workspace apps/desktop` 并关闭重开 Desktop。已经加载到窗口中的旧脚本不会随磁盘构建结果自动替换。已生成的历史 HTML 报告为静态文件，需重新生成才使用当前报告标签。

规则包 explanation_text 可能保留原始 Excel 工作表名称，属于来源追溯字符串；不改写不可变发布包，也不拿工作表名称推断当前 Feature 类型。历史 Feature/Check ID 在界面仅映射显示名，不回写其身份，不恢复旧 Worker 执行接口。现行研发文档与示例统一使用 `hollow_boss`、`FEATURE_HOLLOW_BOSS`、`C_HOLLOW_BOSS_*`、`G_HOLLOW_BOSS_*`；新增指标是否可用仍以规则发布物及 capabilities 为准。

### 10.19 待确认、已确认结果与选面编辑

候选 Feature 仍保存在会话和恢复记录中；页面按同一份后台确认状态投影成两个互斥列表，不复制特征对象。

| 状态 | 页面行为 |
| --- | --- |
| 尚未确认 | 显示在待确认组，可定位、编辑选面；已确认结果为空 |
| 确认成功 | 从待确认移出，按类别进入已确认特征列表 |
| 保存修改后的选面 | 保留 Feature ID，旧确认失效，新的确认组返回待确认 |
| 保存失败或版本冲突 | 保留草稿，不移动条目，刷新或重试后以后台结果为准 |

范围、方向和面属性的确认独立维护；页面分为可折叠的“结构特征、属性标注、出模设置”三大组，待确认项与已确认项留在各自大组内。结构确认后从候选列表移入已确认列表；范围和属性仍可定位与修订，不计为重复 Feature。局部结构组引用已有 Feature，不创建第二个实例。

三维选面使用当前 topology_map 的面身份建立反查索引，优先级为结构特征、属性标注、出模设置。只索引同一输入和拓扑快照的引用；边标注通过相邻面粗定位。同类重叠优先较小范围，Boss 的纯参考壁面不抢占主体壁归属，出模设置优先局部范围。选中后自动展开大组和子组、滚动并标记条目；同一对象重复选中也可重新展开。索引随快照更新，在编辑模式下不触发导航。

MAIN 保留为 Worker 内部整件范围。Discovery 写入候选范围后，Hermes 仅在它的主方向与项目已确认 pull_dir 一致且来源为 user_confirmed 时，通过现有 forming_scopes.revise 和恢复日志同步确认；已确认状态重复调用不再修改。review_context GET 保持只读，局部范围、结构和方向仍分别审核。页面只显示“整件主出模设置”，不把 MAIN 当作特征或要求重复确认。

编辑步骤：在待确认条目点击“编辑选面”，或在已确认特征上点击“编辑”；黄色为当前选面，单击面添加/移除，拖动左键旋转、右键平移、滚轮缩放。编辑区显示已选数量、新增/移除数量，并提供保存、恢复原选面和取消。当前编辑修改面集合，不修改 STEP 形状或 Feature 类型。未保存时暂停其他确认操作；保存请求固定当前项目版本及审核快照。

已完成分析的项目也可以修订当前特征；保存后使用服务返回的最新 discovery Viewer 路径，回到审核界面，不继续将旧运行的 Findings 当成修改后结论。原报告保留为历史制品，相关计划和问题由后台按依赖失效，重新确认后再更新分析。编辑草稿期间延迟载入后台推送的新 Viewer，避免进度刷新清空选面；跨项目切换仍清理旧草稿。

Worker 在删面时同步收敛 parts 与内部角色面表，防止旧部位仍引用被删除的面。新增面若未能归入已有部位，返回 unassigned_geometry_refs 诊断，页面显示“新增面待分区”；需要自身部位的 G 返回 ambiguous_scope，明确的参考关系测量可以继续，不把新增面悄悄归成外壁或孔壁。

定位利用当前显示网格与拓扑映射选择较少遮挡的视角，再平滑转动相机并缩放到目标。面包围盒与有上限的三角形遮挡查询复用同一网格，不重新加载 STEP，不旋转原生模型坐标。相机选向为显示辅助，不能保证单一视角同时看见全部内部表面。

本轮验证：DFM 前端 38 项测试通过，覆盖候选迁移、分析完成后编辑、草稿保护、保存失败重试及新审核制品切换；Hermes 原生修订/参考依赖/确认 30 项、Worker C++ 106 个用例与 40 项公开契约通过。真实隐藏 Electron 两轮专项执行了定位、确认后队列移除、编辑入口与取消、属性修订及异步报告；相机选向与投影边界另有真实三维数学测试。运行包仍为 1.12.0 / bundle 2.3.0，选面修复构建指纹为 099c746a9ce3e078d6c58285a32c54f443b06a955aa95a6772fae700316263d9。

2026-10-30 三类列表与选面导航验证：前端 42 项通过，覆盖结构、属性、局部及全局设置的优先定位、重复展开、问题记录重叠和编辑选面。DFM Python 回归 545 项、审核路由 7 项通过；原生用例验证主方向同步的幂等性，以及不同方向的候选不会自动确认。重新构建 Desktop 后，真实隐藏 Electron 两轮流程通过结构确认、局部审核、属性修改及异步 HTML 报告。当前能力未覆盖的规则仍记录 coverage_gaps，不能将“无需重复 MAIN 审核”理解为全部规则已完成检测。

### 10.20 确认列表与出模轴线编辑

三大类内的待确认与已确认列表分别显示，零待确认项不渲染对应标题、空桶或提交按钮。已确认结构使用特征详情，属性与出模范围保留各自的已确认条目，不混到“0 组待确认”之下。

Desktop 在当前显示网格上绘制出模方向箭头，默认原点为对应范围的显示包围盒中心。向量使用模型坐标；旋转手柄与 `[x,y,z]` 输入双向同步。平移原点属于当前三维视图的内存状态，可在本窗口会话中保留，不进入 Worker、规则或 G 缓存键。没有明确局部方向时不默认填 Z。编辑期间冻结后台 Viewer 替换，暂停其他几何编辑和确认；保存固定 revision 与 expected_snapshot_id，失败保留草稿。

方向保存沿用 `/discovery/review/direction`。局部方向走原有 forming_scopes.revise 与前置确认检查。主方向发生变化时，在几何修改意图日志下调用 forming_scopes.analyze，复用当前模型和 FeatureStore，重新生成倒扣候选。Worker 使原局部范围及旧关联失效；Hermes 原子提交新快照、pull_dir、发现缓存身份和相关确认/结果的失效，再同步确认新的 MAIN。未变化的结构和人工选面不重识别。方向分析失败不提交新事实或切换当前快照；恢复日志可重放该异步分析和后续确认。

已通过前端向量与草稿测试、真实 Worker 方向修订/失败回退/会话重建，以及实际 Electron 鼠标旋转、平移、取消恢复和局部方向保存的两轮流程。Worker 随包 EXE 已重新编译，公共字段和 bundle 2.3.0 保持一致。

最终验证（2026-10-30）：前端 46 项、DFM 与 CLI/审核 Python 回归 566 项、Worker 原生 106 个用例通过；真实隐藏 Electron 两轮专项另行开启并通过，实际执行了旋转和平移手柄。Desktop build、ESLint、Ruff 通过。当前用户配置的随包 EXE 已更新，doctor 确认外部后端、常驻会话、Playwright 和 Chromium 可用；EXE SHA256 为 3EC3712042FE55F3892D9A7CB5C12F4C5DA01D632F62ADFD64A789D07D114D4F，原 EXE 备份于 Worker 的 out/backups/hermes-runtime-before-direction-editor-20261030。

### 10.21 倒扣编辑入口与编辑前会话恢复

审核面板顶部提供倒扣范围入口，优先定位待确认范围；没有待确认范围时定位已确认范围。点击后展开所属大组和列表并滚动，日常刷新保留用户的折叠选择。每个待确认范围提供“确认范围”，调用原有 review/confirm 并仅提交该组 ID、当前 revision 与 snapshot_id；其他勾选项继续保留。大组标题显示待确认数量，已确认的倒扣条目继续提供范围与方向编辑。

倒扣范围的方向入口与范围入口并列。范围编辑器可以在未改动选面时切到方向输入；存在选面草稿时先保存，避免切换丢失修改。第一轮可提前暂存退出方向：HTTP 端以当前范围/局部结构审核状态选择暂存或正式确认。暂存仍通过 forming_scopes.revise 写入 Worker，但 status 为 candidate；Hermes 新建待确认的 local_direction 组，不撤销独立的范围确认。前置组确认完成后再正式提交，G 的执行门禁仍要求 confirmed，不因存在非空向量就启动计算。

Desktop 在开启范围/方向编辑前调用 POST discovery/review/prepare，携带当前 expected_revision 和 expected_snapshot_id，随后按返回的最新审核状态定位对象。准备接口允许同一模型已知的旧审核快照刷新到当前快照，返回 review_refreshed；未知快照或模型已经变化时拒绝沿用。该操作恢复 Worker 会话，必要时在无人工几何修订的项目上重新生成自动识别状态；新范围不再包含原 ID 时提示用户重新选择，不沿用旧句柄。已有人工修订但恢复日志不可用时拒绝覆盖原数据。

open_model 可指定 expected_snapshot_id。当前合并版本严格要求恢复日志与运行 Worker 的构建身份一致；远端 1.13.x 分支的跨版本恢复名单不适用于本地 3.0.0 / bundle 2.5.0，未纳入本次合并。恢复先校验全部持久化面／边引用，再逐步重放；每一步结果须匹配原 result_state_sha256，所需快照头必须存在。构建、拓扑或结果不符时拒绝恢复，不改写原步骤及其 SHA。恢复日志写入使用独立临时文件，完成 flush/fsync 后原子替换，失败时仅清理本次临时文件。明确重新识别时先归档 session-recovery.json，再开启新的语义分支；原生模型在同一 Worker 中仍可复用。GET review_context 保持只读。

topology_map 的面目录须覆盖原生模型的全部面，包括暂未生成显示三角形、triangle_refs 为空的面。无显示三角形不等于该面不存在，不能因此漏掉恢复修订引用所需的拓扑身份；Hermes 仍按输入哈希、拓扑快照和实体身份校验，不补造网格或忽略无效引用。远端原修复配套 Worker 1.13.1 / bundle 2.4.0；本地 Worker 3.0.0 已按源 B-Rep 生成完整面目录，本次保留本地运行包。

远端 1.13.1 / bundle 2.4.0 历史验证（2026-11-05，非本次合并验收）：Worker 122 项、Hermes DFM 回归 562 项、最终运行包原生／Electron 专项 83 项、前端专项 47 项通过，类型检查及构建通过；上述测试集有重叠，不合计为独立用例数。使用正式 Windows 依赖组合，在隔离副本上完成 8.stp、phoneShell、螺钉柱及含人工修改的 1.stp 各两次冷恢复和热态 prepare_review；逐步原语义 SHA、审核状态、manifest／journal 及源项目文件保持不变。8.stp 的目录由 1056 补全为 1059 个面，198、207、702 的 triangle_refs 为空。复杂模型冷恢复仍需约 39–73 秒，热态准备编辑约 0.2–2 秒；该轮修复恢复失败，不宣称识别算法本身提速。

开发模式提前优化 React、ReactDOM 及三维控制器依赖，避免首次打开方向编辑器时触发依赖重优化而混用 React 版本。启用这项配置后需重启 Vite 开发服务并重新加载 Desktop；单独重建 dist 不会替换 5174 开发服务已加载的模块。

验证：前端 46 项通过；完整 DFM 与审核/启动回归通过。原生恢复专项覆盖缺失头、Worker 构建变化、旧日志归档和人工修订保护。构建版与使用独立缓存的 Vite 开发版均通过实际 Electron 两轮操作：从倒扣范围编辑切到退出方向输入，先暂存，再确认范围、局部结构与方向，最后生成报告；窗口 pageerror 监听未捕获异常。本次新增 Python 接口与 Vite 配置需分别重启后台和开发服务后生效。

### 10.22 审核快照更新与编辑冲突

审核快照会随着分组确认、补识别和人工修订推进。编辑入口传递同一份 ReviewContext，revision 与 snapshot_id 成对使用，不能分别从列表和 Viewer 读取。编辑前准备负责取得当前状态；保存接口仍要求版本与快照匹配，二者承担不同职责。

Desktop 打开编辑时记录对象的原始内容。保存前读取最新审核状态，比较模型身份及当前对象：范围比较类型、选面和方向，结构比较类型、选面和部位，属性比较类型、选面和值。

| 保存时发生的变化 | 处理方式 |
| --- | --- |
| 其他分组更新，当前对象和模型未变 | 使用最新 revision 与 snapshot_id 提交草稿 |
| 校验后又发生一次并发更新 | 重新读取并比较，满足条件时最多再提交一次 |
| 当前对象已修改、删除，或模型已变化 | 保留草稿，停止覆盖，显示冲突提示并禁用保存 |
| 用户点击“重新载入最新区域” | 同一模型下用最新对象替换草稿；模型变化或对象删除时退出旧编辑，重新选择 |
| 确认操作遇到旧快照 | 刷新确认列表，提示用户核对后重新确认 |

后端不放宽实际修订的版本校验。旧快照提交仍返回 geometry_edit_conflict，并提供 current_snapshot_id 和 refresh_review 操作提示；前端只有验证对象未变后才重新提交。Worker 快照无法恢复属于另一类错误，继续按上一节恢复，不能通过忽略 409 解决。

验证：前端 50 项、DFM 与 CLI/审核 Python 回归 567 项、Desktop 构建通过。真实 Electron 两轮流程分别在打开方向编辑前及草稿保存前推进其他属性快照，方向保存与异步报告均通过；前端另覆盖当前对象被修改时保留草稿、主动重新载入和保存期间并发更新后重试。

### 10.23 几何编辑等待时间与未修改保存

编辑准备可能需要恢复模型及审核快照，实际修订还需要提交恢复日志、更新确认组和生成 Viewer，不能沿用普通 Desktop 请求的 15 秒等待时间。Hermes 的 review_context 返回 edit_timeout_ms，取现有 dfm.geometry.timeout_seconds 加 60 秒提交余量。Desktop 的编辑准备、范围/特征/属性保存、方向保存和分组确认使用该时限；普通读取仍使用通用超时。该字段属于 Hermes HTTP 审核接口，Worker 的 v2 字段保持原样。

局部方案点击“修改”或“补充缺失信息”后，当前卡片显示“正在准备编辑…”及等待秒数，并说明几何会话已释放时需要先恢复；失败原因显示在同一卡片，允许用户重试。准备成功后才打开编辑草稿，准备期间禁用重复请求，其他编辑路径保留全局等待提示。范围保存期间显示“正在保存范围并更新审核状态”，禁用重复保存及取消。请求超时或连接中断不代表后台事务已经撤销：应读取当前审核状态再决定下一步，不能自动重复提交。版本与对象冲突保护继续按上一节处理。

范围选面、类型和模式均未变化时，后端返回 unchanged=true，不调用 Worker、不创建快照、不撤销原方向或确认，也不重编译计划。只有引用顺序变化同样视为未修改；引用中的模型与拓扑身份仍须一致，旧审核快照不能绕过校验。真正修改范围时，重新确认范围、局部结构及方向的门禁保持不变。

PATCH discovery/scopes/{forming_scope_id} 返回最新审核状态，并保留修订结果中的 viewer_manifest 和 unchanged。Desktop 根据返回的 Viewer 更新显示，避免保存成功后继续展示旧运行结果。

本地计时使用当前项目的独立临时副本：1045 个特征、120 个成型范围，未修改范围保存约 0.3 秒，修改选面保存约 4.7 秒，会话恢复约 29 秒。计时不包含性能分析器开销，耗时会随模型和运行环境变化；原项目未被修改。

验证：前端 51 项、完整 DFM 与 CLI/审核 Python 回归 568 项、原生修订与恢复/HTTP 审核专项 35 项、Desktop 构建通过。真实 Electron 在三维模型上修改倒扣选面，将实际保存调用延迟 16 秒，确认窗口持续显示保存状态、HTTP 状态读取保持可用，保存完成后继续两轮确认并生成异步报告。

## 11. 单轮识别改造清单与验收

本节为单轮方案的开发、联调与交付入口。第 10 节的旧实施和测试记录不能作为本节已经完成的证据。

### 11.1 实施顺序

| 顺序 | Worker 交付 | Hermes 接入 |
| --- | --- | --- |
| 1 契约 | 扩展公开成型方案字段与候选来源；私有面索引不进入协议；同步能力、Schema 与响应白名单 | DTO、协议校验、能力／版本检查及例子使用同一字段名 |
| 2 单轮编排 | 全模型结构、属性、倒扣与局部方案在一轮内整理，coverage 记录真实缺口 | 单次启动业务识别、跟踪内部 job，统一发布可审核状态 |
| 3 快照与索引 | face_id 多归属索引、owned/reference、原子修订与恢复 | 同版公开语义投影、按正向引用生成 UI 导航；不依赖索引下载 |
| 4 分组确认 | 保存已确认机构与方向的派生快照，计算前严格校验 | 三大组与按成型范围的单组方案确认；取消必经局部补识别和三段门禁 |
| 5 计算与报告 | G 从已有快照取部位、关联和方向，不重新导入模型 | 按依赖生成片段、去重 G、即时问题／高亮、后台 HTML |
| 6 发布 | 真实 EXE、Schema、构建身份和实现范围一致 | 配套安装与真实 Desktop 全链路验证，不只替换文档或版本号 |

本次公开成型方案扩展使用 bundle 2.5.0，契约名仍为 dfm.geometry/v2，引擎开发版本为 1.13.0。版本来源分别为 Worker 的 schemas/protocol-versions.json、vcpkg.json 和 Hermes 的 runtime/process.py；旧 2.3.0 EXE 不接入本次源码。私有索引不因内部实现变更而增加公共字段。机制候选与面索引不新增本体规则表，规则的 Feature／Check／G 语义保持现有职责。

### 11.2 本次实现与验证记录

2026-11-03，单轮会话框架已完成本地跨端验证。Hermes 基线为 099403550552，Worker 基线为 7fb0a2f31a98，均包含本次未提交改动；不能只用 HEAD 还原本次构建。正式合入时补充最终提交号。

| 内容 | 实现入口与本次证据 | 边界 |
| --- | --- | --- |
| 单轮识别与模型复用 | feature_recognition/occt_cpp.py、runtime/process.py；真实模型预览、结构与方向分支合并、后续 G 共用一次导入 | 一轮可含多个内部 Job；不要求确认后再做局部识别 |
| 私有面索引、参考面与不可变修订 | Worker SnapshotState / FaceMembershipIndex；完整 CTest 120 项通过 | 索引仅在 Worker；公开投影不带反向索引；不代表所有几何算法完成 |
| 审核、计划与恢复 | contracts.py、review.py、service.py；原生编辑、冲突、重启恢复、依赖与自动续算回归通过 | 一个局部 forming_scope 组，结构独立审核；只有实际依赖受阻 |
| 智能体工具 | tools/dfm_tool.py、skills/manufacturing/dfm-analysis/SKILL.md；参数与提示使用单轮方案，工具/技能测试通过 | 草稿用 stage_forming_direction；整组确认与草稿保存分开 |
| Desktop | 类型构建通过，12 个文件的 56 项界面测试通过；真实 Electron 模型展示与单轮审核流程通过 | 覆盖两类面、机构/方向草稿、整组确认、并发编辑保护、报告前高亮及异步 HTML |
| 超过缓存容量 | Worker 与 Hermes 各以 300 个有效 G 需求验证；结果及 Check 汇总完整、证据可读、STEP 导入一次 | 256 只限制 Worker 加速缓存，不截断已返回结果；未改成 LRU |
| Job 与结果发布 | 原生队列测试覆盖两个模型、容量 busy、续租/取消、终态资源释放；Windows 结果发布短暂锁重试测试通过 | 一个几何任务线程；持续文件权限错误仍失败并保留旧版本 |
| Hermes 回归 | 实际安装 EXE 上 62 个文件，586 项通过、0 失败；另以相同哈希的构建 EXE 补跑 6 项参考壁场景通过 | 安装目录缺少测试专用样件导出器，6 项在那里跳过；另 2 项旧可选环境用例未执行，均不计通过 |
| 配套安装 | 独立安装与 Hermes 运行目录均为 1.13.0 / bundle 2.5.0；58 个文件逐一核对，doctor 的会话与 HTML 环境可用 | 当前为本地验证包；自然语言聊天全场景、正式发布流程及工程精度认证另行验收 |

运行目录仍为 dfm-geometry-exe/windows-x64，不需要修改现有 executable 配置。独立安装位于 Worker 的 out/install/session-1.13.0-20261103，旧运行目录备份位于 out/backups/hermes-windows-x64-1.12.0-20261103。EXE SHA-256 为 91ddeeab870f5cfd68271e72da34a1cb35706970f319c0eb8ca7744a12e486a8，dependency_fingerprint 为 c46079439281c7699b5fd286afb34ded533251fcd1f2ca133c560198d1cb0087。重构建后重新记录，不据版本号假定二进制相同。

本机原始验证记录保存于 Worker 的 out/validation/single-round-1.13.0-20261103：validation.json 记录源码/安装哈希、命令、通过与跳过数量，目录内保留完整回归日志。此目录是本地产物，团队交付时将它上传到测试归档位置；规范文档保留场景、版本和复现入口。

本次没有补齐自动外观、定/动模、型腔/型芯、分型边界或滑块/斜顶方案算法；其 not_implemented、null 与 coverage 缺口继续保留。未同步或修改 Mold 数据库和远程规则包。300 项用例中的规则数据明确为框架 fixture，不是生产规则审核结论。

#### 测试代码与 FLOW 场景对照

| 场景 | 现有验证入口 |
| --- | --- |
| FLOW-01、02 单轮与缺口 | test_native_session_transport.py、test_native_review_prepare.py；Worker test_json_contracts.py |
| FLOW-03、04 多归属与版本 | Worker test_snapshot_state.cpp、test_session_service.cpp |
| FLOW-05 分组与依赖 | test_review_groups.py、test_reference_dependencies.py、test_geometric_batches.py |
| FLOW-06 提交冲突 | test_native_geometry_edits.py、test_geometry_edit_commits.py；Desktop dfm-review-edits.test.ts |
| FLOW-07、08 超过容量与证据 | test_native_session_transport.py 的 300 项用例；Worker [cache-capacity] |
| FLOW-09 排队与控制 | test_native_session_transport.py 的 native_job_capacity 用例 |
| FLOW-10 重启恢复 | test_native_geometry_edits.py、test_native_review_prepare.py、test_manifest_journal.py |
| FLOW-11 高亮与异步报告 | test_desktop_single_round_workflow.py、test_reporting_html.py、test_field_evidence.py |
| FLOW-12 终态与持久化 | test_native_reference_workflow.py 的失败/取消/缺失/篡改场景，test_jobs.py、test_manifest_journal.py |

这些用例验证框架行为。团队仍须用实际工程模型测算法精度、极大模型的耗时与峰值内存，并完成正式发布验收；不以小样件通过数量代替这些工作。

### 11.3 联调验收范围

| 验收场景 | 必须证明 |
| --- | --- |
| 单轮全类别 | 本轮识别倒扣区内外结构、属性、倒扣面和方案候选；没有固定“确认后再识别”的请求 |
| 不同面集合 | 倒扣面不等于全部成型面，前端与 G 不混用两者 |
| 多归属与参考 | 一张根部圆角面关联 Boss 与圆角实例；参考主壁标为 reference，不污染 Boss 自身选中 |
| 候选与缺口 | 未知机构／方向保留备选、null 与 coverage；算法未实现不能输出成功空列表 |
| 审核解锁 | 成型方案单组确认，结构引用不重复；未确认方向只阻塞依赖它的 G |
| 索引一致性 | 人工删面、改属性、改范围、退役对象后无旧归属；内部空项、未知面有明确语义；公开消息无私有索引 |
| 版本与恢复 | 两个项目／拓扑／快照不串用；新快照不改旧任务；恢复后正反向记录一致 |
| 性能 | 同会话 STEP 只导入一次；记录索引构建、查询、修订耗时和内存；不在每次进度刷新复制全图 |
| 业务闭环 | 柱壁两个 G、规则判定、初步／精确定位及异步报告走同源有效状态 |
| 缓存超过容量 | 有效需求数量大于 256，累计结果不截断；缓存淘汰只影响复用；已返回证据仍可读取 |
| 分层与公开边界 | G 计算前后语义快照不变；Job、G 缓存和业务结论分开；所有普通响应／事件均不含面索引 |
| 异步与并发 | 同 Worker 的几何 Job 排队、控制消息可处理；不把多个就绪片段或一次识别误称为算法并行 |

跨仓库开发分工及逐场景交付要求见[任务清单的框架联调验收](注塑件%20DFM%20特征识别与几何计算开发任务清单%20V1.0.md#单轮会话框架联调验收)。

允许显式 fixture 验证编排与数据一致性；模拟结果不能用作正式算法能力或工程认证。各项分别记录“设计／开发中／专项通过／联调通过”；完整用例和配套运行包通过前，不标记新版已交付。

### 11.4 三维审核交互

以下交互接入本节单轮方案。局部成型方案仍用一个 `forming_scope` 组，成型面与倒扣面分别编辑，机构与方向可以保存为草稿；不恢复第 10 节的三段确认或确认后的自动补识别。

2026-11-04 审核优化状态：完整候选展示、统一方案草稿及局部批量接受已实现，基于团队 460ee2a84 完成自动验证和用户本人前端操作验收。Worker 的自动机构、退出方向等算法缺口仍按第 11.2 节保留，本次不改变公开协议或补做算法。

最终 Desktop 构建通过，DFM 前端 17 个文件 161 项、后端审核路由 19 项及原生编辑 11 项通过。真实 Electron 单轮专项 1 项通过（83.6 秒），覆盖四项本地草稿一次确认、慢保存期间 HTTP 响应、取消、可选暂存、完整候选直接接受、MAIN 与异步报告；既有删除／批量交互 2 项和相机／菜单 3 项也通过。

双产品在独立 profile 和项目副本中完成自动 UI 检查：phoneShell 为 153 个特征、4 个局部方案，螺钉柱为 1045 个特征、119 个局部方案。两者真实候选均缺机构或方向，保留缺项提示与禁止批量确认状态；双面高亮、未知方向无箭头、编辑后取消保持原内容与确认状态均通过，螺钉柱列表按 50／100／119 项逐批展示通过。原始项目文件哈希未变。完整候选直接确认与批量行为使用明确的测试候选验证，不能据此宣称 Worker 的机构或方向算法已完成。

局部方案默认显示只读摘要，完整方案提供“确认方案”和“修改”；缺项方案标明缺少的机构、成型面或方向，并提供补全与稍后处理入口。三维区域同时区分倒扣面与成型面，重叠面仍保留两种含义，方向箭头取当前方案的有效候选；未知方向不画箭头。已确认方案保留修改入口，MAIN 沿用已有整件审核行为。

进入修改后，两类面、机构和方向共用一个草稿；切换编辑项不提交中间状态。取消恢复原方案；“暂存”保存 candidate，明确“确认方案”才提交完整方案及用户确认。编辑、请求失败或实质版本冲突时保留草稿，成功后以服务返回的快照与审核状态刷新，不直接在前端将状态改为已确认。

Desktop 沿用 `POST /api/dfm/projects/{project_id}/discovery/review/direction`，局部方案请求新增 `action=stage|confirm`（省略时为 stage，保持既有调用语义）及 `undercut_geometry_refs`，连同既有成型面、机构和方向一起提交。stage 只暂存；confirm 校验完整方案后直接通过一次 `revise_forming_scopes` 提交，不先 stage 再 confirm。已确认且内容未变化时返回 `unchanged`，保留原计算结果。两个动作均沿用当前 revision、snapshot_id 与恢复事务校验；这只是 Hermes 审核接口扩展，不新增 Worker RPC 或模型工具。

发现覆盖记录以 `(feature_kind, forming_scope_id, context)` 为身份，快照保存可选的 `forming_scope_id`；缺省与 `null` 等价。同类、同上下文的不同局部范围必须保留，同一范围的真正重复仍拒绝。Session 状态行可省略 `covered_geometry_ref` / `unresolved_geometry_ref`，规范化产生的 `null` 也可保存，不据此改变覆盖状态或人工确认要求。跨产品验证须包含多个局部范围及真实快照往返，不能仅凭单一简单样例通过判定契约正确。

| 操作 | 行为与边界 |
| --- | --- |
| 特征卡片与评分 | 待确认和已确认结构共用紧凑卡片，显示中文名、实例编号、状态、识别置信度及关联面数；展开详情查看子类型、参数、完整 ID 和面引用，待确认卡片的删除入口也在详情中。置信度最多一位小数，有效 0% 保留；未提供评分与无效评分分别提示，人工确认不改变原评分。该评分仅辅助核对识别结果，不代表 DFM 合格率；兼容历史 Viewer，不迁移旧会话。 |
| 单条确认与排序 | 卡片“确认”仅提交当前结构审核组，其他勾选项保留，沿用既有版本校验及批量确认。默认原始顺序，可选择“低置信度优先”；仅排序各结构类别内的待确认项，同分保持原序，无有效评分置后，编号、勾选和定位按原对象身份保持，仍每批显示 50 组。 |
| 删除误识别项 | 待确认的结构、属性、局部成型方案提供独立删除入口；不删除 CAD 面。未填完整的局部方案也可删除，已确认对象和整件 MAIN 不提供删除。 |
| 编辑选面 | 可以只移除部分面后保存。结构、属性不能保存空集合；成型方案沿用团队约束，两类面中一类可清空，但另一类须保留。删除整个对象使用删除入口。 |
| 类别高亮 | 点击结构类别可高亮该类别全部对象，再点取消；高亮与确认勾选分开，不改变审核状态。 |
| 批量接受 | 保留现有“接受全部可确认项”和“确认选中组”；局部方案列表新增“接受全部可确认方案”，仅提交点击时已有且符合条件的局部 forming_scope 组，不含 MAIN、结构与属性。机构、方向或成型面缺失的方案继续待处理，不自动补默认值，不循环提交新出现的组；反馈实际接受和剩余缺项数量。 |
| 取消与折叠 | 再次点击同一特征、同一类别或画布空白可取消高亮；切换或取消时同步收起原活动类别，避免累计展开。 |
| 鼠标与相机 | 左键自由旋转、中键平移、滚轮围绕指针位置等比例缩放（包括画布空白处，无需选面）；保留原滚轮方向、单次灵敏度和缩放上下限。正交投影下允许连续跨越上下极点，拖动方向手柄期间暂停相机操作。 |
| 空白处右键滑移 | 上、下、左、右四个标准方向，以及右上“摆正视图”、左下“适合窗口”；标准方向按模型坐标，摆正取最近的轴向，两者均同时回到整个模型中心并适合窗口，不保留局部放大；单独“适合窗口”只调中心和尺度，保留当前朝向。 |
| 对象右键菜单 | 模型表面有审核对象时提供取消高亮及适用的删除操作；同面多对象先选目标。空白右键单击及无审核对象的模型表面不显示视图菜单。 |

滑移从空白处按下右键开始，移动达到 8 px 后显示环形菜单，松开执行选中方向。在中心 32 px 取消区内松开不执行，仍按住时可以继续拖向其他方向；按 Esc、移出画布、失焦或指针中断会立即取消。临近边缘时菜单平移避让，先移入中心解除保护，再拖向目标；未回中心直接松开不执行。图标和命中区域使用同一坐标；四个方向采用同姿态、同尺寸、居中的立体方块。画布另有随相机旋转的立体方位提示，不增加可点击视图入口。

删除接口为 `POST /api/dfm/projects/{project_id}/discovery/review/remove`，携带 `review_group_id`、`expected_revision` 和 `expected_snapshot_id`。提交前重新校验待确认状态与目标内容，不能用旧列表删除已被其他窗口修改或确认的对象。结构删除记录与输入模型身份绑定的排除决定，重投影及 Worker 会话恢复后继续过滤；属性删除与局部方案退役沿用原生修订事务。删除使相关计划失效，保留 CAD 几何、旧快照与历史报告。

编辑、删除、保存与批量确认互斥。选面或方向草稿期间延迟后台 Viewer 替换；对象变化或删除时保留草稿并显示冲突，用户可取消或明确重载。已完成分析的项目修订后使用服务返回的 discovery Viewer，旧 Findings 不作为修改后的结果。删除请求沿用审核接口的 `edit_timeout_ms`，超时不能当作事务已撤销而自动重试。

验证入口：前端 `dfm-review*.test.*`、`dfm-feature-workflow.test.tsx` 及相机/菜单/导航测试；后端 `test_review_removal.py`、`test_native_geometry_edits.py` 与 `test_dfm_review_routes.py`。真实 Desktop 依次执行 `test_desktop_single_round_workflow.py`、`test_desktop_review_interactions.py`、`test_desktop_view_menus.py`，使用配套 1.13.0 / bundle 2.4.0 验证草稿、整组确认、删除恢复、批量接受、菜单、自由旋转及报告链路。启动器和测试使用独立 profile 与项目，不修改日常使用数据。

本次验收要求：完整候选无需编辑即可确认；四项修改一次提交且无中间确认；两类面重叠高亮、未知方向清除箭头；局部批量接受不纳入 MAIN/结构/属性并跳过缺项；取消、暂存、失败和冲突保留预期状态。phoneShell 与螺钉柱分别验证真实模型及多方案列表；人工补齐或 fixture 候选必须标明来源，不用它证明自动机构或方向识别已完成。


## 12. 本地算法与远端编排整合

采用 Worker 3.0.0 / bundle 2.5.0。Schema bundle 版本按集成约定保持 2.5.0；默认使用 Hermes 自带的 `dfm-geometry-exe/windows-x64`。相邻 Worker 仓库的 `out/install/hermes-subprocess` 仅作为显式配置的开发安装路径；发布时必须整体同步 EXE、运行库、Schema 和许可证。

- Worker 提供不可变语义快照、拓扑面索引、成型候选和客观 G 计算；Hermes 维护审核组、依赖计划及规则求值。取消全局 `reviews.commit`；每次 `features.revise`、`annotations.revise`、`forming_scopes.revise` 单独原子发布。
- 保留本地 STEP 兼容、射线预算、缓存和 `fields.prepare` 接口。Hermes 识别结束后和正式测量前均不再自动预热；正式测量由 OCCT 按需计算并缓存，后续请求继续复用有效缓存。
- 基础场是可重建缓存，不加入语义快照恢复日志。恢复哈希排除主壁算法两项计时统计，仍验证几何、参考关系、覆盖率、预算及诊断状态。
- `G_SCOPE_DRAFT_MIN` 支持通配 Feature 类型；Hermes 仍按发布 Check 的 Feature 范围筛选，并传入 `feature_role=body`。现有规则发布格式和专用 G 保持原有语义；部位专用请求由显式 context 指定，未擅自重写本体规则。
- 无方向厚度只等待自身及所需参考特征组。通用主方向交集拔模还依赖相交局部范围的面归属确认；未确定局部机构和方向不会阻塞无关指标。
- Web 可保存当前组或全部已就绪项，保留其他草稿；局部范围冲突单独报告。Worker 与独立 Web 保留手工创建/改类能力，Hermes 继续使用已有结构选面、部位、参考关系及范围修订入口。
- 多次 RPC 允许部分成功；Hermes 沿用修改意图日志和崩溃恢复，不以一个全局确认调用覆盖已成功的组。

验证入口：Worker 的 CTest、`web/npm run check`、`web/review-ui-smoke.py`；Hermes 使用 `scripts/run_tests.sh tests/tools/dfm tests/hermes_cli/test_dfm_review_routes.py tests/dfm/test_service_normalization.py -j 4`，设置 `DFM_GEOMETRY_E2E_EXECUTABLE` 指向配套安装、`DFM_GEOMETRY_SCHEMA_ROOT` 指向同包 Schema。真实模型及报告测试使用隔离的 HERMES_HOME。本次不替代历史的人工 Electron 聊天全场景验收。

历史 2.4 基线回归结果（非本次 2.5 验收）：Worker CTest 184/184；Hermes 实际运行包回归 567 项通过，另使用同哈希构建 EXE 补跑需要样件生成器的 14 项，合计 581 项通过。4 项条件测试跳过（2 项 Electron 桌面验收、2 项 pythonocc 旧后端 E2E）；Web 12 组单元检查、真实 API、真实浏览器及 7 种窗口布局通过。Hermes 安装的 58 个配套文件已逐项校验，EXE SHA-256 为 `f21abd2f4bb77c898709e4969ab70f1449e771f3ad51a5d5c5644619783b3c7a`，能力依赖指纹为 `231ae0f3b87294f3a1e3eaeb5050708b833b016059e1926605c8dab92a7454b8`。


## 2.5 版：一次确认后的计算与覆盖

- 审核前不自动预热整模型测量场；原始模型、拓扑和显示资源先准备。
- 一次确认保存失败时停止后续保存、计算、判定和报告。成功前缀作为草稿保留；修正同一编辑并成功保存后解除阻断。不允许依赖失败主体壁的 BOSS 偷用旧主体壁继续计算。
- 同快照的全部就绪 G 请求先合并，再交 Worker 规划同计算器的共享计算。传输层不再默认每 8 项拆分。
- `geometrics.compute` 的 `model_scan: true` 请求确认后的整模材料厚度和主方向拔模扫描，结果放在 `diagnostics.model_scan`。该扫描与特征是否识别完整无关；局部方向只计算实际请求面。Hermes 将扫描摘要保存在 Geometric 结果的 `model_scans` 中。
- 不再以采样覆盖率或 `quality.measurement_coverage` 筛选操作数。`status=ok` 的有效数值直接进入规则选择、单实例和多实例评估，旧产物的覆盖字段也不改变结果。保留真实失败、缺失值、非有限数值、单位及几何身份校验；采样诊断不降级报告，也不阻断已有问题发布。
- 识别器 `coverage=complete`、人工审核状态、测量覆盖各自独立。报告中的完整性范围是已计划检查，不代表证明没有漏识别，也不代表数学上的连续几何极值证明。
- Worker 保留现有厚度定义和采样精度，本次不新增根部材料厚度指标。安装与测试使用 `F:/Github_pull/occt-worker-migration/out/install/hermes-subprocess/bin/dfm-geometry.exe`，连接按 bundle 2.5.0 校验。

失败确认后允许修正草稿，但这不会解除计算阻断；需对原失败区域重试确认成功。重试身份使用稳定的区域标识，不使用随编辑变化的审核组版本。Hermes 支持 `DFM_GEOMETRY_EXE` 环境变量；显式 executable 配置优先于环境变量；均未指定时默认查找 Hermes 自带的 `dfm-geometry-exe/windows-x64`，最后回退系统 PATH。

## 13. 成型归属防误判与筋根部证据（2026-11-04）

本节补充此前“主方向交集拔模依赖局部归属”的约束：所有需要成型范围的拔模 G 都必须遵循确认归属。Hermes 规划时纳入相交局部范围及其未选定备选面的审核依赖；Worker 在读取 G 缓存前再次校验，防止直接调用绕过。

- 主方向交集拔模排除已确认的局部成型面；未知归属、局部机构或方向未确定时返回 `missing_context`、空值和 `quality.forming_assignment.status=pending_review`，并保留待确认面、范围及原因。
- 专用拔模保持原有定义，无法完整适用确认范围时返回 `unsupported`，不自动改成交集指标。
- 整模主方向场是基础数据。`diagnostics.model_scan.forming_assignments` 单独记录归属，报告保留 `analysis_coverage.forming_assignment_gaps`；物理场 ready 不能消除待确认项。无方向厚度仍可独立计算。
- 筋的 `parts.root_fillet` 属于本体，`parts.reference_support` 是参考面。`diagnostics.root_connections` 和 `root_contact_edge_refs` 提供真实接触边及稳定拓扑引用；只有匹配到实际主体壁才派生 `supported_by`。现有 Feature 适配器原样保存这些部位、诊断与关系。
- 人工改选使旧根部证据和派生支撑关系失效，标记 `requires_geometry_validation`。`validated_paths` 仅证明已记录路径，不保证复杂根部完整覆盖。本次不新增根部材料厚度指标。

运行验证继续使用 `F:/Github_pull/occt-worker-migration/out/install/hermes-subprocess/bin/dfm-geometry.exe`。


## 14. 测量实例与异步进度的职责边界（2026-11-04）

请求身份 `(feature_id, geometric_id, canonical context)` 表示需要计算什么，不能用作唯一测量结果身份。Worker 对局部圆角、壁厚过渡等请求可以返回多个物理位置；这些结果通过 `quality.measurement_instance_id` 区分。Hermes 保留每个实例的数值、依据和来源，禁止覆盖为最后一条、取极值替代全部结果，或仅删除重复校验。

- 一个请求返回一条未命名结果，或者返回全部具有不同实例 ID 的结果。混合命名与未命名结果、重复实例、未请求的 G、遗漏请求仍是协议错误。`geometry/result_identity.py` 统一实例校验，结果索引与持久化 ID 均包含实例身份。
- `evaluation/cases.py` 在规则选择之前建立物理实例用例。`identity` 操作数按相同实例 ID 配对；历史无门槛、无实例外观选择的绑定保留未命名单值共享行为；带门槛或实例外观选择的绑定禁止隐式广播。缺少对应实例时保留不可判定，禁止跨位置配对。明确指定 minimum/maximum 等聚合的操作数仍读取完整序列，例如逐过渡门槛可使用明确声明 `maximum` 的整片主体壁台阶计数。评估来源记录实例 ID。
- 外观 G 的 `quality.appearance_class` 为 `appearance/non_appearance`，两类选面集合使用不同的稳定实例 ID；只有明确的 `measurement_not_applicable: appearance_scope_empty` 才跳过该空类别。非空选面无法测量仍不可判定。过渡 G 的同一实例只有支持面分类一致时才返回类别，混合或缺少支持面以 `appearance_classification_reason` 说明原因；Hermes 不猜测优先类别。带门槛的分类优先读取门槛 G 的同实例结果，不能因下游长度缺失阻止已知 false 门槛跳过。
- 特征覆盖的身份是 `(feature_kind, forming_scope_id, context)`。不同成型域不能被当成重复覆盖，域 ID 必须从 Worker 保留到发现快照。
- RPC 读取线程仅解析、分发应答，并为每个正在等待的 job 保存一个最新状态槽；不调用业务回调、不写项目清单。等待 job 的业务线程消费状态，进度最多每 0.5 秒交付一次，静止时每 5 秒保活，终态始终交付。取消、错误、产物和完成结果不作为可丢弃进度处理。
- 计算请求按 Feature/context 分组后以软预算分批，复用同一模型快照和基础场；普通 G 先于外部薄钢 G，最后一批才声明 `finalize_phase=true`。实时进度保存为小型 `progress.json`，不推进业务 revision；结果和生命周期仍提交项目恢复日志。预算与部署见[部署文档](dfm-deployment-environment.md#大模型计算的预算与进度2026-12-10)。
- 非法后端配置在加载边界拒绝。doctor 的能力盘点与“配置的后端是否就绪”分开；默认配置的探测结果不能证明非法配置可用。桌面保留失败项目的模型并显示失败原因，重新打开会话仍从工具记录恢复此状态。

8-8.stp 隔离实测使用原附件和当前安装 Worker：发现 485 个特征、9 个成型域，保留 8 条独立成型覆盖；已就绪的 4 个分片返回 88 条测量结果，88 个结果 ID 唯一。几何请求约 15.4 秒返回，业务进度日志 16 条；修复前同一模型产生 1254 条进度日志并约 9 分钟后在结果身份校验处失败。

本轮使用明确标注的模拟材料/结构确认，仅用于软件验收，不是实际工程批准。44 个实例评估中 40 项通过、4 项因壁厚过渡采样覆盖不完整而不可判定；另 9 个成型相关分片继续等待审核。没有把部分结果当作完整 DFM 合格报告。

本轮验证：DFM 回归 64 个文件、605 项通过；桌面相关 72 项测试通过，TypeScript 检查及生产构建通过；另启用真实 Electron + Worker 验收，验证预览、发现模型和问题高亮。实际 profile 的 doctor 显示 occt_cpp_external / dfm.geometry/v2 / bundle 2.5.0 可用，重启后 Gateway ready。规则服务连接超时仍需修复部署环境，本轮使用本地规则包 RS_INJECTION_MOLDING_BASE@V1.0.9。

## 15. 远端审核交互与本地主流程适配

2026-11-06，以本地 `470ebb1fe` 为基线合并远端 `c618db225`，采用选择性适配。合并记录保留双方提交历史；本节描述相对本地基线的实际增量，前文各版本的测试记录不作为本次验收结果。

| 范围 | 本次处理 |
| --- | --- |
| 桌面审核 | 接入统一成型方案草稿、完整候选直接确认、局部方案批量接受、类别高亮和取消选择；保留本地分析失败后显示原因并继续保留模型的行为。 |
| 相机与菜单 | 接入独立模型画布、自由旋转、中键平移、空白右键滑移菜单和对象菜单；选面、编辑草稿与后台刷新继续互斥。 |
| 删除待确认项 | 接入结构、属性和局部成型方案的删除。结构排除决定按输入模型哈希持久保存；重识别、快照投影和会话恢复后仍过滤该特征及其关系，并使相关计划失效。CAD 几何与历史报告保留。 |
| 保存失败与重试 | 删除操作纳入本地保存失败阻断。失败后禁止确认其他组或删除其他组来绕过阻断；以稳定的组类别和目标 ID 识别重试，原操作保存成功后恢复工作流。 |
| 局部方案依赖刷新 | 局部方案确认、修改或退役时，同时刷新依赖其面归属的主方向任务，并使相应旧结果失效；根据历史与当前审核组追踪依赖，避免主方向任务一直停在待审核。无关范围和厚度任务继续复用。 |
| 恢复日志 | 接入独立临时文件、独占创建、flush/fsync、原子替换及仅清理本次临时文件；重放前检查全部持久化拓扑引用，继续逐步校验语义哈希。 |
| 构建兼容性 | 保持严格的同构建恢复，未引入远端 1.13.x 的旧构建迁移名单；完整保留本地 Worker 3.0.0 / bundle 2.5.0 运行包，不混入远端 1.13.1 / bundle 2.4.0 的 EXE、DLL 或 Schema。 |
| 本地计算与契约 | 保留通用 G 的 `*` 适配、项目规则绑定、按依赖计算、整模扫描、成型归属校验、多实例结果和进度合并；两处自动预热仍关闭。发现覆盖保留成型域身份，省略或 null 表示未指定域，空字符串无效。 |

本次没有新增 Worker 公共 RPC，也没有恢复 `reviews.commit`。新增的删除路由属于 Hermes HTTP 审核接口；Hermes 内部发现快照 Schema 补齐可选 `forming_scope_id` 和可空面引用，与既有 Worker 响应对齐。

运行包 `dfm-geometry-exe` 的全部 Git 内容与本地基线保持一致。验证使用随包 EXE；需要模型生成器的测试另使用同 SHA-256 的本地构建 EXE：`8f96c8b7b22ce685146546498e2a3fe988c00d737554a33d9c9e46e36ba5ae8f`。测试 profile 与项目均隔离。

本次验证结果：

- 后端使用 `scripts/run_tests.sh tests/tools/dfm tests/hermes_cli/test_dfm_review_routes.py tests/hermes_cli/test_dfm_command.py tests/tools/test_clarify_tool.py tests/dfm/test_service_normalization.py -j 4`，最终 75 个文件、762 项通过。2 项旧 PythonOCC 后端 E2E 因可选环境未安装而跳过，8 项 Electron 用例单独启用。
- 前端查看器及 Viewer 事件共 18 个文件、182 项通过；TypeScript 检查、Desktop 生产构建通过。
- 真实 Electron 专项共 8 项通过。发现依赖续跑和高 DPI 截图问题后，重跑审核交互、单轮流程及视图菜单 3 个文件、6 项全部通过；覆盖完整方案确认、暂存后继续、删除后 Worker 冷恢复、实际鼠标操作及异步报告。基础查看器和 Agent 审核续跑各 1 项也已通过。
- 保存失败重试、历史审核组依赖失效、无关任务保留、恢复日志不被失败替换等回归通过。桌面测试截图统一使用 CSS 像素，服务器退出等待覆盖实际连接关闭时限，不修改产品显示或 HTTP 超时配置。

本机日志保存在 Worker 仓库 `out/hermes-plan2-review`，最终后端日志为 `python-tests-final.log`，桌面复测为 `desktop-e2e-recheck.log`。真实拓扑上的 fixture 规则和人工成型候选仅验证软件链路，不表示自动识别能力或工程精度已完成认证。

## 识别覆盖阻塞与 Worker 升级（2026-12-14）

远端接口兼容：保留 `G_HOLLOW_BOSS_HOLE_BOTTOM_FILLET_R`，空 context 仍直接测量孔底内圆角；同时保留 `G_HOLLOW_BOSS_FILLET_BOTTOM_R` 加 `fillet_location=hole_bottom` 的入口。两个入口复用同一原生测量及证据，通孔仍按真实语义返回不适用。随包 Worker 包含 56 项 G，兼容基线固定为远端提交 `3cf6fe26e` 的 43 项公开 G，并保留本地新增能力。接口兼容测试检查旧 ID、单位、作用域和原有 context 属性；不能用新增指标数量抵消删除旧接口。

`incomplete_inventory` 表示算法覆盖不足，不是尚未回答的用户问题。增量计划仍保留可续接的持久化状态；运行与工具摘要将其呈现为 `needs_attention`，附带 `wait_details.blocking_reasons`，不建议继续轮询。真正存在的待答输入仍单独保留。补全覆盖后，可追加替代片段并恢复执行，原片段不改写。

计划重建时，Worker 的 `capability_version` 变化必须使旧片段失效，优先于按属性、方向或特征范围进行的局部复用。不得将旧构建的片段交给新构建执行。

同一特征、G 与成型域可能存在多个上下文片段；重建时每个父片段只能被匹配一次，避免多个新片段反复替代同一旧片段、遗漏其他旧构建片段。

本次 Worker 修复采用 STEP 边与面的已声明 B-Rep 容差校验 pcurve/三维边对应关系，继续验证探测点位于裁剪面内部；没有强制设置完整覆盖，也没有增加模型编号特判。同构建恢复校验继续严格执行。旧构建项目只有在独立重放、逐步比较确认特征和人工修订保持一致、完整备份后，才可执行有证据的维护迁移；持久化快照使用逻辑 ID，不使用临时会话句柄。

## 倒扣区域置信度（2026-11-16）

Desktop 局部成型方案卡片对 `kind=undercut` 显示“倒扣识别置信度”，直接读取 Worker 的 `forming_scopes[].diagnostics.region_confidence`。后端快照投影、`FormingScopeRecord` 持久化与审核接口已保留 `diagnostics`，无需新增 RPC 或重复计算评分，也不使用 `candidate_solutions[].confidence` 代替倒扣区域评分。

与当前 OCCT 倒扣算法一致，区域评分为种子平均置信度的 80% 加种子覆盖率的 20%，范围为 0～1；它是原始倒扣区域的识别评分，不代表退出方向可靠性或 DFM 合格率。卡片按百分比显示，最多一位小数，零分保留为 `0%`；旧结果缺少字段或为 null 显示“未提供”，非数值、非有限值或超出范围显示“不可用”。待确认和已确认卡片均展示原值，人工确认或修改方案不重新计算此评分，也不由分数改变方案确认条件。
