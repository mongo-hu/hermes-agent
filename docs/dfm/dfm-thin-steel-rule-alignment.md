# 薄钢规则包与 Worker 技术指标核对及调整清单

## 外部薄钢宽高配对（/20 设计，待实现）

Worker 在最终快照上按型芯、型腔和退出方向分组。倒扣及跨成型区暂缓，孔槽内部单独走孔芯计算。普通外部缝隙只保留 0 < t < 10 mm 的有效测量。双侧持续扩张且角度和大于 20° 是 Worker 候选过滤条件，Hermes 不据此新增业务规则。

| 输入 | Hermes 使用方式 |
|---|---|
| 宽度 t | 读取最低有效侧壁处的净距。开口宽度只用于确定狭窄段范围。 |
| 高度 H | 读取同一截面从实际底面到连续狭窄段终点的高度。测宽偏移不扣减。 |
| 宽高配对 | 同一快照、同一规则目标、相同 `quality.measurement_instance_id` 才可配对。缺 H 时保留 t，依赖 H 的判定标为不可确定。 |
| 展示与追溯 | 保留原始 Check 结果。按物理通道归组，采用同一见证的宽高和截图，独立窄口分列。 |

示例：槽底 0 mm，0.3 mm 处测得 t = 1 mm，4 mm 处台阶扩宽至 12 mm，共同开口为 8 mm。取 H = 4 mm。仅当规则包要求 H/t 时计算 4，并用包内阈值判定。

沿用现有 G 及自动收尾接口。切换版本时核对 Worker 构建指纹并重算受影响的几何结果。验收时核对同一物理位置的证据、排除原因和规则结果。算法详见 OCCT Worker 仓库 `docs/gap-width-analysis-design.md`。

## 历史核对记录（2026-12-07）

更新：2026-12-07。在外部缝隙修复与区域归组基础上，补充孔槽自身六个 G，并扩展异形槽的底部有效截面与局部结果配对。规则包仍为 V1.0.15，没有修改规则阈值或数据库记录。

## 1. 核对结论与依据

2026-12-07：`gap.stp` 真实复算保留六条失败规则判定，归组为两处薄钢风险区域；间隙约 0.316、0.323 mm，同处高度为 13、8 mm。报告补齐嵌套面引用、无标量场测量线截图及统一薄钢分类。当前使用 Worker `quality.gap_region` 的拓扑通道身份，替代仅按重合见证归组；Desktop、报告统计、明细、结论、建议及 Agent 文案输入共用同一展示分组。每处只显示一次，关联 Check 折叠保留，3D 定位高亮来源面并集。原始 Check 判定不丢失，扫描 partial 也不改为通过。

审查基线规则包已有薄钢内容。本期相邻结构缝隙对应 **7 个 Check、14 条规则、14 个 G**；另有圆孔自身、槽自身两个 Check，各两条规则，合计 **9 个 Check、18 条规则**。

Worker 与 Hermes 已对齐外部缝隙六个 G 和孔/槽自身六个 G。外部缝隙仅保留 t < 10 mm，H 取最窄位置；孔/槽自身独立测宽、深和底厚，不采用该筛选上限。计划、规则、证据和区域归组已用真实 STEP 验证；凸台、普通柱、卡扣及其他增材仍随识别能力后续完善。

| 核对项 | 实查结果 |
| --- | --- |
| 2026-12-03 核对远程 latest | `RS_INJECTION_MOLDING_BASE@V1.0.15`，Schema 5，released |
| 发布时间 | `2026-11-26T09:53:55.319281Z`；远程元数据的 released_at 未附时区，包内 published_at 明确为 Z |
| 2026-12-03 核对本地数据库 | 同一 V1.0.15，安装时间 `2026-12-02T04:43:40.794995Z` |
| 内容 SHA-256 | `cf883da1bc797e7dcc95e714d36a2d424dca71500351bb0444c79ab722709db2` |
| 一致性检查 | 远程包通过哈希和现行 Schema 校验；本地数据库哈希、归档 JSON 与远程内容一致；配置未固定旧 snapshot |
| 本轮构建 Worker | `occt-dfm-geometry-3.4.2`，bundle 2.13.0；`out/build/session-v2/dfm-geometry.exe` |
| 本轮构建指纹 | `61992abb3bcd3a8b5aed61b6ca54197650b283c9ccbd49fffe20b99ed8f5210d` |
| 当前公开薄钢 G | 第 2 节外部缝隙六个；第 5 节孔/槽自身六个，共十二个 |
| 直接解析结果 | 用现有 Hermes `_resolve_operand_capability()` 与本轮能力核对，三类六个 G 均直接匹配；其余八个间距 G 暂不发布 |
| 本机安装状态 | `D:/workspace/occt-worker/out/install/hermes-subprocess/bin/dfm-geometry.exe` 已安装本轮构建 |
| Hermes 随仓包 | `dfm-geometry-exe/windows-x64/dfm-geometry.exe` 已同步完整 EXE、DLL 和 Schema，59 个文件哈希一致；静态能力与 EXE 一致 |
| EXE SHA-256 | `bbbf6ee03edbbc354b24346206362fa99848257362e8eccdbfa5b7517e94b89b` |
| Hermes 接入状态 | 外部二元组与孔芯三元组分别校验；规则依赖同批提交，经既有求值、证据和区域归组消费，自动副本不重复计问题 |

读取地址为配置的 Mold 后端 `/v1/dfm/publications/latest` 及其 artifact_url。当前数据库为 `%HERMES_HOME%/workspace/dfm/ontology/dfm-ontology.sqlite3`，对应包位于 `ontology/packages/RS_INJECTION_MOLDING_BASE@V1.0.15.json`。

审查副本和机械核对结果在本机 `D:/workspace/Mold/work/dfm-rule-audit/`。`remote-latest.json`、`latest-package.json`、`thin-steel-extract.json` 保存规则包核对依据；`worker-spacing-alignment.json` 是本轮六个 G 的解析结果。`alignment-check.json` 是改名前安装版的历史核对记录，不代表新构建能力。此位置不是部署目录。

## 2. 已发布的相邻缝隙指标

下表每个 Check 均有 `_001`、`_002` 两条规则，分别选择淬火硬钢、预硬钢。两个操作数的 aggregation 都是 `identity`。

| Check | 业务结构 | 宽度 G | 高度 G | 与当前 Worker 的对应情况 |
| --- | --- | --- | --- | --- |
| `C_WALL_SPACING` | 主体壁 | `G_WALL_SPACING_WID` | `G_WALL_SPACING_HEIGHT` | 已接入；`wall` 由 Hermes 规范为 `main_wall` |
| `C_RIB_SPACING` | 筋与相邻结构 | `G_RIB_SPACING_WID` | `G_RIB_SPACING_HEIGHT` | 已接入，类别为 `rib` |
| `C_HOLLOW_BOSS_SPACING` | 带孔 Boss | `G_HOLLOW_BOSS_SPACING_WID` | `G_HOLLOW_BOSS_SPACING_HEIGHT` | 已接入，类别为 `hollow_boss` |
| `C_PILLAR_SPACING` | 普通柱 | `G_PILLAR_SPACING_WID` | `G_PILLAR_SPACING_HEIGHT` | 包内是 `pillar`；Worker 是实心柱候选 `solid_boss`，尚未按本体完整分类，不能直接等同 |
| `C_PAD_SPACING` | 普通凸台 | `G_PAD_SPACING_WID` | `G_PAD_SPACING_HEIGHT` | 包内是 `pad`；当前 Worker 未公开此类型，不能直接用 `solid_boss` 替代 |
| `C_HOOK_SPACING` | 卡扣 | `G_HOOK_SPACING_WID` | `G_HOOK_SPACING_HEIGHT` | 包内是 `hook`；当前 Worker 未公开此类型 |
| `C_EXTRA_ADD_SPACING` | 其他增材 | `G_EXTRA_ADD_SPACING_WID` | `G_EXTRA_ADD_SPACING_HEIGHT` | 包内是 `extra_add`；Worker 的 `isolated` 是未识别连通残余，不等同于已确认的剩余增材 |

上述 14 个目录 G 都声明 `dimension=length`、`canonical_unit=mm`。本轮 Worker 发布其中六个；能力、显式请求和自动返回直接使用同一正式 ID，不新增通用 G 到本体 G 的别名映射。包内没有 `G_RIB_SPACING_MIN`，以本表的 `*_SPACING_WID` 为准。

Worker 公开类别为 `blend`、`chamfer`、`hollow_boss`、`main_wall`、`rib`、`solid_boss`、`isolated`、`round_hole`、`irregular_hole`，共九类。圆孔、槽形异形孔新增自身成型钢料 G，见第 5 节；圆角、倒角参与过渡和截面边界，不独立拥有薄钢 G。`isolated` 仍不等同于卡扣、普通凸台或其他增材分类。

## 3. 实际规则如何判定

七类 Check 的表达式经替换 G 名称后仅有两套，分别对应两种钢材。`acceptance_criteria_json` 外层为 OR，内层为 AND；宽度分段条件和 H/t 判定都在验收表达式内，`conditions_json` 只选择钢材，符合当前表设计。

| 钢材 | t 的区间，mm | 合格条件 |
| --- | --- | --- |
| 淬火硬钢 | `1 ≤ t < 1.5` | `H/t ≤ 2` |
| 淬火硬钢 | `1.5 ≤ t < 3` | `H/t ≤ 3` |
| 淬火硬钢 | `3 ≤ t < 10` | `H/t ≤ 5` |
| 淬火硬钢 | `t ≥ 10` | 宽度条件直接通过 |
| 预硬钢 | `1.5 ≤ t < 2` | `H/t ≤ 2` |
| 预硬钢 | `2 ≤ t < 3.5` | `H/t ≤ 3` |
| 预硬钢 | `3.5 ≤ t < 10` | `H/t ≤ 5` |
| 预硬钢 | `t ≥ 10` | 宽度条件直接通过 |

完整操作数情况下，淬火硬钢 t < 1 mm、预硬钢 t < 1.5 mm 均不满足任何合格分支。H/t 是 Agent 根据两个 mm 技术指标运算的无量纲比值，无须 Worker 新增比值计算器。本次不建议变更工程阈值。

`F_TOOL_STEEL_TYPE` 是规则选择因素，缺少钢材时不能擅自选择规则或默认一个类型。几何计算不依赖钢材，应先自动计算候选，再按业务需要补充钢材并判定。

## 4. 已确认的测量口径

| 项目 | 当前包的描述 | 当前实现 | 调整要求 |
| --- | --- | --- | --- |
| t | “临近钢料宽度” | 已识别结构侧面之间、位于塑料外部且无遮挡的局部三维最小净距 | 在本体 definition 中明确本期采用产品外部缝隙作为薄钢候选；不能当成产品壁厚、孔间塑料厚度或已验证模具实体厚度 |
| H | “临近钢料高度” | 最小 t 见证位置所在竖截面中，沿确认退出方向，从共同底部至开口的投影高度 | 已确认采用此处高度；不复用整个筋高、柱高或模型包围盒高度 |
| H 的可计算条件 | 未详细定义 | 验证两侧有效共同区间及共同底部，取较短侧有效开口；不要求两侧等高 | 无法确认共同支撑时保留非 ok 状态和原因，不填 0，不用整个特征高度替代 |
| 一条缝隙的代表值 | 本期约定已明确 | 每个局部通道取最小 t 与该处 H | 按同一 `measurement_instance_id` 配对；本期不搜索整段最大 H/t |

例如同一条局部缝隙测得最小 t=0.8 mm，该位置的底部至开口高度 H=8 mm，则宽、高两行共享物理实例 ID。H 不随意替换为其他位置的高度。Worker 的 `quality.height_definition` 为 `local_section_at_minimum_gap_floor_to_confirmed_opening`。本期不扩大到整段最不利 H/t；其他结果场景后续处理，已有未解析状态保持。t ≥ 10 mm 不保留的约定继续有效。

## 5. 圆孔、槽自身规则与测量

| Check | 已发布规则 | 依赖 G | 与本期缝隙扫描的关系 |
| --- | --- | --- | --- |
| `C_HOLE_THIN_STEEL` | `R_HOLE_THIN_STEEL_001`、`_002` | `G_HOLE_DIA_MIN`、`G_HOLE_HEIGHT`、`G_HOLE_BOTTOM_THK` | 检查圆孔对应的小型芯尺寸/深径比，不能用外部间隙 t、H 代替 |
| `C_SLOT_THIN_STEEL` | `R_SLOT_THIN_STEEL_001`、`_002` | `G_SLOT_WID_MIN`、`G_SLOT_HEIGHT`、`G_SLOT_BOTTOM_THK` | 检查槽自身宽度、深宽比及底部情况，不能无条件把通用间隙宽、高直接改名使用 |

两类 `_001` 均要求最小直径或槽宽 ≥0.8 mm。`_002` 按直径/槽宽是否小于 5 mm、底厚是否为 0，采用高宽比/深径比 ≤2、3、4、6 的四个分支；它们不是前述两种钢材的 2、3、5 分段规则。

`G_HOLE_TO_HOLE_MIN`、`G_SLOT_TO_SLOT_MIN`、`G_HOLE_SPACING_MIN`、`G_SLOT_SPACING_MIN` 是其他净距或边距概念，仍不接入本次薄钢计算。孔/槽自身六个 G 已独立接通，不冒用 `*_SPACING_WID/HEIGHT`。

| 当前实现范围 | 口径与边界 |
| --- | --- |
| 圆孔 | 解析同轴圆柱/圆锥孔的最小裁剪直径、孔深；自身轴线，无额外 context |
| 矩形槽 | 直壁矩形闭合孔、开放矩形槽；主/局部退出方向必须已确认，测量侧壁净宽和同一通道深度 |
| 通用异形槽 | 六边形、五角星、L 形、拆分平面壁及平面拔模槽；优先底部有效截面。侧壁变角接缝不算开口，台阶底局部配对 |
| 底厚 | 通孔验证两端开口后为 0；圆盲孔取轴向有效采样最小值，通用槽取对应局部测量位置下方的轴向材料弦长；不宣称任意曲面全局最小底厚 |
| 部分覆盖 | 曲面多高度采样及窄处加密、斜底或预算不足时，保留有效局部值并返回覆盖缺口实例；不当作全域合格 |
| 未支持 | 部分窗口壁面的掩码裁剪、样条圆孔测量和无法解析的局部终端，逐项保留原因 |
| 范围 | 孔芯不受外部缝隙 10 mm 上限约束；孔间塑料距离仍排除 |

规则包 `hole/slot` 在 Agent 中映射为 `round_hole/irregular_hole`，依据当前包“圆孔归 HOLE、非圆归 SLOT”的定义。每个实例的三项 G 共用身份，`quality.core_region` 给出物理芯身份，`core_section` 保留横向测量线；单孔多条规则失败只显示一个薄钢区域，全部规则来源保留。普通请求与自动收尾复用模型及数值缓存，自动副本不重复执行规则。

## 6. 完成状态与后续接入

已采用本体 G ID 作为唯一公开身份，Worker 内部复用一个薄钢求解器。两端不再设计第二套业务编号转换。以下将本轮完成、下一步接入和后续扩展分开记录。

| 状态/优先级 | 调整项 | 责任与具体交付 | 完成判据 |
| --- | --- | --- | --- |
| 已完成 | Worker 公开 G 对齐 | 三类六个 G 已用于 Capability、请求路由和自动返回；旧通用 G 不再发布，缓存与求解仍共享 | 构建能力与规则包直接匹配；跨类别请求返回 not_applicable，未注册 G 返回 unsupported |
| 已确认 | t、H 测量定义 | 本期为产品外部最小间隙及同处局部高度；本体 definition 的正式发布说明由本体团队同步 | 不新增规则表、不改变现有工程阈值，不扩大到整段最大 H/t |
| 已完成 | 规则消费接通 | 计划声明 Check 所需 G，与普通指标同批提交；Worker 扫描一次，`results` 进入既有测量绑定和 EvaluationCase，`automatic_results` 单独校验、保存 | 一个物理实例只生成一条判定；无额外薄钢 RPC，不为未计划事实编造 Check 或片段 |
| 已完成 | 自动结果校验 | 三类各自配对，核对实时能力声明、模型、快照、mm、有限值及 t<10；拒绝旧通用 G、未知类别及跨类别拼接 | 六个 G 可接收，跨 GAP 不错配，普通请求覆盖校验保持严格 |
| 已保留 | 10 mm 筛选与当前状态 | Worker 严格保留 t<10；已有 deferred/partial/failed 状态继续返回，过滤数据不伪造为 10 或 0 | 本轮不扩展空结果场景；空数组不能直接当作规则通过 |
| 后续 | 空普通批次及空候选消费 | 当前 Worker 只有 model_scan=true 才允许 items=[]；空批次完成和空候选的业务消费另行完善 | 记录当前边界，本轮不修改此流程 |
| 后续 | 普通柱、凸台、卡扣、其他增材 | 待相应识别版本开发完善后，再补分类、侧面角色和对应薄钢 G；不把 solid_boss、isolated 直接改名 | 有独立分类及面部位证据后，再发布对应八个 G |
| P1 | 明确业务选择因素 | Hermes 在存在需判定候选时按需取得 F_TOOL_STEEL_TYPE；钢材缺失时保留待输入，几何阶段独立运行 | 同一组 t、H 可因钢材不同选择不同规则；缺少钢材不伪造通过或阻塞独立几何扫描 |
| 已接通 | 圆孔/槽自身单列 | 六个 G 独立发布；解析孔、矩形与通用多边形/平面拔模槽，复杂几何保留局部值及覆盖缺口 | 四条自身规则不消费外部间距 G，通孔底厚零值有开口验证，自动事实不重复计问题 |

规则包侧以补充定义和分类说明为主，更新时仍按已有不可变发布机制发新版本。七类相邻规则的现有 OR-of-AND 表达式、钢材条件、单位和工程阈值没有发现需要因本次算法而直接改写的问题。

## 7. 验证与后续顺序

2026-12-07 物理区域归组验证：Agent 报告、编辑上下文、证据和 Viewer 共 52 项 Python 回归通过，安装版 Worker 相关端到端文件 12 项通过；Desktop 相关测试 35 项通过，包含服务端代表项变化、初始及点击定位来源面并集。Worker 薄钢原生回归 30 个用例、380 条断言，v2 契约 21 项及 Schema 一致性通过。真实 `gap.stp` 复算保留 51 条失败判定，展示为 47 个问题，其中薄钢 6 条归为 2 处，各关联 2 项 Check。

Desktop 完整 `npm run build --workspace apps/desktop` 通过，包含 TypeScript、Vite、Electron 打包与产物检查。真实 HTML 浏览器验收通过：47 个问题页中只有 2 个薄钢页，摘要计数与结论一致；Boss 区域定位包含面 13、18、19、20，证据图正常加载，Preview 编辑包装保留全部 50 页且无脚本错误。测试没有启用人工 Electron 聊天全流程验收，3 项该类条件用例按配置跳过。

此前同日高度与截图修复为 64 项 Python、32 项 Desktop、29 个原生用例和 21 项契约回归；属于 `/5` 构建记录，不与本轮测试计数相加。

历史记录：2026-12-03 为 67 项 Python、25 项 Desktop 回归及安装版相关端到端 12 项；当时 Worker 重构合并验证为 114 个原生用例、12174 条断言及 21 个 v2 契约用例。此前 52 项 Hermes 测试为改名前记录，不混入本轮计数。

1. 当前配置路径保持不变；重启 Hermes 后台，使新 Python 代码与 Worker 运行包同时生效。
2. 旧构建的已审核快照和计划不能静默跨指纹恢复；旧项目应重新识别、确认并生成计划，不改写原证据或旧结果。
3. 普通柱、凸台、卡扣等随识别能力完善后扩展；复杂孔/槽测量及其他结果场景后续完善。

| 验收场景 | 预期 |
| --- | --- |
| 三类当前结构 | Worker 六个 G 与目录身份一致，Hermes 依规则声明依赖并消费 |
| t=1.2、H=2 | 淬火硬钢按第一分支通过；预硬钢因 t<1.5 不满足合格分支；不改变几何值 |
| 同一 Feature 两个 GAP、一个 GAP 两个 Feature | 以物理实例配对分别运算，不能混合取宽、高；计算和几何证据可复用 |
| t=9.999 / 10.000 / 10.001 | 只保留第一项；其他项只有范围/完成摘要，不伪造 G 数值 |
| 缺方向、缺共同底部 | H 缺失并保留原因；需要 H/t 的分支不可按 H=0 判断 |
| 高低开口但有效区间重合 | 共同底部至较短侧有效开口计算 H，不使用较长侧总高度 |
| 一处缝隙关联多项 Check、柱面拆分 | 原始测量及判定保留，物理区域只展示一次；相同来源判定折叠，定位合并全部支撑面 |
| 同一面对存在两个不连通通道 | 两个区域分别展示，不因侧面和底面相同或最小值相同而误合并 |
| 缺钢材 | 几何仍完成；规则选择等待必要输入 |
| 识别覆盖不足、取消、预算耗尽 | 阶段状态可追溯，不把空结果当无风险 |
| 一条通道其他位置的高度不同 | 本期只取最小间隙位置的高度，不扩大测量范围 |
| 空普通批次或其他空结果场景 | 后续任务，不计为本轮已实现 |

## 8. 孔/槽自身接入验收（2026-12-07）

下表为首版孔芯接入记录；其中 L 形拒绝的限制已由第 8.1 节的通用截面求解替换。

本轮使用 Worker 3.4.2 / bundle 2.13.0，指纹及 EXE 哈希见第 1 节。完整 59 文件已安装、同步并逐一核对哈希，实时 Capability 与随包快照一致。原始 V1.0.15 包在独立审查库中核对，六个 G 和 `hole/slot → round_hole/irregular_hole` 直接匹配，没有修改用户本体库。

| 验证 | 结果 |
| --- | --- |
| Worker 孔芯及既有孔识别 | 12 个原生用例、292 条断言通过，含开放槽、旋转方向、锥孔裁剪边界、12 mm 不过滤、L 形槽拒绝及人工移除孔底不伪造通孔 |
| 既有外部缝隙原生回归 | 30 个用例、383 条断言通过；阶段顺序为普通指标、外部缝隙、孔芯收尾 |
| v2 公共契约与 Schema 一致性 | 21 项会话契约及跨 Schema 检查通过 |
| Agent 报告、Viewer、编辑、证据和自动结果 | 77 项基础 Python 回归通过；另补 5 项孔芯/缝隙身份隔离及 23 项既有标量场证据回归；目录契约 109 项通过 |
| 实际安装 EXE 和同包 Schema | 16 项端到端通过，含四个新增孔/槽样件，未设置测试专用 Schema 路径 |
| Desktop | 35 项分组及定位相关测试、完整 TypeScript/Vite/Electron 构建通过 |

| 固定样件 | 尺寸，mm | 规则结果 |
| --- | --- | --- |
| 圆盲孔 | d=0.6、H=6、底厚=2 | 最小孔径和深径比两条失败，归为一个区域 |
| 圆通孔 | d=1.2、H=4、底厚=0 | 两条通过，零底厚有通孔验证 |
| 矩形盲槽 | W=1.2、H=8、底厚=2 | 宽度通过，深宽比失败，显示一个区域 |
| 矩形通槽 | W=1.2、H=4、底厚=0 | 两条通过 |

新增消费端用例为 `tests/tools/dfm/test_hole_core_e2e.py`，真实 STEP 夹具位于 `tests/fixtures/dfm/step/hole_core_*.step`；有 PythonOCC 的环境可运行 `tests/fixtures/dfm/generate_hole_core_fixtures.py` 重新生成。端到端同时核对一次模型导入、显式/自动事实配对、重复计算缓存、失败截图、Desktop 区域计数和 HTML 单区域页面及孔/槽文案。

证据制品新增可选 `witness_kind`：`gap_width` 表示外部净距，`core_width` 表示孔径/槽宽。孔芯截图使用 `HOLE/SLOT CORE`、`CORE WIDTH` 标签；仍保留黄色支撑面与真实红色测量线，不把整张面宣称为违规数值场。孔芯 G 必须使用对应孔类别的 core_region，不能与外部 gap_region 混用；缺少身份或非法方向不会退回重合点归组。

复验命令（Hermes 仓库根目录）：

```powershell
$env:DFM_GEOMETRY_E2E_EXECUTABLE = (Resolve-Path dfm-geometry-exe/windows-x64/dfm-geometry.exe).Path
& 'C:\Program Files\Git\bin\bash.exe' scripts/run_tests.sh tests/tools/dfm/test_hole_core_e2e.py tests/tools/dfm/test_thin_steel_e2e.py tests/tools/dfm/test_occt_e2e.py -q -j2
```

重启 Hermes 后台与 Desktop 后使用当前运行包。旧构建快照和计划须重新识别、确认并编制；不自动修改旧报告或旧规则证据。该验证不等于任意复杂孔槽的完整覆盖，也未执行人工 Electron 聊天全流程验收。

### 8.1 异形槽截面扩展

规则包及六个孔槽 G 不变。六边形、五角星和 L 形无需新增本体类别，正常放宽时优先底部有效截面，反拔模补充上端站位。侧壁拆面和变角接缝不当作开口；台阶底使用对应位置的深度，底部圆角避让不缩短真实槽深。

同一 Feature/G 可返回多个具名实例，每个实例的宽、深、底厚分别求规则。Hermes 校验测量线、物理身份和实例配对后按物理孔芯归组；同一孔芯多个局部失败不会在报告和 Desktop 重复计区域。公开质量字段仍使用 core_region/core_section，算法版本 hole-core/2 与物理身份格式 hole-core/1 分开管理。

曲面局部见证、斜底或搜索预算不足伴随 `_coverage` 三元组 unsupported，不能据局部通过宣称整个特征合格。自动事实与显式请求保存相同实例；自动结果不会再触发一次规则。反拔模样件的端到端按用户选择主方向、撤销自动局部机构建议后分析，未放宽生产流程的成型确认门禁。

新增 STEP 夹具为 `hole_core_hexagon/star/l_shape/draft/reverse_draft/ellipse.step`。原生回归另验证台阶底与解析底圆角；曲面用例验证真实数值与未覆盖状态并存，不将其当作已证明全局最小值。

最终构建验证：孔芯及会话 13 个原生用例、308 条断言；外部缝隙及孔识别 36 个用例、518 条断言，全部通过。Hermes 67 项通过，包含 22 项真实 EXE 端到端及 45 项自动配对/区域证据校验；新增异形槽的 Viewer 与 HTML 均只显示一个物理孔芯区域。实际运行包通过 21 项 v2 契约检查，59 个文件逐一核对哈希，Capability 与同包快照一致。

交付后再次使用 Hermes 实际 EXE 和同包 Schema 跑孔槽 10 项端到端，全部通过；未设置测试专用 Schema 路径。

正拔模样件底宽约 1 mm、深 8 mm；反拔模样件在中部测到约 0.6 mm，配对深度仍为 8 mm。反拔模其他位置若退出受阻、向下射线仅碰到侧壁，则深度/底厚明确保留 unsupported，不将侧壁冒充孔底。台阶底的 5 mm 与 8 mm 深度分别配对；解析底圆角将有效截面提高到相切处，但不缩短 8 mm 真实深度。

## 9. 已核对的实现入口

- Hermes [目录能力解析](../../tools/dfm/ontology/store.py)：外部缝隙六个和孔/槽自身六个 G 直接匹配；其余八个增材间距 G 尚未发布。
- Hermes [特征类型读取](../../tools/dfm/ontology/catalog_contract.py)：规范 wall→main_wall、hole→round_hole、slot→irregular_hole；未将 pillar/pad/extra_add 强行映射。
- Hermes [自动结果校验](../../tools/dfm/geometry/automatic_results.py)：外部二元组与孔芯三元组、通孔零底厚证据、类别及实时能力核对。
- Hermes [OCCT 分析器](../../tools/dfm/analyzers/occt.py)：计划结果绑定真实片段；自动事实另存，不重复生成业务问题。
- Hermes [EvaluationCase](../../tools/dfm/evaluation/cases.py)：现有 identity 操作数按 measurement_instance_id 分组，本轮沿用该链路完成宽高配对与规则判定。
- Worker：`src/modules/injection/thin_steel/thin_steel.cpp` 的外部缝隙扫描；`src/modules/recognition/hole/hole_core.cpp` 的孔芯测量；`src/application/session/session_compute.cpp` 的两条独立自动收尾分支。

规则包审查基线包含远程/本地身份及哈希、发布 Schema、七组规则表达式归一化比较；孔芯本轮另在独立库验证 V1.0.15 的六个自身 G。未修改阈值、活动规则包或数据库记录。Worker 算法和具体构建验证以其仓库的 `docs/gap-width-analysis-design.md` 为准。
