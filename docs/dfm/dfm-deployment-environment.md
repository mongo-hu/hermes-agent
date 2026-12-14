---
title: "DFM 部署环境定义"
status: implementation-reference
updated: 2026-12-07
type: deployment-guide
---

# DFM 部署环境定义

[开发导航](README.md) · [运行排查](dfm-analysis-runbook.md)

本文件只维护依赖、配置、启动与环境验证。总体流程在[主流程](dfm-main-workflow-explained.md)，常驻 Worker、单轮识别与分组确认的目标接入在[会话设计](dfm-geometric-session-contract.md)，不在此复制全流程图。

当前随仓交付 Worker 3.4.2 / `dfm.geometry/v2` / bundle 2.13.0，采用单轮识别、分组确认和按依赖计算。Schema 5 规则的几何门槛、外观分类和独立比较对象见[会话记录](dfm-geometric-session-contract.md)与[规则契约](dfm-rule-catalog-database-design.md)。同为引擎 3.4.2 的旧安装可能仍是 bundle 2.11.0，必须同时核对能力、bundle 和文件哈希。PythonOCC 仅在选择内部参考后端时需要，不要求 C++ 引擎安装进 Agent 的 Python 环境。

2026-12-07 薄钢报告及不等高侧壁修复已同步：开发构建、`out/install/hermes-subprocess` 与 Hermes 随仓目录均为指纹 `ed75bbd1ed538e12fa50fc8a29ebb42595b3549373d00546f2b20970884fcf2b`，版本仍为 3.4.2 / 2.13.0。完整运行包的 59 个文件逐一核对哈希，包含九类特征和六个正式薄钢 G。当前配置的 `dfm-geometry-exe/windows-x64/dfm-geometry.exe` 路径无需改变，重启 Hermes 后台及 Desktop 即可加载修复。旧项目应重新识别、确认并生成计划，不能静默恢复旧构建的审查快照。具体身份和验收见[薄钢核对](dfm-thin-steel-rule-alignment.md)。

`available` 表示依赖与能力探测成功，不等于算法已获工程认证。不要将参考结果或旧 Capability 直接当作生产发布依据。

> 2026-12-11 一般孔运行包已迁入：合并后的完整 59 文件已同步到 `dfm-geometry-exe/windows-x64`，保留正式孔芯五项及共享底厚兼容，增加一般孔指标。Worker 3.4.2 / bundle 2.13.0，构建指纹前缀 `7ea2f3228e14`。194 项消费端／真实联调与 22 项会话契约通过；随仓路径另复测 12 项通过（已计入前述覆盖范围）。身份、底厚模式、备份及重启说明见[一般孔指标接入](dfm-geometric-session-contract.md#一般孔指标按加强筋通用链路接入2026-12-11)。本次未强制重启现有后台。

## 1. 版本基线

2026-11-27 基线记录（薄钢新构建差异见上文）：

| 位置 | 实测或源码要求 | 用途 |
| --- | --- | --- |
| Hermes `tools/dfm/runtime/process.py` | 接受 bundle 2.11.0 / 2.13.0 | 旧安装可加载旧规则；新版语义和测量选项另按实际 capability 核验 |
| Worker 当前安装输出 | 引擎 3.4.2 / bundle 2.13.0 | 随 EXE 交付同版 DLL、Schema 和许可证 |
| Hermes `dfm-geometry-exe/windows-x64/dfm-geometry.exe` | 引擎 3.4.2 / bundle 2.13.0 | 安装输出 `bin/` 的文件放在该目录根部，`share/` 保持子目录；默认 executable 路径不变 |

上述基线当时的 59 个安装输出曾与随包目录逐文件核对；EXE 的 SHA-256 为 `ae5f2566ca648fae8ab07c49a760ba49ec696cd8fb1b13b940e175db0ffd372c`，dependency fingerprint 为 `db9de905d51508025da20049de8006a2edc027a876f0818efd3ba9f4edbcfcfb`。这是历史验证身份，不代表当前随仓包或薄钢新构建。旧运行目录和已有项目不自动替换。安装包不再携带旧 `dfm-geometry-worker.exe` 及旧 gRPC `protocol/` 制品；当前外部链路使用 `dfm-geometry.exe` 的 stdio v2 会话。

安装时交付完整目录中的 EXE、DLL 和 Schema；不能只把版本号或一个 EXE 替换掉。先验证独立安装目录，再修改 `dfm.geometry.executable` 并重启持有旧 Worker 的 Hermes 后台。详细构建与安装步骤由 Worker 仓库维护。

### 1.1 Hermes 与 PythonOCC 参考环境

| 项目 | 要求 |
| --- | --- |
| Python | `>=3.11,<3.14` |
| PythonOCC | 与所用 OCCT ABI 匹配并锁定版本 |
| VTK | 壁厚参考采样需要 |
| PPTX | `python-pptx==1.0.2`，由 `dfm` extra 管理 |
| 编码 | UTF-8 |

### 1.2 OCCT C++ 项目（当前 experimental，目标 production）

| 项目 | 要求 |
| --- | --- |
| C++ | C++17 或 C++20，项目内固定 |
| 构建 | CMake；推荐 Ninja 或平台原生生成器 |
| Windows | MSVC x64 与匹配的 Windows SDK |
| Linux | 受支持的 GCC/Clang x86_64 工具链 |
| OCCT | 固定明确版本、编译器 ABI、构建选项和第三方依赖 |
| 测试 | CTest + 单元/契约/Golden/E2E；按需使用 sanitizer |
| 交付 | 版本化可执行文件或容器镜像，不使用漂移的 `latest` |

`dfm-geometry` 作为独立 C++ 项目构建；其本地源码/构建目录被 Hermes `.gitignore` 排除。
Hermes 不链接或 vendoring C++ 内部库，只发现已构建的可执行程序，并依赖其 Capability 与
版本化进程协议。

### 1.3 分别记录三种版本

| 内容 | 核对位置 | 发布记录要求 |
| --- | --- | --- |
| 本体规则发布包 | 本地 SQLite 元数据、Plan 固定身份、ontology_snapshot.schema.json | schema_version、发布身份、规则集版本与哈希；不把仓库示例当作最新 |
| 几何通信 | EXE 能力、runtime/process.py 和 Worker schemas/session-v2.schema.json | contract_version=dfm.geometry/v2、schema_bundle_version、engine_version、dependency_fingerprint；与实际安装文件匹配 |
| 显示与测量制品 | 实际 Artifact Schema、Manifest 和内容哈希 | 几何／网格身份、采样精度和制品版本，不混用三角形编号 |

Agent 当前接受规则包 Schema 2/3/4/5；Schema 5 要求每条规则包含可空的 `evaluation_gate_json`，旧包不接受该字段。规则包版本不等于几何通信 v2。当前外部链路接受会话 bundle 2.11.0/2.13.0；逐面外观规则还要求 G 能力声明 `requires_annotations: ["appearance"]`，仅版本匹配不足以证明可执行。受审 `USES_OPERAND` 的 `minimum_schema_bundle_version` 和 `measurement_context` 分别核对实际 bundle 与该 G 的 context schema；缺失能力输出 unsupported，不回退到另一测量位置。方向、成型范围等运行上下文仍来自用户确认结果。BOSS 外根与孔底通过同一公开 G 的独立测量上下文分别判定，未知或不适用不转换为零。EXE、DLL 和 Schema 必须来自匹配的安装产物；正式规则身份及 `ontology_version` 的命名边界见[规则契约第 8、9 节](dfm-rule-catalog-database-design.md#8-发布物同步与运行绑定)。

## 2. 当前 Python 依赖

DFM 的 Python 依赖在 `pyproject.toml` 的 `[project.optional-dependencies].dfm` 中声明，
并由 `uv.lock` 锁定。其中 HTML 报告编辑器需要 Python 包 `playwright`，还需要与该包匹配的
Playwright Chromium 浏览器。请在 Hermes Agent 仓库根目录、使用**启动 Agent 的同一个 Python 环境**执行：

```powershell
python -c "import sys; print(sys.executable)"
python -m pip install -e ".[dfm]"
python -m playwright install chromium
```

使用 uv 安装 Python 依赖时，对应命令是：

```powershell
uv sync --active --extra dfm --locked
python -m playwright install chromium
```

`pip install -e ".[dfm]"` 和 `uv sync --active --extra dfm --locked` 安装的是 Python 包；
二者都**不会**自动下载 Chromium。浏览器安装命令应在同一已激活环境中运行，
不能以系统 Chrome 或 Electron 自带浏览器代替。若只升级了 Playwright，也应重新检查浏览器。

当前 PythonOCC 参考 Worker 仍通过 conda-forge 安装原生库：

```powershell
conda install -n hermes-dev -c conda-forge pythonocc-core vtk
```

这组依赖不应被复制为 OCCT C++ 生产项目的构建方式。生产项目独立管理 OCCT C++、编译器、
链接库和镜像，并通过契约测试证明兼容。

## 3. Windows 开发环境

### 3.1 Hermes/Python 参考环境

```powershell
conda create -n hermes-dev -c conda-forge python=3.11 pythonocc-core vtk pip
conda activate hermes-dev
python -m pip install -e ".[dfm]"
python -m playwright install chromium
```

按路径创建的环境（例如 `D:\python-envs\hermes-agent`）应使用
`conda activate D:\python-envs\hermes-agent`，并确认 `python` 指向
`.vscode/launch.json` 中启动后端的解释器。独立终端还应使用与后端相同的
`HERMES_HOME`，否则 doctor 会读取另一份配置；例如本地调试配置使用
`$env:USERPROFILE\.hermes` 时，安装完成后在仓库根目录运行：

```powershell
$env:HERMES_HOME = Join-Path $env:USERPROFILE '.hermes'
python .\hermes dfm doctor
python .\hermes dfm doctor --json
```

检查文本输出中的 `HTML report Playwright installed`、`HTML report Chromium usable`
是否均为 `True`；JSON 输出检查 `html_report.ready` 是否为 `true`，并查看
`html_report.python_executable` 是否是启动 Agent 的环境。这个检查会短暂启动并关闭
Chromium，不会创建报告。`dfm doctor` 的顶层 `ok` 仅反映配置与工作区基础状态，
不能代替对 `html_report.ready` 的检查。

### 3.2 OCCT C++ 项目

建议安装：

- Visual Studio Build Tools 的 Desktop development with C++；
- CMake、Ninja；
- VS Code C/C++ 与 CMake Tools；
- 与 MSVC ABI 匹配的 OCCT 构建或二进制发布物。

`dfm-geometry` 独立项目典型命令：

```powershell
cmake -S . -B build -G Ninja -DCMAKE_BUILD_TYPE=Debug
cmake --build build
ctest --test-dir build --output-on-failure
```

实际 OCCT 路径、Toolchain 和 Preset 由 C++ 项目维护，不写死在 Hermes 配置中。

### 3.3 Hermes 启动

```powershell
python .\hermes serve --host 127.0.0.1 --port 9120
npm run dev --workspace apps/desktop
```

### 3.4 已有 Windows 环境升级

1. 在实际运行的 Hermes checkout 保存本地改动，再同步团队 `dfm-hermes-agent` 分支。完整保留 `dfm-geometry-exe/windows-x64` 内的 EXE、DLL、Schema 和许可证；本轮不要求重新编译 Worker，也未新增 Python/npm 依赖。
2. 核对启动器、IDE、`HERMES_DESKTOP_HERMES_ROOT` 或桌面的远程后端地址是否仍指旧 checkout/服务；同一 `HERMES_HOME` 下核对 `dfm.geometry.executable` 和 `dfm.ontology.endpoint`。显式旧 EXE 路径会优先于新随包程序。
3. 先核对该 profile 的活动会话和未完成 Run，包括等待人工输入的任务；先完成或由使用者明确处理，不能仅凭没有运行中的 Worker 就切换。正常关闭旧桌面和后台，冷备配置、聊天、工程、报告及旧完整运行包，再更新运行入口。本轮只修改后台与随包 Worker，已有匹配桌面无需因本次补丁重建；若桌面代码也有独立更新，仍按其部署步骤执行。单独关闭桌面不会替换仍在运行的独立后台。
4. 使用后台的同一 Python、同一 profile 执行 `python .\hermes dfm doctor --json`，核对实际 EXE、3.4.2/2.13.0、所需 G 和 `html_report.ready`。仅缺少已有依赖时按第 2 节补齐，不要清空已有环境。
5. 确认目标为管理员已发布的版本，通过正常 `dfm_project` 工具的 `sync_ontology` 操作同步，再用 `ontology_status` 核对管理员给出的 `snapshot_id`、规则集版本和 `content_sha256`。这两个是工具操作，不是 `hermes dfm` CLI 子命令。配置 endpoint 后，DFMService 在本地无有效归档时同步下载，随后后台立即检查并按 `sync_interval_seconds`（默认 300 秒）轮询；启动不等于已取得最新包，应以状态为准。`pinned_snapshot_id` 非空时继续固定该版本，升级前先确认是否应解除旧固定。空安装库的首次实际安装返回 `changed=true`，同包重复同步返回 `changed=false`；服务可能已在启动时完成下载，因此第一次主动同步返回 `false` 也正常。
6. 用新项目/新 Run 做一次 STEP 上传、分组确认、分析及 HTML 报告验收。已有 Run 固定原规则快照；跨 Worker 构建恢复旧会话会明确报 `geometry_recovery_dependency_changed`，不能承诺旧任务原地续跑。保留旧 profile/程序用于查阅，勿删除历史数据。

先升级并验收消费者代码及 Worker，再采用新规则发布。Git 拉取只交付代码和随包程序，不等于数据库规则发布或本机已同步。团队规则入口为 `http://10.50.84.176:18000`；本次已发布 `RS_INJECTION_MOLDING_BASE@V1.0.15`，content hash 为 `cf883da1bc797e7dcc95e714d36a2d424dca71500351bb0444c79ab722709db2`。兼容代码和完整 Worker 验证后，在实际 profile 的 `dfm.ontology` 中设置 `endpoint` 并将 `pinned_snapshot_id` 固定为该 ID，再通过正常同步和 `ontology_status` 核对实际采用。更新配置不要求开发者安装 MoldMind。固定 pin 不会随未来发布自动前进，后续按已验收的发布身份更新；空 pin 自动跟随 latest，仅用于已经确认兼容的客户端。

未升级的 Hermes 应保持 V14；旧客户端会拒收包含新增受审 qualifier 的 V15 包并保留原缓存。已升级代码配旧 Worker 时，新语义或孔底选项缺失会明确缺能力，不能视为全部指标已能自动计算。回退应成套恢复旧 Hermes、完整 bundle 2.11.0 Worker 和 V14 固定规则，保护切换后新增的聊天、工程与报告，不用旧 profile 覆盖新数据。

## 4. DFM 配置

2026-12-08：Desktop 的 DFM JSON 制品读取不再套用通用文本预览的 64 MiB 上限，适用于三维清单、显示网格及拓扑映射。路径、敏感文件和 `.json` 类型校验保留；STEP 附件上传、文本预览和图片读取限额沿用原设置。更新后重启 Desktop 主进程生效，后台和正在运行的分析无需为此重启。后续再优化清单重复字段、分组按需加载及大型制品解析。

特征与出模审核的 GET `/api/dfm/projects/{project_id}/discovery/review` 默认等待时间为 120 秒，覆盖初次加载、刷新和编辑前读取。普通 API 仍为 15 秒；调用方显式指定的超时优先，保存和几何运算预算不变。`6_steel.stp` 的当前审核响应约 38.9 MB，实测首次响应约 18.5 秒，原 15 秒等待会中断正常请求。该调整仅修复等待预算；大型清单复制、组装和序列化的性能优化后续处理。

审核提交时显示等待进度条、提交组数和已等待秒数；进度条不表示完成百分比。恢复几何会话、重放识别结果、保存审核与更新三维数据可能耗时较长，可在后端终端或 `HERMES_HOME/logs/agent.log` 查找 `DFM review confirm`、`DFM review save` 和 `DFM geometry recovery`。日志包含项目 ID、阶段、耗时、失败码；几何任务另有阶段及心跳日志。`stage=completed` 表示服务端已组装返回结果，界面收到成功响应后才显示提交成功。失败后停止“提交中”，保留错误和选择项，后台刷新状态供用户核对；断开的会话不会在失败清理时再自动重放一次。

模型加载、会话恢复和同步 Worker 请求执行期间，会话受活动保护，不参与空闲、容量和内存回收；结束或失败后释放保护。该修复需重启 Hermes 后台，界面进度提示需更新并重启 Desktop。此改动不改变现有保存接口为后台任务；不主动重试用户的确认操作。

若返回 `review_save_failed`，表示项目仍有未成功保存的审核操作；其 `reason` 可能来自上次失败，不表示本次已再次调用 Worker。审核页面会从当前分组映射出未保存项，提供“重试未保存的组”按钮。确认重试允许包含其他分组，但必须覆盖全部尚未保存的失败对象；前一批已经成功确认的对象无需重复确认。新增分组再次保存失败时更新失败范围，下一次只需重试剩余项。只有失败对象实际确认并持久化后才解除分析／报告限制，刷新或重启不会清除失败记录。几何编辑、删除失败仍须重试原操作。

识别结果合并使用 Worker 已声明的可选任务模式：对 `snapshots.merge` 发送顶层 `as_job: true`，等待过程中查询任务、续租并打印阶段、实际工作计数及耗时；恢复日志只记录成功的最终快照。重放合并时也使用任务模式。Worker 须同时具备真实工作进度记录、关系索引查重和正确错误传播的修复，不能只更新 Hermes。`snapshot_conflict: geometry_operation_timeout: ...` 属于旧版错误包装，实际是超时，不应反复按语义冲突重试。Hermes 的 `dfm.geometry.timeout_seconds`（默认 900 秒）和 Worker 的“无进展／总时限”是不同预算；提高前者不会修复 Worker 的无进展误判。此改动仅涉及 Python 后台和 Worker 运行包，Desktop 无需为此再次构建。

2026-12-08 修复构建已同步到 `dfm-geometry-exe/windows-x64`；引擎仍显示开发版本 `3.4.2`，用构建指纹前缀 `63ec7f0d75eb` 区分之前的 `61992abb3bcd`。启动时应重启 Python 后台以加载任务模式的客户端代码。旧构建快照按现有恢复约束处理：仅有自动识别及主方向的项目可通过审核准备重新生成；保存了人工几何修订的项目不可直接清除恢复记录。`6_steel.stp` 独立验证识别全流程约 357 秒、合并约 23 秒，日志及运行包备份位于 `D:/workspace/Mold/work/dfm-merge-fix-20261208/`。

若 Desktop 显示 `DFM backend did not become ready`，先核对 `desktop.log` 中连接地址与后端 `agent.log` 的事件循环阻塞记录。2026-12-08 的实测中，9120 后端仍返回 HTTP 200，但 `/api/status` 响应约 18 秒，超过旧的 15 秒启动请求预算。线程栈同时定位到分析条件准备按条目重复深拷贝完整项目，现改为整批复用一次项目读取和因子／特征索引；项目缓存深拷贝移出全局缓存锁，仍保持调用方的数据隔离。启动探测单次最多 30 秒、总等待 120 秒，远程连接复查也使用 30 秒；普通业务 API 的默认超时不变。此修复需重启 Python 后台和 Desktop，不能只重启前端连接。

桌面以字节上传 `.stp` / `.step` 附件时，单文件上限为 **64 MiB**；仅 STEP 上传串行执行，读取、编码完成后每次附件请求限时 120 秒，排队时间不计入。后台 WebSocket 单条消息上限为 **96 MiB**，用于容纳 Base64 和 JSON。部署此功能须先更新后台，再更新桌面；图片和通用预览仍沿用原有读取限制。下面的 `intake.max_file_size_mb: 200` 是 DFM 文件导入的既有接收配置，与桌面上传上限不同，也不保证任意同等大小模型可完成几何分析；分析仍受模型结构、可用内存及几何超时约束。

当前代码可使用：

```yaml
dfm:
  runtime:
    python: auto
    max_concurrent_runs: 1
    timeout_seconds: 900
  intake:
    max_file_size_mb: 200
    max_pages: 50
  defaults:
    process: injection
  ontology:
    endpoint: "http://<Mold后端地址>:8000"
    process: injection
    sync_interval_seconds: 300
    # organization_id: "<实际组织ID>"
    # pinned_snapshot_id: "<需要固定的发布身份>"
  geometry:
    backend: occt_cpp_external
    executable: "C:/path/to/dfm-geometry.exe"
    timeout_seconds: 900
    session_lease_seconds: 900
    session_idle_timeout_seconds: 1800
    session_max_processes: 2
    session_memory_budget_mb: 4096
    job_poll_interval_ms: 100
  evidence:
    max_markers_per_image: 10
  retention:
    keep_failed_runs: true
  drawing:
    enabled: true
```

`dfm.geometry.backend` 使用几何引擎实现和部署位置命名，不使用 STEP 输入格式作为后端名称：

- `occt_cpp_external`：调用独立的 C++ `dfm-geometry` 可执行程序；
- `pythonocc_internal`：调用 Agent 仓库内置的 PythonOCC 参考 Worker。

旧值 `occt_cpp`、`step` 仅作为兼容别名继续读取，并分别归一化为上述两个名称；新配置不要再使用旧值。
内部 Analyzer key 暂时仍为 `occt_cpp`、`step`，用于兼容已有 Plan、Run 和 Artifact，不属于用户配置契约。

程序按 `dfm.geometry.executable`、`DFM_GEOMETRY_EXE`、当前 Hermes 仓库内
`dfm-geometry-exe/windows-x64`、`PATH` 的顺序选择。配置相对路径时以 Hermes 仓库根目录解析。找不到程序时 OCCT Capability
显式返回依赖缺失，PythonOCC、NX/Parasolid 和其他占位能力仍按各自原有状态保留。

二维图纸管线只执行程序化 OCR，没有独立模型、Endpoint、API Key 或模型超时配置。OCR 后的语义
判断与 2D/3D 关联复用当前 Hermes 会话已经选择的大模型和凭据；Agent 提议 Observation/FusionLink，
DFM Runtime 校验契约并落库，几何模块验证 Feature/Region 与拓扑关系。其他行为设置进入
`config.yaml`，凭据仍按 Hermes 通用规则进入 secret 存储或 `.env`。NX 的遗留配置不是当前生产
路线，新的部署不得依赖它完成 STEP 分析。DWG 当前未纳入正式输入格式，也不安装 Aspose.CAD 等
商业 SDK。

## 5. 容器部署

当前 PythonOCC 参考镜像可以用于开发和契约回归，但不得标记为生产 DFM 镜像。部署形态需区分已接入与后续方案：

1. **同机/同容器独立进程**：当前接入方式。Hermes 管理 serve --stdio 进程与会话，不需要手工先启动 EXE；容器自身仍需验证匹配的运行库。
2. **独立计算服务**：后续部署选项；当前会话客户端不是 HTTP 客户端，不宣称已可直接配置 REST 地址使用。

无论哪种形态，都必须：

- 使用非 root 用户；
- 为输入、Job 和 Artifact 配置隔离目录与容量限制；
- 固定 Hermes、Engine、OCCT 和 Schema 版本；
- 配置 CPU、内存、临时磁盘、内部线程数、并发和超时；
- 不把 Token、客户路径或模型正文写入日志和镜像；
- Result 原子发布，Artifact 校验大小和 SHA256；
- Worker 崩溃不影响 Hermes 主进程和其它 Job。

## 6. 环境验证

### 6.1 当前参考环境

```powershell
python -c "from OCC.Core.BRep import BRep_Tool; print('OCC reference OK')"
python -c "import vtk, pptx; from PIL import Image; print('Reference dependencies OK')"
python .\hermes dfm doctor --json
```

`dfm doctor` 当前检查 Hermes 配置、工作区、PythonOCC 参考 Worker、`dfm-geometry` 可执行程序
及 Capability、ProcessAdapter 和随仓库默认 Snapshot；同时在 Agent Python 中检查 Playwright
是否已安装、Chromium 能否实际启动，并以 `html_report.ready` 报告 HTML 生成环境状态。
OCCT 状态为 available 只证明 experimental
Adapter 可执行，不代表 Django 发布、签名同步、生产认证或模具工程验收已经完成。

### 6.2 版本联调与发布验收

- 固定 Hermes 提交、Worker 构建与 OCCT／编译器 ABI、公共 Schema 和规则发布身份；使用对应正负契约样例，缺字段明确失败。
- 真实模型跑通识别、用户审核、所需 G、规则、问题与三维证据；available 不能代替精度、误报／漏报与工程验收。
- 验证大模型的时间／内存、取消、超时、崩溃与恢复；外部后端失败不自动降级内部 PythonOCC。
- HTML 在 Agent 同一解释器可渲染，报告任务独立排队，已有问题无需等待报告。

每次部署仍需验证：同一健康会话 STEP 只导入一次；分组确认后就绪分支先算；续租／查询／取消通道可用；改局部方向只失效相关结果；Viewer 与同版报告使用一致证据；重启后旧句柄显式失效。单轮版本实施后，还须验证所有类别在同轮形成审核快照、倒扣面与成型面分开、Worker 私有面索引同版且无删除残留、普通响应不携带该索引；不得沿用旧两轮演示结果宣称新方案通过。已有源码专项证据见会话文档第 10 节，不把 doctor 的 available 当作这些行为已在当前安装环境全部验收。

### 6.3 历史 Worker 安装验证

以下是 2026-10-28 的历史记录，不能用于证明 2.5.0 已安装或通过验收。Windows 开发验证目录为 D:/workspace/occt-worker/out/install/session-2.3.0-verification-20261028。该目录的 bin/dfm-geometry.exe、运行库及 share/dfm-geometry/schemas 一起交付；不能只复制 EXE。已从其它工作目录、仅包含 Windows/System32 和 Windows 的 PATH 运行公共会话契约 9 项及 Hermes 解析几何联调 5 项，均通过。具体命令及完整构建脚本见 Worker 会话文档第 8.10 节。

此目录没有覆盖用户配置或 Hermes 随包 EXE。开发接入应将 geometry.executable 明确指向匹配构建，再用同一 profile 的 doctor 核对实际版本；正式发布需固定可追溯源码和完整运行库，不能把当前含未提交修改的 Desktop build 当作发布包。

## 7. 常见问题

| 现象 | 检查项 |
| --- | --- |
| `ModuleNotFoundError: OCC` | 当前运行的是 PythonOCC 参考链路，解释器是否安装对应 Conda 包 |
| C++ 找不到 OCCT DLL/so | 编译器 ABI、Debug/Release、运行库搜索路径和 OCCT 发布物是否匹配 |
| STEP 读取结果不一致 | Loader/Healing 参数、单位、OCCT 版本和输入 SHA256 |
| 几何引用失效 | 是否跨 TopologySnapshot 复用了 Face index，GeometrySnapshot 是否一致 |
| 并发时随机崩溃 | 是否共享 Shape/算法对象，内部线程是否过度订阅，算法是否可重入 |
| 结果有图但无法定位 | Scene、TopologyMap、ScalarField 是否来自同一 RenderMeshSnapshot |
| C++ 后端失败后仍有结果 | 检查是否发生了禁止的 PythonOCC 静默降级 |

## 8. 发布记录

保存实际安装版本、规则身份与哈希、环境 doctor 输出、契约测试结果和真实样件验收记录。明确未实现／不适用能力、非认证结果及部署限制；不要从目标规划推断支持范围。

会话配置名及部署方式随实际实现更新本文件，运行产物与故障诊断维护在运行手册。旧协议的设计背景见[历史 OCCT 方案](archive/2026-10-19/plans/2026-08-18-dfm-architecture-workflow-and-occt-contract.md)，不从历史方案推断当前安装版本。
