---
title: "DFM 本体、规则库与 Agent 运行快照设计"
status: implementation-reference
updated: 2026-11-13
type: architecture-database-design
---

# DFM 本体、规则库与 Agent 运行快照设计

[开发导航](README.md)

本文是本体、规则字段、发布物与 Hermes 本地消费的维护位置，并按当前 Mold 管理端、Excel 导入器、
版本化发布契约和 Hermes 运行代码描述已经落地的应用。生产数据库中的实际数据和部署开关仍须在目标环境验收。

当前实现包含中心本体与规则管理、Excel 导入、两层 OR-of-AND 判定、独立的几何检查门槛、四个只读运行接口、
Hermes Schema 2/3/4/5 安装与求值，以及 Worker 直接使用 G ID 的常驻会话。Schema 5 新增可空门槛和风险类别投影；
历史 Schema 4 发布物和规则绑定继续按原字段及哈希读取，不原地补字段或改写。
规则包 Schema 版本与几何会话协议版本是两个独立版本体系。完整流程只在[主流程](dfm-main-workflow-explained.md)维护，
几何接入只在[会话设计](dfm-geometric-session-contract.md)维护。

## 1. 设计目标

本设计只解决三类需要跨代码仓库、跨端共享并独立发布的问题：

1. 用稳定 ID 描述 DFM 的 Process、Feature Type、Geometric、Check 和 Factor；
2. 生成、审核、发布系统默认规则和企业规则；
3. 将当前企业可执行的本体与规则编译成 Agent 可离线使用的只读快照。

本体库不是几何算法数据库。OCCT 如何识别带孔 Boss 柱、如何计算壁厚、拔模角和圆角，仍由
`dfm-occt-worker` 的 C++ 实现和 Capability Manifest 负责。数据库只描述这些能力的业务语义、
组合关系和规则。

当前导入器的人工业务权威来源是 `D:\item\模具项目\Rule_base\V2.2.3.xlsx`。导入器只读取其中明确存在的
ID、名称、关系、影响范围和规则，数据库模型与运行快照不反向修改该工作簿。工作簿文件版本与导入命令的
`--rule-version` 是两个字段：当前代码默认工作簿为 `V2.2.3.xlsx`，默认规则版本参数仍为 `V2.2.2`。

## 2. 为什么这些数据需要落库

一个概念只有在至少满足下列一项时才进入本体/规则库：

- 需要由管理后台新增、修改、审核或停用；
- 需要系统默认、企业或客户不同版本；
- 需要 Web、Desktop、Agent 和 OCCT 使用统一稳定 ID；
- 需要在生成规则时明确提供给 AI；
- 需要版本追溯、引用来源或重放历史分析。

否则应留在代码中。例如壁厚射线算法、Shape Healing 策略和孔深计算实现不进入数据库。

仅把表建出来不会让 AI 自动理解本体。管理服务和 Agent 必须按 Check 组装有限上下文，明确提供
概念、关系、可用 Operand、Factor、规则和知识引用。

## 3. 三层数据架构

```mermaid
flowchart LR
    M["Mold 管理库：概念、关系、规则与引用"] --> P["审核后的不可变发布物"]
    P --> L["Hermes 本地只读 SQLite"]
    L --> C["Check 上下文、Operand 与规则求值"]
```

| 层级 | 数据源 | 职责 |
| --- | --- | --- |
| 算法能力层 | OCCT C++ 代码和 Capability Manifest | 对外声明 Feature 与 Geometric 能力、参数和认证状态；Recognizer/Calculator/计算组留在 Worker 内部 |
| 管理控制层 | Django/MySQL 8.0+ | 本体维护、规则生成、审核、默认/企业覆盖、知识引用和发布 |
| Agent 运行层 | 本地 SQLite 快照 | 只读查询、Check 上下文、计划编译、规则选择和离线复现 |

管理库和 Agent 本地库不是同一个数据库。管理库支持编辑和继承；本地库是一次发布后展开、校验、
不可变的运行投影。

管理控制层现已在独立的 Mold 仓库实现；Agent 可将 Snapshot Schema 2/3/4/5 发布包安装为本地 SQLite，
随仓库示例发布包仍为 Schema 2；实际安装身份以本地元数据为准，不用示例版本推断远程最新版本。
两端按本文的 Geometric/Operand 契约对接；数据库迁移、工作簿导入、认证 Capability 和签名校验
是否已启用，仍须按实际部署环境逐项验证，不能由本地测试代替上线验收。

多端不直接连接 MySQL，通过管理服务共享字典：

```text
GET /v1/dfm/dictionary?ontology_version=...
GET /v1/dfm/checks/{check_id}/context
GET /v1/dfm/publications/latest?process=...&organization_id=...
GET /v1/dfm/publications/{snapshot_id}/artifact
```

Web 使用字典/Context API，Agent 下载带 SHA-256 内容身份的发布物，OCCT 只交换 Capability 和几何任务契约。
当前实现校验内容哈希，但没有实现发布物数字签名，不能把 SHA-256 描述成签名认证。

中心管理库固定采用 MySQL 8.0+、InnoDB 和 `utf8mb4`。Django `UUIDField` 在 MySQL 中按
`char(32)` 落库，所有时间使用 UTC `datetime(6)`；`JSONField` 映射为 MySQL `json`。高频过滤条件
必须使用普通关系字段或生成列索引，不依赖对任意 JSON 路径做全表扫描。知识向量检索不与本体/规则
关系表耦合，需要时使用独立检索服务。

## 4. 中心管理库表

使用 9 张核心表。严重度属于 Rule Version 的语义内容，不为分级口径增设管理表；
企业或客户的差异由其规则版本和 Rule Set 作用域表达。不建立完整 RDF/OWL 系统，
也不为 Excel 的一级、二级、三级标题建表。

### 4.1 `dfm_concept`

所有跨端共享的稳定业务概念。

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | char(32) PK | UUID 数据库主键，由 Django `UUIDField` 映射 |
| `concept_id` | varchar(180) UNIQUE | 稳定 ID，如 `check.main_wall_minimum_thickness` |
| `concept_type` | varchar(30) | `process/feature_type/geometric/check/factor` |
| `name_zh` | varchar(180) | 中文显示名 |
| `name_en` | varchar(180) nullable | 英文显示名 |
| `definition` | text | 无阈值的准确工程定义 |
| `aliases_json` | json | 同义词和旧名称 |
| `data_schema_json` | json nullable | Factor 值或 Geometric 值的 JSON Schema |
| `properties_json` | json | 不同 Concept Type 的受控扩展属性 |
| `owner_organization_id` | char(32) nullable | 空为系统概念，非空为企业扩展 |
| `status` | varchar(20) | `draft/active/retired` |
| `created_by_id` | char(32) | 创建人 |
| `updated_at` | datetime(6) | UTC 更新时间 |

`properties_json` 的常用字段：

| Concept Type | 字段 |
| --- | --- |
| Process | 无，保存为空对象 `{}` |
| Feature Type | `feature_kind` |
| Geometric | `dimension/canonical_unit`；通用 `concept_id` 即权威 G ID，不另存 Worker ID 或 Quantity ID |
| Factor | `runtime_key/default_value/question/impact_scope/source_policy` |
| Check | `report_group`；历史 `default_severity` 仅作 Draft 起草提示，不作为运行时定级来源 |

以上是新发布契约的 `properties_json` 字段白名单。Feature Type 的 `feature_kind` 以及 Geometric 的
`dimension/canonical_unit` 必须有非空值；除此之外的来源追踪、显示分组、导入版本和关系缓存等字段不写入
`properties_json`。Excel 来源追踪由 Rule Citation、导入日志和发布物哈希承担。
白名单内字段均在规则库管理界面完整展示。Feature Type 的 `feature_kind`、Geometric 的
`dimension/canonical_unit`，以及 Factor 的 `runtime_key/default_value/question/source_policy` 只读，
由工作簿导入维护。`impact_scope` 是唯一允许普通管理 API 和界面人工修正的 Factor
运行属性；再次导入工作簿时，以 Excel 的“影响范围”列覆盖该修正。发布时按公共属性白名单和规则完整性要求校验这些值。

新契约中，Geometric 值的类型继续由 `data_schema_json` 描述；部位、参考对象及聚合口径
由该 G 的定义与对应 Worker Capability 明确声明。Worker 仅在私有执行描述中选择
计算器和内部结果字段。不得要求 Agent 再维护 G → Operation/Metric/Quantity 映射，
也不得把 C++ 函数名写入本体的公开属性。发布团队需同步属性白名单，不能仅删除文档字段。

`concept_id` 发布后不得改名；改显示名称或定义不改变稳定 ID。确实发生语义不兼容时创建新 ID，旧 ID
进入 `retired`。

Check 的 `default_severity` 不得自动填入 Rule Version，也不得在规则未定级时充当发布或评估回退值；
新规则的权威严重度由工程师在具体 Rule Version 上审核确定。历史快照保留该属性供兼容读取，
新建 Check 不要求填写，待历史数据完成迁移后废弃。

单轮识别、分组确认中的`forming_scope_id`、机构／退出方向候选、确认组、方向绑定、coverage、`face_membership_index`、计划片段和结果来源属于项目/Worker运行数据，不新增本体Region、CheckOperand或会话管理表。面索引是快照记录的派生缓存，不是本体关系表。规则发布的`scope_id/scope_version`与运行时成型范围分开。

同一G的工程定义须明确是否允许主/局部方向及分域求值，实际输入Schema与能力由Worker声明。限定主方向的G不得仅改变context就变成局部指标；语义不兼容时按现有规则创建新G。产品外观和成型侧的实例范围由用户确认，不能从可见性候选直接固化为本体事实。

#### Factor 的 `impact_scope`

`impact_scope` 对应 `V2.2.3.xlsx` 的 `02_前置影响因子` 工作表“影响范围”列。导入器按表头定位该列，
去除换行和空白后写入 `dfm_concept.properties_json.impact_scope`。旧工作簿没有该列时允许为空。
它定义影响因子在分析与追问中的作用范围，当前使用四个受控中文值：

- `整件级`：同一项目整件共用，追问时不按 Check 或特征重复询问；
- `特征实例级`：结合当前 Check 和已识别特征展示追问范围；
- `非前置（特征识别）`：优先由特征识别产生 Observation，不作为几何识别前的必填项；
- `非前置（系统推导）+用户确认`：先由系统推导候选值，再按 `source_policy` 请用户确认。

当前工作簿、Django Serializer、规则库管理界面、Schema 4 发布物和 Hermes 均已落地该字段。
历史快照可以不包含该字段；新发布包携带时，Hermes 必须保留并将其传入
`FactRequirement`。它只控制事实的作用范围和追问语义，不参与 Rule Version 唯一选择，
也不改变 `conditions_json` 的判定含义。

#### Factor 的 `source_policy`

`source_policy` 保存于 `concept_type=factor` 的 `dfm_concept.properties_json`，用于声明影响因子的允许
来源和采信策略。它不是 Excel 中的独立 JSON 字段，而是导入器根据每个 Factor 的“取值来源”代码生成。
“影响范围”单独写入同级 `impact_scope`；“来源优先级”目前会被解析并记录源单元格，但尚未写入
`properties_json`，也没有参与 Hermes 的来源选择。`source_policy` 不保存项目中的实际值；实际值仍保存为
Agent 项目 Manifest 中的 `FactRecord`，候选识别结果保存为 `ObservationRecord`。

以下是 `V2.2.3.xlsx` 中 `F_SURF_FINISH_REQ`（表面状态要求）的当前实际导入结果，不是通用于所有 Factor 的模板：

```json
{
  "runtime_key": "surf_finish_req",
  "question": "请确认表面状态要求。",
  "impact_scope": "特征实例级",
  "source_policy": {
    "allowed_sources": ["USR", "DWG", "CAD", "DOC"],
    "auto_accept_sources": ["CAD", "DOC"],
    "confirmation_required_sources": ["DWG"],
    "min_confidence": 0.9,
    "evidence_required": true,
    "conflict_policy": "ask_user",
    "missing_policy": "ask_user"
  }
}
```

字段约束：

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `allowed_sources` | string[] | 该 Factor 允许使用的来源白名单 |
| `auto_accept_sources` | string[] | 满足数据 Schema、置信度和证据要求后可自动转为 confirmed Fact 的来源 |
| `confirmation_required_sources` | string[] | 只能先形成 Observation，必须经用户或工程师确认的来源 |
| `min_confidence` | number nullable | 识别类来源进入确认流程的最低置信度，范围 `0..1` |
| `evidence_required` | boolean | 非用户来源是否必须保存 `evidence_refs` |
| `conflict_policy` | string | 多来源值冲突时的策略；第一期固定支持 `ask_user` |
| `missing_policy` | string | 所有允许来源均无有效值时的策略；第一期固定支持 `ask_user` |

来源码直接沿用 `V2.2.3.xlsx` 的“取值来源”代码。下表是导入器允许的全集；每个 Factor 只保存自己在
工作簿中声明的子集，不能把全集作为该 Factor 的实际来源。导入和发布过程中不得改名、合并或派生为其他来源码：

| 来源码 | 含义 |
| --- | --- |
| `USR` | User Input，用户明确输入或确认 |
| `DWG` | Drawing，二维图纸及其识别结果 |
| `CAD` | CAD Model / PMI，CAD 模型或 PMI 数据 |
| `GEO` | Geometry，STEP/OCCT 几何识别或计算结果 |
| `DOC` | Document，规范、说明书等文档内容 |
| `DB` | Database，材料库等结构化数据库数据 |
| `DER` | Derived / Derivation，程序基于已确认事实进行的确定性推导 |
| `DEF` | Default，规则库明确给出的默认值 |

`auto_accept_sources` 和 `confirmation_required_sources` 必须都是 `allowed_sources` 的子集，且不能重叠。
识别结果先保存为带来源、置信度和证据的 Observation；只有通过 `source_policy` 后才能成为参与规则匹配
的 confirmed Fact。规则条件默认只使用规范化后的 Factor 值，不因来源不同而改变工程阈值。

几何连续量不应为了复用该机制而转成 Factor。例如带孔 Boss 柱壁厚、高度和直径属于
`Measurement/Operand`；“识别出带孔 Boss 柱”属于 `Feature`；材料、皮纹和外观等级等用于选择工程规则的
上下文才属于 `Factor/Fact`。

### 4.2 `dfm_relation`

保存本体关系，也是 Agent 通用编译和 AI 上下文的核心。

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | char(32) PK | UUID 主键 |
| `relation_id` | varchar(220) UNIQUE | 稳定关系 ID |
| `subject_concept_id` | char(32) FK | 主语 Concept |
| `predicate` | varchar(40) | 受控谓词 |
| `object_concept_id` | char(32) FK | 宾语 Concept |
| `qualifiers_json` | json | 关系的可执行限定信息 |
| `sort_order` | integer | Operand、询问和显示顺序 |
| `status` | varchar(20) | `draft/active/retired` |

第一期谓词：

| Predicate | 示例 | 是否参与执行 |
| --- | --- | --- |
| `HAS_CHECK` | Process → Check | 是 |
| `APPLIES_TO_FEATURE` | Check → Feature Type | 是 |
| `USES_OPERAND` | Check → Geometric | 是 |
| `REQUIRES_FACTOR` | Process/Check → Factor | 是 |
| `AFFECTS` | Factor/Feature → Check | AI解释和检索 |
| `RELATED_TO` | 任意 Concept → Concept | AI解释和检索 |

`USES_OPERAND.qualifiers_json`：

```json
{
  "alias": "boss_wall_thickness",
  "aggregation": "minimum",
  "required": true,
  "operand_text": "带孔 Boss 柱柱壁实际壁厚 t"
}
```

Geometric 的技术指标 ID 直接使用该 Concept 的 `concept_id`（G ID），Feature 的 `feature_kind` 来自
`APPLIES_TO_FEATURE` 指向的 Feature Concept。`operand_text` 直接保存规则来源中的“比较对象”字符串，
不再为字符串中出现的区域另建 Region Type Concept。

Hermes 按 G ID 校验 Worker 能力和取值口径；`operand_text` 用于工程追溯、解释和歧义诊断，
不是让 Hermes 临时解析自然语言并拼接面号的执行脚本。正常测量通过 snapshot_id/feature_id
定位已审核特征，再由 Worker 的 G 执行描述选择内部部位和参考对象。
`aggregation` 不得改变已发布 G 的聚合语义；若填写，只能与该技术指标口径一致。

```text
Check ──APPLIES_TO_FEATURE──> Feature
  └─────USES_OPERAND────────> Geometric
               └────────────> qualifiers_json.operand_text
```

发布器保证每个 Operand alias 唯一、`operand_text` 非空且关联 Geometric/Feature 有效。Hermes 在编译
AnalysisPlan 时结合 G 的明确语义、已确认 Discovery 特征和经过认证的 Capability 校验目标适用性；Django
不生成 `REGION_SRC_*`、`worker_role` 或其他无法回溯到规则来源的区域标识。

`REQUIRES_FACTOR.qualifiers_json`：

```json
{
  "usage_role": "rule_selector",
  "required": true,
  "missing_policy": "ask_user",
  "phase": "analysis",
  "question": "使用什么材料牌号？",
  "required_by": ["C_HOLLOW_BOSS_DRAFT"]
}
```

### 4.3 `dfm_factor_option`

只保存枚举型 Factor 的系统或企业选项。

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | char(32) PK | UUID 主键 |
| `factor_concept_id` | char(32) FK | 必须指向 `concept_type=factor` |
| `organization_id` | char(32) nullable | 空为系统选项 |
| `option_code` | varchar(100) | 稳定选项码，如 `ABS` |
| `name_zh` | varchar(160) | 显示名称 |
| `value_json` | json | 实际规范值 |
| `sort_order` | integer | 排序 |
| `status` | varchar(20) | `active/retired` |

唯一约束按系统/企业作用域实现。Excel 的三级分类只用于导入解析，不写入 Concept 的
`properties_json`，也不参与规则匹配。

### 4.4 `dfm_rule_version`

一行保存一条完整、不可变的规则版本。一条 Rule Version 对一个 Check 的受检对象定义一个或多个可替代的合格判定组：
组内判定项全部 AND，组间 OR。不同受检对象可由明确的 `comparison_operand_alias` 分组选规，各自保留规则与结果；
不将同一对象的公式操作数拆成多条规则，也不新增 `rule_condition` 表。管理后台以完整决策行编辑和审核。

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | char(32) PK | UUID `rule_version_id` |
| `rule_id` | varchar(180) | 稳定规则身份 |
| `version` | varchar(32) | 规则版本 |
| `check_concept_id` | char(32) FK | 对应 Check |
| `owner_organization_id` | char(32) nullable | 空为系统规则，非空为企业创建规则；实际生效范围仍由 Rule Set 决定 |
| `name` | varchar(180) | 规则名称 |
| `conditions_json` | json | 规则适用条件数组，仅使用已确认的 Factor/Fact，全部 AND；不表示 Check 的合格判定 |
| `acceptance_criteria_json` | json | 非空两层数组；外层为 OR 分组，内层为 AND 判定项；每项包含 `criterion_id/expression/comparator/threshold/result_unit` |
| `evaluation_gate_json` | json nullable | Schema 5 独立检查门槛；`null` 表示无门槛，否则严格包含 `expression/comparator/threshold/result_unit` 四键 |
| `comparison_operand_alias` | varchar nullable | Schema 5 可选的主受检量别名；按 `(Check, alias)` 独立选规，省略或 `null` 保留原 Check 级选规 |
| `severity` | varchar(20) nullable | 规则失效后果的严重度代码：`critical/high/medium/low`；Draft 可暂空，审核通过前必填；无 `warning` 默认值 |
| `severity_rationale` | text nullable | 针对本规则及适用条件的定级理由；Draft 可暂空，审核通过前必填 |
| `recommendation_template` | text nullable | 工程建议模板 |
| `explanation_text` | text nullable | 人可读说明 |
| `priority` | integer | 同作用域优先级 |
| `is_default` | boolean | 无专用变体时的默认规则 |
| `status` | varchar(20) | `draft/review/approved/released/retired` |
| `generated_by_ai` | boolean | 是否由 AI 起草 |
| `content_sha256` | char(64) | 不可变内容哈希 |
| `created_by_id` | char(32) | 创建人 |
| `reviewed_by_id` | char(32) nullable | 审核人 |
| `reviewed_at` | datetime(6) nullable | UTC 审核时间 |

`owner_organization_id` 表示规则归属，实际企业/客户生效范围仍由 Rule Set 决定；
`created_by_id` 和 `reviewed_by_id` 只记录人员审计身份，不代表“仅对该个人生效”的规则作用域。

`conditions_json` 仅用于判断规则是否适用，例如
`{ "factor_id": "F_PROC_BASE", "operator": "EQ", "value": "热塑性注塑" }`。它不能包含 Geometric
的合格阈值，也不能因为某项技术指标不合格而跳过该规则或回退到默认规则。本版新规则只用 Factor/Fact
筛选适用的 Rule Version；若今后确需按孔径等几何量选择不同规格，须单独定义明确的几何适用条件契约，
与合格判定项严格区分，不把它伪装成 Factor。

`evaluation_gate_json` 使用同一受控表达式、比较符和单位契约，但没有 `criterion_id`，也不是 OR 分组内的判定项。
每个物理测量实例先求门槛：false 返回 `not_applicable`，缺失、无效或无法计算返回 `indeterminate`，两者均不判定后续合格项；
仅 true 执行完整 OR-of-AND。门槛可以引用只用于触发的 Operand。当前几何需求仍可单批计算，门槛控制业务求值，
不承诺跳过 Worker 的几何计算。Schema 5 的所有规则必须带该字段（无门槛写 `null`）；Schema 2/3/4 不接受该字段。

`comparison_operand_alias` 必须是本 Check 的 `USES_OPERAND` 别名，并在合格判定表达式中实际引用；仅在门槛中引用不够。
同一发布 Check 的有效规则只要有一条配置，全部都必须配置。该字段由工程审核明确指定，不按表达式顺序、全部操作数或
`operand_text` 自动推断；共享参考壁厚也不代表同一受检对象。Schema 5 允许省略或 `null`，Schema 4 不接受非空值。

`acceptance_criteria_json` 中每个 `criterion_id` 在整条 Rule Version（跨所有分组）内唯一，用于结果和证据追踪；
`expression` 可引用同一 Check 的多个 `USES_OPERAND.qualifiers_json.alias` 并使用受控算术运算；
`comparator` 为 `GT/GTE/LT/LTE/EQ/NE/BETWEEN`；`threshold` 为常量、上下限或发布前已编译的
查表结果；`result_unit` 是表达式结果和阈值的共同单位。一个 Operand 可以在多个判定项中复用，
测量只做一次。契约只允许固定的两层 OR-of-AND，不允许任意嵌套布尔脚本。内层组的所有判定项通过，
该组才通过；任一项失败则该组失败；无失败但存在缺失或无效 Measurement 时该组无法判定。
任一组通过则 Check 通过；所有组都失败才算 Check 失败；没有组通过且至少一组无法判定时，Check
为无法判定。不得因某一组失败或无法判定而换选另一条 Rule Version；所有已取得的测量与判定结果均须保留。
`conditions_json`、`acceptance_criteria_json`、Schema 5 的 `evaluation_gate_json` 及非空 `comparison_operand_alias` 均属于规则语义内容，纳入 `content_sha256`；
改变适用条件、受检对象、门槛、任一判定表达式或阈值时，必须创建新的 Rule Version。空的受检对象字段从旧规则内容与绑定哈希投影中省略，历史 Schema 4 内容哈希保持原投影。

唯一约束：`UNIQUE(rule_id, version)`。

管理端新建 Rule Version 时，版本号由系统生成且不可手工修改。新的 `rule_id` 从 `V1.0.0`
开始；输入已有 `rule_id` 时，以该规则族最高版本的内容作为新版本初始值，并将补丁位递增一位。
所有新建版本统一使用 `Vx.x.x` 三段格式，且必须严格高于该 `rule_id` 的现有最高版本。
`name` 由 Check 中文名与 Rule ID 组合生成（`{check.name_zh}－{rule_id}`），不作为独立人工输入。
从已有 Rule ID 复制后，若规则内容与最高版本完全相同，则不得保存仅版本号不同的空版本。

`severity` 描述该规则未满足时的**后果严重度**，不是对本次测量超限幅度的自动评分，
也不是 FMEA 意义上的风险/行动优先级。`priority` 只用于规则选择，不用于风险排序。
同一 Check 在不同材料或功能适用条件下若后果不同，应通过不同 Rule Version 和
`conditions_json` 表达；不得由 HTML 报告临时推断或升级严重度。
`severity_rationale` 应说明失效模式、受影响功能/制造过程、适用前提和定级依据；
若依据来自标准、客户要求或知识文档，同时关联 `dfm_rule_citation`，不以一句通用描述代替工程评审。
`severity` 和 `severity_rationale` 均属于规则语义内容，纳入 `content_sha256`，
随 Rule Version 冻结。定级口径调整后，需要重新评审的规则创建新 Rule Version；
未重新评审的旧版本保留原等级和定级理由，不得直接改写，也不得在报告中按新口径重新解释。
从旧版本复制或工作簿批量导入的等级只能作为 Draft 待确认值；审批人必须逐条确认等级与理由，
不得因 Check 默认值、导入器默认值或上一版本已有等级而跳过工程评审。

生命周期允许 `draft → review → approved/released → retired`，审核退回使用 `review → draft`。
为撤销误操作，`retired` 可恢复为 `approved`；恢复操作不得修改规则内容、审核人、审核时间或
`content_sha256`，也不得直接恢复为可编辑的 `draft`。

#### 严重度分级口径（草案，待工程审核）

| 代码 | 后果判定边界 | 定义摘要，不用于当前报告分类 |
| --- | --- | --- |
| `critical` | 有明确依据表明涉及安全、法规、核心功能失效或不可制造，必须升级工程决策 | 高 |
| `high` | 重大功能、质量或制造后果，通常需显著设计/模具修改 | 高 |
| `medium` | 明确不满足要求，需工程整改或书面评审，但尚无重大后果证据 | 中 |
| `low` | 局部非关键质量或工艺优化，预期后果较轻 | 低 |

这是项目内的后果严重度口径草案，不代表现有规则已经完成定级。`critical` 不因超限比例大而自动成立；
同理，轻微超限也不能自动降为 `low`。是否阻断放行属于独立处置策略，不从 `severity` 暗推。
若今后需要结合发生可能性、探测能力或项目证据计算动态风险，应另建受控的风险评估契约，
不能复用本字段冒充完整风险评分。

口径定义保留在本设计文档中，不复制到每条规则，也不在数据库中另建表；
定级理由必须针对具体规则及适用条件填写。口径变动应先经过工程审核，再逐条评审受影响规则，
需要调整等级或理由的创建新 Rule Version，不单独维护口径版本字段。
系统、企业和客户共用相同的等级定义，但各作用域可通过自己的 Rule Version 评定不同等级。

Rule Version 适用条件与合格判定示例（省略了需单独审核的分级字段）：

```json
{
  "conditions_json": [
    {"factor_id": "factor.material", "operator": "EQ", "value": "ABS"},
    {"factor_id": "factor.surface_texture", "operator": "IN", "value": ["MT11010", "MT11020"]}
  ],
  "acceptance_criteria_json": [
    [
      {
        "criterion_id": "boss_wall_min",
        "expression": {"operand": "boss_wall_thickness"},
        "comparator": "GTE",
        "threshold": 2.0,
        "result_unit": "mm"
      },
      {
        "criterion_id": "boss_to_main_wall_ratio_min",
        "expression": {
          "op": "divide",
          "args": [
            {"operand": "boss_wall_thickness"},
            {"operand": "adjacent_main_wall_thickness"}
          ]
        },
        "comparator": "GT",
        "threshold": 0.4,
        "result_unit": "ratio"
      }
    ]
  ]
}
```

上例表示柱壁厚度须不小于 `2.0 mm`，且柱壁厚度与相邻主体壁厚度之比须大于 `0.4`；
任一项未满足，就对该带孔 Boss 柱的柱壁 Check 生成一次失败结果，逐项记录实测值、阈值和所用
Measurement/Feature/Region 证据。若工程要求“等于某标称值”，应先明确公差，通常用
`BETWEEN` 表达允许区间，不直接对浮点测量值做精确相等判定。

### 4.5 `dfm_rule_set`

保存系统、企业或客户的一次规则发布配置。

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | char(32) PK | UUID 主键 |
| `rule_set_code` | varchar(140) | 稳定规则集编号 |
| `version` | varchar(32) | 版本 |
| `process_concept_id` | char(32) FK | 制造工艺 |
| `scope_type` | varchar(20) | `system/organization/customer` |
| `organization_id` | char(32) nullable | 企业范围 |
| `customer_id` | char(32) nullable | 客户范围 |
| `base_rule_set_id` | char(32) nullable | 固定继承的基础规则集版本 |
| `status` | varchar(20) | `draft/review/released/retired` |
| `content_sha256` | char(64) | 内容哈希 |
| `released_by_id` | char(32) nullable | 发布人 |
| `released_at` | datetime(6) nullable | UTC 发布时间 |

### 4.6 `dfm_rule_set_item`

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | char(32) PK | UUID 主键 |
| `rule_set_id` | char(32) FK | 所属规则集 |
| `rule_version_id` | char(32) FK nullable | 包含或覆盖的版本 |
| `action` | varchar(20) | `include/override/disable` |
| `target_rule_id` | varchar(180) nullable | 被覆盖/停用的稳定 Rule ID |
| `precedence` | integer | 展开顺序 |

管理服务发布时先展开 `base_rule_set_id`，生成唯一有效规则候选集合；Agent 本地不再重复处理多层继承。

### 4.7 `dfm_rule_citation`

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | char(32) PK | UUID 主键 |
| `rule_version_id` | char(32) FK | 规则版本 |
| `knowledge_chunk_ref` | varchar(220) | 知识模块提供的稳定片段身份；跨服务时是逻辑引用，不建立数据库 FK |
| `knowledge_revision` | varchar(80) | 被引用片段的不可变修订版本 |
| `support_type` | varchar(30) | `condition/threshold/explanation/recommendation` |
| `criterion_id` | varchar(120) nullable | `support_type=threshold` 时必填，引用该 Rule Version 中的合格判定项 ID；其他类型可为空 |
| `note` | text nullable | 审核说明 |

`knowledge_document/knowledge_chunk` 属于独立知识模块，不复制进本体库；Citation 必须同时固定片段
身份和 Revision。`criterion_id` 是 JSON 判定项的逻辑引用，发布时校验其属于同一 Rule Version；
一个判定项可有多条 Citation，不能用只有 Rule Version 级别的 `threshold` 引用混淆多个阈值。
第一阶段知识模块可与 Django 管理服务同仓部署，但仍保持独立领域模型；在没有
实际检索、引用和审核消费者前，不单独拆一个微服务或代码仓库。

### 4.8 `dfm_rule_generation`

记录自然语言和知识库生成候选规则的全过程。AI输出仍必须落成 `dfm_rule_version(status=draft)`，
按 `acceptance_criteria_json` 输出各合格判定项，不能直接进入发布规则集。

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | char(32) PK | UUID 生成任务 ID |
| `check_concept_id` | char(32) FK | 目标 Check |
| `requested_by_id` | char(32) FK | 发起人 |
| `input_text` | text | 用户的规则生成要求 |
| `ontology_publication_id` | char(32) FK | AI看到的本体版本 |
| `knowledge_query_json` | json | 检索条件和过滤范围 |
| `knowledge_chunk_refs_json` | json | 实际提供的知识片段 ID/Revision |
| `model_id` | varchar(160) | 模型身份 |
| `prompt_version` | varchar(80) | 生成模板版本 |
| `output_json` | json | AI原始结构化输出 |
| `validation_json` | json | ID、Operand、Factor、单位和冲突校验结果 |
| `generated_rule_version_id` | char(32) nullable | 通过结构校验后生成的 Draft |
| `status` | varchar(20) | `running/generated/rejected/error` |
| `created_at` | datetime(6) | UTC 创建时间 |

### 4.9 `dfm_publication`

记录中心库到 Agent 运行快照的发布结果。

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` | char(32) PK | UUID 发布 ID |
| `snapshot_id` | varchar(180) UNIQUE | 快照稳定身份 |
| `ontology_version` | varchar(32) | 本体版本 |
| `rule_set_id` | char(32) FK | 已展开的规则集 |
| `scope_type/scope_key` | varchar | 运行作用域 |
| `schema_version` | integer | Snapshot Schema 版本；`2` 为历史单判定，`3` 为一维全 AND，`4` 为两层 OR-of-AND，`5` 在此基础上增加可空独立门槛和风险类别；需要新契约的发布使用 `5` |
| `artifact_uri` | text | JSON/SQLite 发布物位置 |
| `content_sha256` | char(64) | 发布物哈希 |
| `status` | varchar(20) | `building/released/revoked` |
| `released_at` | datetime(6) | UTC 发布时间 |

发布校验必须证明：

- 所有关系引用存在且 Concept Type 合法；
- Check 的每个 Operand 使用权威 G ID，且 Feature 类别、参考对象语义、聚合、数据 Schema、量纲和单位完整一致；
  目标 OCCT Capability 是否支持该 G ID 由 Hermes 在计划编译时校验，不在 Mold 保存或发布 Worker 私有绑定；
- `conditions_json` 只用于 Factor 适用性筛选，不含 Geometric 合格判定；
- Schema 5 的 `evaluation_gate_json` 为 `null` 或严格四键门槛；引用的 Operand、数值和单位均通过相同契约验证，不能以缺值或零代替未知门槛；
- `acceptance_criteria_json` 是非空外层 OR 数组，每个内层 AND 数组也非空，`criterion_id` 在整条规则内不重复；每项表达式只使用本 Check 声明的
  Operand Alias 和白名单算术运算，比较符属于受控集合；
- Factor 条件满足其数据 Schema 或枚举选项；
- Factor 的 `source_policy` 只使用受控来源码，自动采信与强制确认来源均为允许来源且互不重叠；
- 自动采信的识别类来源声明了有效置信度门槛，要求证据时能够生成稳定 Evidence 引用；
- 每个判定项的阈值数值有限、上下限有效，且与表达式结果量纲和单位兼容；
- 同优先级、同具体度规则不存在冲突；
- 每条待发布 Rule Version 的 `severity` 属于四级受控代码，`severity_rationale` 非空；
  发布物保留这两个字段，规则内容哈希覆盖定级信息；
- 每个关键工程阈值具有审核状态，要求引用时 Citation 精确指向对应 `criterion_id`。

## 5. Agent 本地 SQLite

Agent 不复制管理库全部表，只安装一次发布后展开的运行投影：

```text
<HERMES_HOME>/workspace/dfm/ontology/dfm-ontology.sqlite3
```

当前实现位于 `tools/dfm/ontology/store.py`，数据库通过完整快照原子替换，不允许运行时逐行修改。

### 5.1 `snapshot_metadata`

保存 `snapshot_id`、数据库 Schema、Ontology Version、Rule Set Code/Version、Process、企业作用域、
发布时间和内容哈希。每个分析 Plan 固定记录 `scope_id/scope_version`，历史运行不受后续发布影响。

仓库示例文件身份是 `ontology.injection.default@1.3.0`，不代表实际安装或远程最新版本。Schema 2 历史字段在
`USES_OPERAND.qualifiers.operand_text` 中保存比较对象原文；Region 是 Discovery/Measurement
运行数据，不是本体概念。

Schema 3/4/5 发布快照与管理库对 JSON 字段采用相同名称，值仍是 JSON 对象、数组或标量，
不是二次序列化的字符串：Concept 使用 `aliases_json/data_schema_json/properties_json`，
Relation 使用 `qualifiers_json`，FactorOption 使用 `value_json`，Rule Version 使用
`conditions_json/acceptance_criteria_json`。Agent 的 Check Context 和 Plan 规则绑定也沿用
这些名称；Schema 4/5 将 `acceptance_criteria_json` 固定为两层 OR-of-AND 数组，Schema 5 还固定 `evaluation_gate_json`。
本地数据库可保存可空门槛；读取没有门槛列的历史安装库时仍按无门槛执行，旧绑定序列化省略空门槛以保持哈希。Schema 2/3 历史快照
继续按旧结构读取，不作为新发布物的命名范本。

### 5.2 `ontology_concept`

中心 `dfm_concept` 的已发布投影，只包含当前作用域可见、执行或解释所需的概念。
Factor Concept 的 `properties_json.source_policy` 随快照发布，供 Agent 的 Fact Resolver 决定候选值是
自动采信、请求确认还是因冲突转为用户澄清；本地库不保存项目实际 Fact。

### 5.3 `ontology_relation`

中心 `dfm_relation` 的已发布投影。Agent 用它完成：

- `Process → Check`：列出需要分析的 Check；
- `Check → Geometric`：生成 Operand 依赖与几何需求，当前 Operation 为实现细节；
- `Check → Factor`：澄清缺失信息并选择规则；
- `Check → Feature`：限定 Check 的业务特征范围；Operand 原文由 Hermes 绑定到 Discovery 结果；
- `AFFECTS/RELATED_TO`：给 AI 提供解释关系。

### 5.4 `factor_option`

当前系统/企业有效选项的展开结果，供 Desktop/Web 表单和 AI 规则生成上下文使用。

### 5.5 `rule_version`

当前 Rule Set 展开后的候选规则版本。Agent 先按 Check 及可选的 `comparison_operand_alias` 分组，在每组内按已确认的 Factor
和优先级选出适用 Rule Version；同组同优先级冲突仍报错。一个对象的能力缺失或测量失败不取消其它对象的候选、Fact 需求或结果。
Plan 固定各组所选版本及完整的发布态 `acceptance_criteria_json`，再编译其引用的
Geometric Operand 并执行 Measurement。测量后逐项计算合格判定；不得将判定项当作规则选择条件，
也不得因第一项不合格而跳过后续判定或选择默认规则。Schema 5 的独立门槛在合格判定之前执行，并保留门槛结果与依据。

Schema 5 中，`C_WALL_DRAFT` 和 `C_WALL_THK_TRANSITION` 的 `F_APPR_REGION_REQ` 条件由对应物理实例的
`quality.appearance_class` 选择；仅具备声明的外观 G 支持此路径，缺少能力或实例分类时不能退回全特征 Fact。
Worker 对未标注的面按非外观处理，混合或证据不足的过渡实例保留不可判定。其它 Check 继续使用既有人工确认 Factor，
不因 Schema 升级而自动采用逐面标注或默认非外观；Schema 4 的原选择语义保持不变。

每个 Check 的受检对象和物理测量实例对应一个综合 Evaluation；未配置受检对象时保留原 Check 级行为。任一 AND 组全部通过即 `pass`；所有组各自至少有一项失败
才 `fail`；没有组通过且至少一组因缺失或无效测量无法判定时，整体为无法判定，不能默认为 `pass`。
结果保存每个 `criterion_id` 的分组序号、
表达式值、单位、比较符、阈值、单项状态，以及原始 Measurement 和 Feature/Region 证据引用；
每个失败 Evaluation 只生成一个业务问题，不按判定项重复计数；两个明确受检对象可分别形成问题及独立证据。

Schema 3/4 发布 JSON 直接使用表字段名 `acceptance_criteria_json`、`conditions_json`
和 `severity_rationale`；不再发布旧的 `expression/comparator/threshold/result_unit` 单项字段。
Agent 本地投影沿用现有 `rule_version.severity`，增加 `severity_rationale`，
不新增本地口径表。Plan 固定所选规则及其定级字段；
失败 Evaluation、Finding 和 Report 继承该规则的严重度与定级理由，
当前问题列表、Viewer 和 HTML 按业务问题类型汇总，不使用严重度划分高中低风险；严重度及理由仅保留作规则元数据。
Schema 2 历史快照中的 `warning` 或缺失严重度只可作为“历史未定级”展示，
不得默认为 `medium`，也不得在运行时借用 Check 的 `default_severity` 补齐。
Schema 2 的单表达式字段和 Geometric 规则选择条件仅供历史快照兼容执行；Schema 4/5 发布物
使用 `acceptance_criteria_json`，不再把技术指标合格阈值发布到 `conditions_json`。

本地库不需要 `rule_set_item`、审批、用户或知识文档表；这些只属于管理控制层。

## 6. 本体如何真正被 AI 使用

Agent 提供有界的 Check Context，而不是把整个数据库或完整本体放进 Prompt：

```text
dfm_analysis(action="context", project_id=..., check_id=...)  # check_id 必填
```

返回：

```json
{
  "snapshot": {},
  "check": {},
  "relations": [
    {"predicate": "USES_OPERAND", "object": {}, "qualifiers_json": {}},
    {"predicate": "REQUIRES_FACTOR", "object": {}, "qualifiers_json": {}}
  ],
  "factor_options": [],
  "rules": []
}
```

它有三个消费者：

1. **规则生成 AI**：只可使用 Context 中声明的 Check、Operand、Factor、Option 和表达式 DSL，输出
   Draft Rule Version；
2. **分析 Agent**：知道为什么需要询问某项 Fact、当前执行哪些 Check；
3. **解释 AI**：结合已验证 Evaluation、概念定义、`AFFECTS/RELATED_TO` 和知识引用生成原因及整改说明。

AI 不直接查询任意 SQL，也不靠表名猜测含义。

## 7. 数据驱动的变更边界

### 7.1 新增规则

```text
新增/生成 Draft Rule
→ 校验 Factor 适用条件、OR/AND 分组、全部判定项、Operand 和单位
→ 依据经工程审核的分级口径填写严重度及定级理由
→ 工程师审核阈值、适用条件和定级依据
→ 加入 Rule Set
→ 发布新 Snapshot
→ Agent 原子更新本地 SQLite
→ 新 Plan 自动使用新 RuleBinding
```

Agent 已支持 Schema 5 通用编译、独立门槛和 OR-of-AND 判定；新增遵循受支持契约的规则无需逐条改 Agent 业务代码；
Agent 同时保留 Schema 2/3/4 历史兼容。可编译规则仍须具备目标 Worker 的全部实际 G 能力，不能用规则已发布代替算法验收。

### 7.2 新增特征和 Check

```text
OCCT 新增 Feature/Geometric Capability（Recognizer、部位选择器和 Calculator 为内部实现）
＋ 本体新增 Feature/Geometric/Check/Relation，并在 USES_OPERAND 中保存比较对象原文
＋ 规则库新增 Rule Version
→ Mold 按公共属性白名单发布不可变 Snapshot
→ Hermes 按 Snapshot 的 Feature/G ID 校验 Worker Capability，并生成几何需求与 RuleBinding
```

只要使用已支持的数据契约、聚合方式、表达式 DSL 和证据模式，
新增特征和 Check 不需要逐条改 Agent 业务代码。

以下情况仍需改 Agent 通用基础设施：

- 新表达式运算符或新的单位维度；
- 无法根据 Operand 原文、Feature 和 Capability 表达的新目标解析方式；
- 新的 Fact 来源和 Resolver；
- 需要专用视觉表达的复合证据图；
- Objective/Discovery 契约发生不兼容变化。

## 8. 发布物同步与运行绑定

### 8.1 同步的是规则发布物，不是几何会话

配置 ontology.endpoint 后，DFMService 初始化 BackgroundOntologySync；线程立即执行首次同步，再按 interval_seconds 周期重试。应用是否在启动时创建 DFMService，需结合实际入口的启动初始化验证，不能仅凭线程类存在推定所有入口已完成同步。主动同步仍通过既有工具入口执行，不另建安装脚本。

同步实现按 process、organization_id 查询发布物；设置 pinned_snapshot_id 时使用固定发布身份，而非始终追 latest。当前 Hermes 不发送 ontology_version 筛选参数，也不要求它与 rule_set.version 相等；兼容校验使用 schema_version，Plan 固定 snapshot_id 与内容哈希。下载后校验身份及内容哈希，保存 packages 历史包，再原子安装本地 SQLite。失败保留日志和已有可用投影，不改写已完成 Run。

ontology_version 进入发布物内容哈希；中心 `dictionary` 以及未指定 snapshot_id 的 `checks/context` 接口支持按它筛选，显式使用这些筛选的客户端会受标签变化影响。当前 `/publications/latest` View 只转发 process、organization_id，不接受该筛选。已发布 Snapshot 不可只改此字段或沿同 ID 换包；Hermes 会拒绝同 ID 对应不同内容。更正发布信息须按中心库的不可变发布流程处理，保留原身份及历史证据。

是否获取最新要分别检查：远程返回的身份、本地缓存包、本地安装元数据、新 Plan 固定的身份。安装成功不表示已经开始的分析会换用新规则。签名、撤销与认证策略按实际实现和部署配置验收，不能仅因有 SHA256 就声称完成签名认证。

代码入口：`tools/dfm/ontology/sync.py`、`store.py`、`tools/dfm/service.py`。目录和诊断见[运行手册](dfm-analysis-runbook.md)。

### 8.2 一次分析固定什么

规则发布物保存 snapshot_id、schema_version、ontology_version、规则集版本与内容哈希。Hermes 的 ontology_snapshot_id 表示该发布身份，与 Worker 几何 snapshot_id 分开保存。

每个 Run 固定规则发布版本；增量片段固定自己的几何状态和已确认 Fact。选中的 Rule Version 及完整 acceptance_criteria_json 保留在判定依据中，不能在某项不合格后换用默认规则。已完成运行保留原发布物与结果，规则更新进入新的 Run。

报告目录作为独立的可选投影传递：同一已验证 SQLite 连接生成 `CompiledOntologyPlan.report_catalog`，经 `ProcessPlan.report_catalog` 在新分析 Plan 中固定为可选 `report_metadata`。目录保留本次发布全部有效风险类别（包括没有 Check 的类别）、Check 的分类及特征归属、规则说明/条件/判定组/门控/引用和版本化展示顺序；不按当前 Worker 能力过滤，也不进入 Evaluation、RuleBinding 或 Worker 请求。未分类检查仍保留，现有 `coverage_gaps` 直接复用。

`dfm.report.enabled` 对新建独立注塑 Plan 默认开启，显式设为 `false` 可回退。其他工艺沿用原格式。启用时必须取得合法非空目录且 ID/hash 与 Plan 一致。无分类旧包提示更新，坏目录或身份错配明确拒绝。续计划沿用父 Plan 的完整报告元数据与发布身份，不受当前开关或 latest 改变。旧 Plan 缺字段时读写仍不补字段，禁止自动迁移。Plan/Run 的 `plan_snapshot` 无损保存嵌套未知字段。未知报告版本允许只读保留，但执行、续跑和重新生成入口须先调用 `require_report_support`，兼容保护客户端传空的支持版本集合。报告目录及冻结接口见 `tools/dfm/report_catalog.py`，不另建运行状态机。

新独立 Plan 的 `report_metadata.display_name` 保存报告显示名、断词、静态字体身份和封面预检结果。现有 `dfm_analysis(action="plan", report_display_name=...)` 可传纯文本零件名；省略时为“零件分析”，不从模型文件名取值。Playwright 配套的受控无界面 Chromium（不是桌面 Electron）在写入 Plan 前测量48号最多6行、36号最多8行及下方字段实际高度。缺字由系统字体补字后测量；浏览器不可用、启动失败或8秒总预算到期时，使用48号60字、36号100字的保守长度判断，并将方法、原因及耗时记入 `display_name.preflight`。实测/保守判断仍超界才要求调整显示名，不改原 STEP；受控字体损坏仍须修复，不能伪装为环境降级。浏览器由 Playwright 的已安装缓存或 `PLAYWRIGHT_BROWSERS_PATH` 提供，缺少它不阻断符合保守上限的新分析，正式 PDF 构建仍需受控浏览器。续计划保留原结果；只读加载不启动浏览器。字体来源、许可和固定摘要见 `tools/dfm/reporting/assets/display_name/manifest.json`；交付报告按实际文字、3500一级常用汉字和必要符号重新生成静态字重子集后测量分页。

`report_metadata.discovery_sources` 按 Discovery Snapshot 身份固定当前覆盖来源及活跃片段引用的几何、引用列表和产物描述；增量计划继承旧片段原投影，新片段另存新投影，同一特征 ID 的不同几何版本不能合并。校验复用既有 Discovery 哈希算法，不改变原 Snapshot 身份；旧哈希未覆盖可变 `Fact.value` 或语义标签，因此不将这些当前值当作冻结事实。执行事实仍以固定 Plan、绑定及 Evaluation 为准，生成报告不再读取当前特征行来重建旧来源。

部位中文名称等呈现字段在新 Plan 创建时固定到 `report_metadata.presentation_sources`：按 Discovery 身份白名单保存 kind、label、description、区域语义及 Viewer 序号，并单独计算内容摘要。新投影还固定创建时已确认、未撤销的全局 `material`、`mat_family`、`process`；同名确认沿用服务的最后有效值。即使某材料组合没有匹配规则，也必须保存其报告上下文，不能只从成功绑定的执行片段反推材料。投影内可选的 `plan_report_fact_refs` 与保存的 `report_facts` 身份集合须完全一致，不增加 Discovery 或执行片段依赖。

旧片段沿用原投影，同一 Feature ID 跨 Snapshot 不混用；无 `plan_report_fact_refs` 的旧投影继续按原 Discovery/执行片段引用校验，不从当前事实补齐或补写新字段。未知嵌套字段在 C0 读写中保全。报告生成只读取固定投影，不读取当前 `Feature`、任意 properties 或当前 Fact/Observation；来源缺失、错配或摘要损坏明确拒绝。阶段二开发候选中尚缺整个呈现投影的 v2 Plan 应建立独立新分析。该投影仍放在可选报告元数据内，不增加执行契约字段。

`tools/dfm/reporting/report_input.py` 从 Run 固定 Plan、全量 Evaluation/几何结果、固定 Discovery 及 `coverage_gaps` 构建唯一 `runs/<run>/artifacts/report_input.json`，类型为 `dfm_report_input`，输入版本为 `dfm-html-runtime/v2`。该内部输入保留工程追溯内容，不可直接嵌入交付 HTML；后续渲染须输出白名单。首次物化分配独立随机公开报告号，原子写入且不覆盖；登记前崩溃重试须校验全部来源后复用原文件及号码。封存、来源大小和摘要校验在清单写锁外进行，登记输入与进入 REPORTING 在同一清单事务中完成；并发修改或取消导致事务拒绝，候选留存而不冒充最终报告。

运行调度支持固定 v2 Plan 的事实构建与恢复：唯一输入通过 `fact_document` 投影为公开白名单，`fact_evidence` 生成独立派生资源，`fact_renderer` 使用统一页计划生成 HTML/PDF；不改原结果契约，也不交给旧 HTML Runtime。事实文档和不同说明的事实回退候选以现有 ArtifactRecord 登记，不新增字段或可变报告状态文件。可选 `dfm.report-editor/v2` 上下文只来自已登记且校验通过的事实文档；`dfm-html-llm/v2` 仅补充类别及综合说明的纯文本解读，通过原 `report_context`/`render_html` 入口交换。总预算从事实登记后开始，来源损坏仍报错；AI 失败、超时和未启用各有准确说明，最终提交竞争与恢复沿用 Run 终态保护。候选及来源信息留在工程内部，交付 HTML 不嵌入完整本体、规则库或诊断数据。C0 的空支持版本集合仍用于回退保护验证，默认启用开关保持关闭；隔离分类候选以“V1.0.14 分类候选，未发布”展示，不等于正式发布或日常采用。配置、模型交换、恢复与终态规则见运行手册第5节。

### 8.3 Check、变量与结果的关联

Check 通过 USES_OPERAND 绑定公式 alias 与 G；Operand 是现有关系及规则引用，不新增 CheckOperand 表。一个 Check 可依赖多个 G，同一 G 可供多个 Check 复用。显式受检对象各自选规和形成业务问题，不按公式操作数、测量数或判定项数重复统计。

快照续租、分组确认、计算去重、coverage、跨快照 provenance 和 result_manifest 的实现细节由[会话接入设计](dfm-geometric-session-contract.md)维护，本节不复制运行状态机。

## 9. 实现核对与迁移边界

核对日期：2026-11-13。Hermes 已合入团队 `dfm-hermes-agent@1876089f`，配套 Worker 3.1.0 / bundle 2.6.0。
正式发布为 `RS_INJECTION_MOLDING_BASE@V1.0.12`：RuleSet `V1.0.12`、Schema 5、71 条规则，`ontology_version` 仍为 `V1.2.9`（本轮受控 Excel 版本标签），内容 SHA-256 为 `712ce660b6b91726a47e941324e3b696c0cc2dfd6e3e7ca0f3c2601423ad24e6`。隔离验收使用过的 V13 是测试版本，不是另一条正式发布；本次未更改已发布标签。

正式 HTTP 发布物已在空 SQLite 验证首次安装及重复同步幂等；另一个全新 profile 经正常 DFMService 完成真实 STEP 导入、分组确认后续算及 HTML 生成，该报告已在实际 Electron 编辑器和展示页打开。新外观 G 的分类与求值另有原生 Worker 验证。这些软件链路验收不等于客户模型工程认证、外部大模型生成或安装器升级验收，也不表示保留的旧日常环境已切换。升级步骤见[部署指南](dfm-deployment-environment.md#34-已有-windows-环境升级)。
门槛、旧包兼容及外观范围回归见 `test_catalog_alignment.py`、`test_geometric_instances.py` 和原生 Worker 测试；受检对象分组、部分能力缺失、冲突及独立报告回归见 `test_comparison_operand_groups.py`。

| 内容 | 核对入口 | 状态与边界 |
| --- | --- | --- |
| 规则包 Schema 2/3/4/5、分组判定和独立门槛 | `tools/dfm/schemas/ontology_snapshot.schema.json`、本体编译与 Evaluation 实现 | 旧包按原语义读取；Schema 5 必须显式包含门槛字段 |
| SQLite 安装、固定身份、有界 Check Context | `tools/dfm/ontology/store.py` | 现有代码入口；实际选中版本读元数据 |
| 同步、历史包、撤销与回滚入口 | `tools/dfm/ontology/sync.py` | 现有代码入口；远端鉴权、发布内容与运行策略需部署验证 |
| 示例规则包 | `tools/dfm/scopes/injection/ontology_snapshot_v2.json` | Schema 2 示例，不代表远程最新发布 |
| Worker 直接 G ID 与常驻会话 | `tools/dfm/runtime/process.py`、OCCT Worker 公共 v2 Schema | 已落地；普通计算不使用旧 Metric／Quantity／Region 请求路由 |
| 中心九表与管理界面 | Mold `aimold_app/models/dfm_*`、`views/dfm_management.py`、Web `ruleCatalog` | 已落地模型、审核生命周期、规则集编排、发布和撤销界面；生产数据状态需部署核对 |
| Excel 导入与新增“影响范围” | Mold `import_dfm_v2.py`、`sync_dfm_workbook_ontology.py`、`V2.2.3.xlsx` | 已按表头读取并写入 `Factor.properties_json.impact_scope`；界面允许修正，重导入以 Excel 为准 |
| 版本化发布与四个运行接口 | Mold `dfm_publication_service.py`、`dfm_runtime_urls.py` | 不可变 Artifact、SHA-256 校验、latest/dictionary/context/artifact；实际发布 Schema 由目标发布物核对 |
| Mold 公共属性投影 | Mold `dfm_concept_property_service.py`、`dfm_publication_service.py` | 发布器按稳定 Feature/G ID 生成当前属性并严格使用白名单；旧 Worker 绑定字段不再读取、回填或发布，不要求迁移历史 JSON |

迁移时逐条辨别旧 conditions_json 内的几何条件：合格要求进入 acceptance_criteria_json；经工程确认的检查触发门槛进入 Schema 5 的 evaluation_gate_json，不伪装成 Factor。判定项 ID、单位、比较符、引用和 AND／OR 语义均需验证，不能按字段形状机械搬迁。

迁移补充约束：旧单项 expression_json／comparator／threshold_json／result_unit 仅作迁移来源；真正的合格要求经审核转为判定项。旧单阈值规则的 support_type=threshold Citation 可在审核后绑定迁入的 criterion_id；多判定项的阈值引用必须逐项确认，不能自动关联到任意判定项。

数据库级 CHECK 约束须在历史 warning 版本退出可发布状态，或建立明确历史豁免后再启用。未工程评审的历史等级不批量改写；已发布内容与哈希保留，旧字段退役以数据、发布器和 Agent 迁移验收完成为前提。此处保留迁移约束，不表示本次已修改或部署 Mold。

新 Worker 使用审核后的权威 G ID，发布团队同步属性白名单；两端用共享样例与契约测试验证，不只修改文档。旧发布物及历史分析不可原地改写，旧开发运行数据需显式重建且不覆盖历史。

规则严重度与理由仍属于版本化内容，逐条工程评审后变更；不批量把 warning 改成某个等级。当前报告统计只使用业务问题类型。历史细节见[归档对齐记录](archive/2026-10-19/dfm-catalog-contract-alignment.md)。
