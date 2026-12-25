---
title: "DFM 部署环境定义"
status: implementation-reference
updated: 2026-12-25
type: deployment-guide
---

# DFM 部署环境定义

[开发导航](README.md) · [运行排查](dfm-analysis-runbook.md)

本文件只维护依赖、配置、启动与环境验证。总体流程在[主流程](dfm-main-workflow-explained.md)，常驻 Worker、单轮识别与分组确认的目标接入在[会话设计](dfm-geometric-session-contract.md)，不在此复制全流程图。

## 1. 版本基线

Windows 随仓运行包来自 OCCT Worker 提交 `4633183`，保留了 `aaaae50` 中按定模、动模属性确定薄钢测量方向的算法。多次开发构建都显示 `3.4.2`，请用 `dependency_fingerprint` 核对实际运行的版本。

| 核对项 | 2026-12-25 随仓版本 |
| --- | --- |
| 引擎与通信协议 | `occt-dfm-geometry-3.4.2` · `dfm.geometry/v2` · `stdio-jsonrpc` |
| Agent 的握手要求 | `backend=occt`，`schema_bundle_version=2.14.0` |
| 能力清单 | 11 个特征类别、60 项几何指标，`review_approvals=true` |
| 构建指纹 | `6feda66dbe1d57be3f851913481cb0fbc1f411d831b09b89768352a9783db0b7` |
| EXE 的 SHA-256 | `153fe7200f6f63c65b2064d31e52c100097674e6c170e8c7ac49da4f284bb8b4` |

本次按安装清单核对 51 个文件，更新 EXE 和 4 份配套 Schema。将 `bin/` 下的程序与依赖放入 `dfm-geometry-exe/windows-x64/` 根目录，保留 `share/` 目录结构。用 `capabilities.get` 核对随包的 `share/dfm-geometry/schemas/geometry_capability_v1.json`。本构建支持 `recognition_preparation=recognition-preparation/1` 和 `wall_field_format=packed-v1`。独立凸台指标的处理见[会话契约](dfm-geometric-session-contract.md)。

本版保留自动分型边的快照证据。Hermes 仅为人工标注的分型边建立确认项，原有模侧和外观确认流程保持不变。仅识别时不会额外提交 `fields.prepare`。指标阶段沿用 `geometrics.compute` 的 `model_scan`，复用同一会话的基础场。

### Windows 本地启动前检查

在 Hermes 仓库根目录激活后台使用的 Python 环境，先运行 `python .\hermes dfm doctor`。查找 `External OCCT C++ executable`，把实际路径填入下方 `$exe`。示例使用随仓运行包。

```powershell
$exe = '.\dfm-geometry-exe\windows-x64\dfm-geometry.exe'
$cap = & $exe capabilities | ConvertFrom-Json
$cap | Select-Object engine_version, backend, contract_version, schema_bundle_version, dependency_fingerprint
$cap.geometrics.Count
(Get-FileHash -LiteralPath $exe -Algorithm SHA256).Hash
```

- 开发机配置了 `dfm.geometry.executable` 时，Hermes 优先使用该路径。若它仍指向旧 EXE，更新随仓目录不会改变这台机器运行的版本。
- 使用随仓版本时，清空显式配置和 `DFM_GEOMETRY_EXE` 环境变量，或直接将 `dfm.geometry.executable` 设为 `dfm-geometry-exe/windows-x64/dfm-geometry.exe`。
- 后台启动后会复用常驻 Worker。仅更新运行包时，重启持有旧进程的 Hermes 后台即可，无需重新构建 Desktop。新建分析后查看启动日志和 `occt_cpp: available`。健康检查只验证连接和能力，模型仍需单独验证。
- 已有项目固定了构建指纹。升级前保留旧运行包和恢复日志。没有人工几何修订的项目可以重新识别、确认并生成新计划。有人工选面或方向修订时，先用原构建核实恢复状态。

规则包 Schema 5 的几何门槛、外观分类和独立比较对象见[会话设计](dfm-geometric-session-contract.md)与[规则契约](dfm-rule-catalog-database-design.md)。PythonOCC 仅在选择内部参考后端时需要。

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

Agent 当前接受规则包 Schema 2/3/4/5；Schema 5 要求每条规则包含可空的 `evaluation_gate_json`，旧包不接受该字段。规则包版本不等于几何通信 v2。当前外部链路要求会话 bundle 2.14.0 和 `backend=occt`；逐面外观规则还要求 G 能力声明 `requires_annotations: ["appearance"]`，仅版本匹配不足以证明可执行。受审 `USES_OPERAND` 的 `minimum_schema_bundle_version` 和 `measurement_context` 分别核对实际 bundle 与该 G 的 context schema；缺失能力输出 unsupported，不回退到另一测量位置。方向、成型范围等运行上下文仍来自用户确认结果。BOSS 外根与孔底通过同一公开 G 的独立测量上下文分别判定，未知或不适用不转换为零。EXE、DLL 和 Schema 必须来自匹配的安装产物；正式规则身份及 `ontology_version` 的命名边界见[规则契约第 8、9 节](dfm-rule-catalog-database-design.md#8-发布物同步与运行绑定)。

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

使用已配置好的 `session-v2` 构建目录时，在 OCCT Worker 仓库根目录的 Visual Studio 开发者 PowerShell 中执行。首次配置按 Worker 仓库的构建说明完成。

```powershell
$build = '.\out\build\session-v2'
$install = '.\out\install\hermes-subprocess'
cmake --build $build --config Release --target dfm-geometry dfm_geometry_tests
if ($LASTEXITCODE) { throw 'Worker build failed' }
ctest --test-dir $build -C Release --output-on-failure
if ($LASTEXITCODE) { throw 'Worker tests failed' }
cmake --install $build --config Release
if ($LASTEXITCODE) { throw 'Worker install failed' }
python .\scripts\format-json-contracts.py --export-capabilities "$install\bin\dfm-geometry.exe" --output "$install\share\dfm-geometry\schemas\geometry_capability_v1.json"
if ($LASTEXITCODE) { throw 'Capability export failed' }
```

安装前退出使用旧包的后台，备份原安装目录。发布到 Hermes 时，将 `bin` 内的 EXE 和 DLL 放入 `dfm-geometry-exe/windows-x64/`，完整保留 `share/` 下的 Schema 和许可证。用已安装的 EXE 导出能力清单，避免沿用其他构建的指纹。逐文件核对两个目录，并按第 1 节验证实际加载的 EXE。

### 3.3 Hermes 启动

```powershell
python .\hermes serve --host 127.0.0.1 --port 9120
npm run dev --workspace apps/desktop
```

### 3.4 已有 Windows 环境升级

1. 在实际运行的 Hermes checkout 保存本地改动，再同步团队 `dfm-hermes-agent` 分支。完整保留 `dfm-geometry-exe/windows-x64` 内的 EXE、DLL、Schema 和许可证；本轮不要求重新编译 Worker，也未新增 Python/npm 依赖。
2. 核对启动器、IDE、`HERMES_DESKTOP_HERMES_ROOT` 或桌面的远程后端地址是否仍指旧 checkout/服务；同一 `HERMES_HOME` 下核对 `dfm.geometry.executable` 和 `dfm.ontology.endpoint`。显式旧 EXE 路径会优先于新随包程序。
3. 确认该档案中的分析和编辑已结束，包括等待人工输入的任务。正常关闭旧桌面和后台，冷备配置、规则缓存、聊天、工程、报告和原完整运行包。按原部署方式更新后台和桌面。仅替换 Worker 运行包时无需构建桌面。单独关闭桌面不会替换独立后台。
4. 使用后台的同一 Python、同一 profile 执行 `python .\hermes dfm doctor --json`，核对实际 EXE、本页所列配套版本、所需 G 和 `html_report.ready`。仅缺少已有依赖时按第 2 节补齐，不要清空已有环境。
5. 按下方步骤核对规则。`dfm_project` 的 `sync_ontology` 和 `ontology_status` 是后台工具操作。配置规则源后，本地缺少有效归档时会下载，随后默认每 300 秒检查一次。固定档案继续使用固定版本。
6. 用新项目/新 Run 做一次 STEP 上传、分组确认、分析及 HTML 报告验收。已有 Run 固定原规则快照；跨 Worker 构建恢复旧会话会明确报 `geometry_recovery_dependency_changed`，不能承诺旧任务原地续跑。保留旧 profile/程序用于查阅，勿删除历史数据。

新注塑报告需要风险分类。团队规则源为 `http://10.50.84.176:18000`，已验证的 `RS_INJECTION_MOLDING_BASE@V1.0.16` 摘要为 `9931848e46de69c42fd8a0b0599234f196d0f47b37cd678adaee431bf6011b01`。仓库不预设团队地址或固定版本。

**同事使用须知**

- 同一后台、同一档案默认一次只能运行一个分析。几何测量默认不限时，大件可能需要很久。第二个工程被拒时，可点「查看并取消分析」回到占用名额的工程。
- 测量时在工作台点「取消本次分析」并确认。等到「已取消」后再发起分析，本次没有报告。Stop 中的「仅停止对话」会保留后台测量。
- 新建注塑分析默认使用新报告。已有分析保留原报告，压铸流程不变。个别类别的 AI 解读可能显示「未生成」。配套 Worker 无法测量的项目仍归入「平台暂不支持」，例如 V1.0.16 的两项倒扣检查。

**规则升级**

1. 在实际后台所在电脑，使用同一安装和档案运行 `hermes dfm upgrade-rules --check`。核对路径、规则源、模式、安装和发布版本及摘要、报告开关和来源、未完成分析、Playwright 与 Chromium。即使 doctor 总体通过，也要看 `html_report.ready`。旧版配置工具可能写过 `dfm.report.enabled: false`，升级会保留它。要用默认值，请在停服后仅删除该显式设置。
2. 固定旧包缺少报告分类时，保留输入和已确认参数，暂停识别。需要更新时，完成其他分析和编辑，关闭本档案桌面与后台，执行 `hermes dfm upgrade-rules`。只登记输入、尚未创建运行的工程无需删除。检查通过后确认一次，固定值可直接跨版本升级至 176 同工艺、规则系列和作用域的最新正式版。后续版本主动检查即可。备份位于档案的 `backups/dfm-rules-*`。
3. 跟随最新的档案保持跟随。若仍显示旧包，先检查网络、规则源和同步状态，必要时停服运行同一命令进行同步。无规则源或自定义源时请联系管理员确认，不自动更换来源。
4. 从原入口重启，再用 `--check` 和后台 `ontology_status` 对照实际安装身份、摘要与报告条件，回原工程发送「继续分析」。暂不更新或升级失败时保留输入，不自动切回旧报告。急用时可停服后将 `dfm.report.enabled` 临时设为 `false`，按原入口重启。升级完成后删除临时设置并重启，保留原有用户配置。

Windows 安装版若没有 `hermes` 命令，用原启动器的 Python。标准安装检查示例如下，执行升级时去掉 `--check`。

```powershell
& "$env:LOCALAPPDATA\hermes\hermes-agent\venv\Scripts\python.exe" -m hermes_cli.main dfm upgrade-rules --check
```

自定义安装或开发环境请替换为实际后台的 Python，使用原工作目录和 `HERMES_HOME`。使用命名档案时在 `dfm` 前加 `--profile 档案名`。先核对检查结果的档案路径，路径不符时不要执行升级。

未升级的客户端保留原配套版本。早期仅支持 V14 的客户端会拒收包含新增受审 qualifier 的 V15 包。只需回退新报告时，在空闲状态将 `dfm.report.enabled` 设为 `false`，受控重载后新建分析验证。整套回退使用该机升级前已验证的 Hermes、完整 Worker、固定规则及配置，保护新增聊天、工程与报告，不用旧档案覆盖新数据。

## 4. DFM 配置

2026-12-08：Desktop 的 DFM JSON 制品读取不再套用通用文本预览的 64 MiB 上限，适用于三维清单、显示网格及拓扑映射。路径、敏感文件和 `.json` 类型校验保留；STEP 附件上传、文本预览和图片读取限额沿用原设置。更新后重启 Desktop 主进程生效，后台和正在运行的分析无需为此重启。后续再优化清单重复字段、分组按需加载及大型制品解析。

特征与出模审核的 GET `/api/dfm/projects/{project_id}/discovery/review` 默认等待时间为 120 秒，覆盖初次加载、刷新和编辑前读取。普通 API 仍为 15 秒；调用方显式指定的超时优先，保存和几何运算预算不变。`6_steel.stp` 的当前审核响应约 38.9 MB，实测首次响应约 18.5 秒，原 15 秒等待会中断正常请求。该调整仅修复等待预算；大型清单复制、组装和序列化的性能优化后续处理。

审核提交时显示等待进度条、提交组数和已等待秒数；进度条不表示完成百分比。恢复几何会话、重放识别结果、保存审核与更新三维数据可能耗时较长，可在后端终端或 `HERMES_HOME/logs/agent.log` 查找 `DFM review confirm`、`DFM review save` 和 `DFM geometry recovery`。日志包含项目 ID、阶段、耗时、失败码；几何任务另有阶段及心跳日志。`stage=completed` 表示服务端已组装返回结果，界面收到成功响应后才显示提交成功。失败后停止“提交中”，保留错误和选择项，后台刷新状态供用户核对；断开的会话不会在失败清理时再自动重放一次。

模型加载、会话恢复和同步 Worker 请求执行期间，会话受活动保护，不参与空闲、容量和内存回收；结束或失败后释放保护。该修复需重启 Hermes 后台，界面进度提示需更新并重启 Desktop。此改动不改变现有保存接口为后台任务；不主动重试用户的确认操作。

若返回 `review_save_failed`，表示项目仍有未成功保存的审核操作；其 `reason` 可能来自上次失败，不表示本次已再次调用 Worker。审核页面会从当前分组映射出未保存项，提供“重试未保存的组”按钮。确认重试允许包含其他分组，但必须覆盖全部尚未保存的失败对象；前一批已经成功确认的对象无需重复确认。新增分组再次保存失败时更新失败范围，下一次只需重试剩余项。只有失败对象实际确认并持久化后才解除分析／报告限制，刷新或重启不会清除失败记录。几何编辑、删除失败仍须重试原操作。

正常单轮识别以发现快照为主成型输入，省去固定合并。需要合并独立分支时仍使用 Worker 已声明的可选任务模式，对 `snapshots.merge` 发送顶层 `as_job: true`，等待过程中查询任务、续租并打印阶段、实际工作计数及耗时；恢复日志只记录成功的最终快照。重放合并时也使用任务模式。Worker 须同时具备真实工作进度记录、关系索引查重和正确错误传播的修复，不能只更新 Hermes。`snapshot_conflict: geometry_operation_timeout: ...` 属于旧版错误包装，实际是超时，不应反复按语义冲突重试。Hermes 的任务等待与 Worker 的“无进展／总时限”是不同预算；提高前者不会修复 Worker 的无进展误判。2026-12-10 起改用下文独立的 `request_timeout_seconds` 与 `job_timeout_seconds`，原 `timeout_seconds` 作为旧配置读取。此改动仅涉及 Python 后台和 Worker 运行包，Desktop 无需为此再次构建。

2026-12-08 修复构建已同步到 `dfm-geometry-exe/windows-x64`；引擎仍显示开发版本 `3.4.2`，用构建指纹前缀 `63ec7f0d75eb` 区分之前的 `61992abb3bcd`。启动时应重启 Python 后台以加载任务模式的客户端代码。旧构建快照按现有恢复约束处理：仅有自动识别及主方向的项目可通过审核准备重新生成；保存了人工几何修订的项目不可直接清除恢复记录。`6_steel.stp` 独立验证识别全流程约 357 秒、合并约 23 秒。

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
    request_timeout_seconds: 120
    job_timeout_seconds: 3600
    measurement_timeout_seconds: null
    batch_max_requests: 64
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

### 大模型计算的预算与进度（2026-12-10）

`request_timeout_seconds` 限制单次 RPC 收发等待，`job_timeout_seconds` 用于模型打开、识别、修订和合并等后台任务。指标计算和建场默认不限时，等待期间持续通知进度、续租，用户仍可取消。状态查询和续租暂时超时会重试，进程崩溃、会话断开及真实计算错误会直接上报。

`dfm.geometry.measurement_timeout_seconds` 可单独设为正整数秒数，缺省或 `null` 时不限时。Hermes 累计同一次分析各批几何测量的用时，等待人工确认、规则判定和报告生成不计入。达到总时限即取消当前作业，本次分析失败并说明最后进度，不交付部分测量结果。`dfm.runtime.timeout_seconds` 不控制测量时限。

旧配置 `geometry.timeout_seconds` 仅在没有明确 `job_timeout_seconds` 时作为其他 Job 的预算读取；新配置使用上面的独立字段。900 秒快照租约会续租，与计算耗时无关。该策略需要同时更新 Hermes Python 代码与 Worker 运行包，并重启 Hermes；本次不新增 Desktop 源码改动。

`batch_max_requests` 是每批唯一 G 请求的软预算，默认 64。相同快照、构建、Feature 和规范化 context 的就绪 G 保持同组；不可拆分组超过预算时整组提交，不截断结果。同一任务继续复用 Worker 进程、模型和基础场。显式外部薄钢 G 排在普通指标后，最后一批才触发自动阶段收尾；阶段扫描仍使用 Worker 缓存。

进度追加到 `runs/<run_id>/events.jsonl`，最新值原子写入同目录的小文件 `progress.json`，不为每次刷新提交整份项目清单。任务状态查询覆盖读取该进度；进入新计划、完成或失败后，旧进度不得覆盖业务状态。结果、审核和任务生命周期仍提交恢复日志。冷启动仍需加载项目一次，业务结果提交仍有清单处理成本。

后端日志先查 `DFM plan compilation`，再查 `DFM metric batch`、`DFM geometry job`。前者记录 Agent 编译计划的起止与耗时；后两者记录批次规模、阶段、Feature ID、G ID、工作计数和耗时。尚未出现批次提交时，应先排查 Agent 计划准备，不能直接判断为 OCCT 计算慢。超时错误的 `details.progress` 保留最后的计算位置。`geometrics.model_scan` 表示整模预计算，`geometrics.compute.group` 表示共享计算组，`hole_core.measure` 表示孔／槽计算。阶段百分比不是整轮分析的完成百分比。

实例级补充条件按相同 Factor 组合复用规则模板，每个主特征只展开一次；参考操作数仍从完整特征清单中解析，保留审核排除、跨特征引用、方向与缺失项判断。模板缓存只在本次计划编译中有效，更新答案或规则包后重新构建。本机项目的 583 个实例原来会触发 584 次全模型展开，合计生成约 157 万条中间绑定；优化后编译 5 份模板，约 1.1 秒得到 2808 条最终绑定，与原逻辑的完整计划对比一致。该时间只覆盖规则与特征绑定，不包含项目加载、计划片段生成、持久化及 OCCT 运算。复现记录见 `D:/workspace/Mold/work/dfm-slow-metrics-20261210/planning-optimized.json`。此项修改只需重启 Hermes 后台，Desktop 和 Worker 无需重新编译。

更新运行包时核对真实构建指纹；相同 `3.4.2` 版本号不能证明二进制一致。旧项目快照和计划固定旧构建，升级不清除人工修订或绕过恢复校验；必要时保留旧项目，新建分析并重新确认、生成新计划。此轮改动需要重启 Hermes 后台，Desktop 源码不变，无需重新构建。

### 大项目的状态读写与规则评估（2026-12-14）

进度、运行状态和业务结果分别更新。`progress.json` 保存最新进度；`ManifestStore.update_run` 只复制并提交选定 Run 的增量，保持同一项目事务锁、修订检查和恢复日志。执行循环通过 `load_execution_context` 读取输入、当前特征和审核保存屏障；最终封存与报告仍读取完整项目，保留快照、观察记录及制品。检查点使用紧凑 JSON，内容结构和原子写入顺序不变。

规则匹配缓存在单次 `EvaluationEngine.evaluate` 调用内：同一计划片段、绑定与操作数的匹配结果可复用。调用结束或异常退出立即清理；线程之间隔离。新测量、审核或计划进入下一次评估时重新匹配，不跨调用复用风险判定。共享聚合操作数仍读取完整序列，缺失覆盖的 `unavailable` 片段仍产生无法判定结果。

本机约 244 MB 项目中，Run 更新从约 19 秒降至中位数 0.406 秒，执行数据读取从 3.14 秒降至 0.532 秒。对冻结的 8,044 条实际测量、2,808 条规则绑定复算，7,211 条判定和全部溯源数据逐项一致，评估从 62.08 秒降至 17.31 秒。这些是分项性能数据，不是完整分析耗时。记录位于 `D:/workspace/Mold/work/dfm-full-e2e-20261214` 的 `run-transaction-benchmark.json`、`execution-view-benchmark.json` 和 `evaluation-scope-benchmark.json`。运行中的 Hermes 后台需重启以加载 Python 修改；Desktop 无需重新构建。

`hole_core.finalize` 是最后一批指标中的自动孔槽收尾，仍属于 Worker 几何计算。该阶段遍历孔槽实例，复用当前进程可用的孔芯计算缓存；Worker 重启后，持久化的测量 JSON 会保留，进程内的孔芯缓存需要重建，收尾可能再次计算相关孔槽。当前自动收尾只提供阶段级进度，界面上的 0% 不能用于估算剩余时间。排查时同时检查 Worker 心跳、任务预算及最终 `diagnostics.hole_core` 中的实例数和缓存复用数，避免将这段耗时归入 HTML 渲染。

### 批量证据图与离线网页（2026-12-14）

`hermes-field-evidence-v11` 在同一场景中共享候选相机，各问题仍独立检查可读性并生成独立图片，不满足条件时使用局部相机。图片按相机分组，以两条渲染线程执行；最多缓存 8 份网格投影，每份仅保留有限的中性图层和图集，相机组完成后释放大图集。大网格按像素网格对齐后裁剪图集，最多产生半个显示像素的平移；测量数值、世界坐标和三角形引用不变。图集过大时回退普通绘制，不截断图片或几何。日志 `DFM evidence plan/rendered` 提供实际图片总数及完成数。

一次实际相机组中，原绘制约 4.3～4.8 秒/张，图集首次约 3.2 秒，后续约 0.59～0.60 秒/张。大模型测试需要完整生成 2,562 张证据图，图片数量不设截断上限。连通分析仅查询失败单元引用的三角形，保留完整的快照及拓扑校验。

HTML 使用独立的展示投影，Worker 请求/返回契约不变：

- 风险三角形按快照、图元和连续编号范围无损编码，选中问题时还原精确集合；完整采样 ID、单元与源几何证据仍保留在项目文件中。
- 标量预览预计算每个三角形的最小有限样本值，与原网页语义一致；相同资源共享存储，浏览器按需建立并缓存至多 16 份颜色映射。
- 溯源面板保留判定数值、规则、区域、采样数量与原始证据 SHA-256，不把大量重复采样 ID 嵌入网页。
- 超过 200 张证据图时，HTML 嵌入最长边 960 像素、质量 90 的 WebP 预览，原始高清 PNG 不改写。图片并行编码，图库复用页面已有图片，保持离线单文件可打开。

实测 2,562 个证据区域的 932,609 个三角形引用全部还原一致，网页几何投影约从 945 MB 降至 4.4 MB；5,836 份标量文件约 2 GB，去重后的网页数值资源约 21.8 MB。原始 `geometric_results.json` 校验和不变。复现数据为 `D:/workspace/Mold/work/dfm-full-e2e-20261214/compact-report-input-audit.json`；这是展示投影的体积核对，不代表算法覆盖完整。

模板使用 `StringIO` 累积页面，避免数千页报告反复复制整个 HTML 字符串。冻结的大模型输入生成完整网页约 63.9 秒；小模型与原拼接方式逐字节一致。该分项包含资源读取和图片编码，不包含编辑器布局提取及最终打包，记录见同目录 `buffered-writer-benchmark.json`。

编辑器布局按每批最多 80 页交给 Chromium，完成后还原全局页码、元素 ID 和文本绑定，不减少报告页数。原整页提取在 6,218 页报告上出现 `Page.set_content: TargetClosedError`；分批版本已提取全部页面。外围时限按批数覆盖每批浏览器等待预算。布局错误的 Chromium 原始信息通过 Run 的 `error.details` 返回，不再统一误报为缺少 Playwright。

网页三维相机的近、远裁剪距离随模型尺寸设置，覆盖整个模型和允许的缩放范围。固定 `far=1000` 会把跨度约 1,514 mm 的测试模型裁掉，出现画布存在但模型空白；回归用大、小尺寸实体实际读取 WebGL 绘制像素，不能只检查 Canvas 或高亮对象是否存在。

### 识别耗时与审核超时（2026-12-15）

`6_steel.stp` 在实际 Desktop 使用中的日志不能用前一天含恢复的测试计时替代。本次项目 `dfm_7e87f2a08ed24b6a` 的模型打开约 38 秒、结构识别 568 秒、外观及成型分析 149.9 秒、快照合并 39.1 秒，几项合计约 13.25 分钟，尚不包含 Agent 准备、项目保存、数据传输及界面呈现。不能承诺完整识别在十分钟内结束。

确认期间同时出现项目提交耗时 28～79 秒、事件循环停顿最高约 28.8 秒，以及并发请求使用旧快照导致的 `geometry_edit_conflict`。Desktop 的确认请求本身已使用审核操作预算；日志中的 15 秒错误还可能来自审核读取、文件树等普通请求，不应只扩大所有请求时限。

修复措施：

- 审核 HTTP 路由在同步工作线程内构建 `JSONResponse`，避免 FastAPI 在主事件循环中再次遍历数十 MB 的返回字典，保留原接口字段和错误码。
- 普通项目事务只序列化变化字段，并沿用原恢复日志与原子检查点。转换函数仍收到独立副本；未变更的 CAD 历史仅在内部共享。审核上下文和保存屏障使用受保护的只读投影，返回结果仍隔离。
- 同一项目的编辑先后执行；完全相同的在途请求共享一次结果，不重复调用 Worker。完成或失败后立即移除在途记录，重试仍重新校验当前状态，不缓存历史判定。不同项目保持独立。
- Viewer JSON 使用紧凑编码，内容不变。识别日志增加 `DFM discovery step`，分别记录 `model_session`、`structure_discovery`、`forming_discovery`、`snapshot_merge`、`adopt_snapshot`、`project_features`、`validate_artifacts` 的开始、结束和独立耗时；这些是调用阶段用时，仍可能包含排队及传输。

实际项目的隔离副本中，单次小更新约从 13.58 秒降至 3.32 秒，审核读取约从 4.28 秒降至 2.43 秒，返回和无关数据逐项一致。使用同一份约 40 MB 审核数据隔离测试 HTTP 编码，健康检查最大延迟从约 2.02 秒降至 0.15 秒。通过正式审核路由重试 9,904 个已确认组，约 8.84 秒返回，健康检查最大约 0.42 秒，无重复几何求解。该重试案例不代表首次确认耗时；首次确认仍可能涉及 Worker 语义同步和几何重建。

复现记录位于 `D:/workspace/Mold/work/dfm-review-20261215`，包括 `benchmark.json`、`http-benchmark.json`、`large-confirmation-verification.json` 和原生审核回归日志。测试只改动副本，未清理、提交或重置用户项目。该批修复只涉及 Python 后端；后续 Desktop 修改及部署要求见下一节。本机 Desktop 连接 `http://127.0.0.1:9120`，仅关闭窗口不会重启这个独立服务。

### 无变化保存与计算批次开销（2026-12-15）

Desktop 编辑器显示“未修改”或“已修改，尚未保存”。未改选面的特征、未改值和选面的属性、未改方向和范围的方案，点击完成时直接结束编辑，不提交几何修改。轴线平移只调整本地显示位置。实际修改后的结构实例复用 Worker 已有的 `diagnostics.revision_source=user_confirmed`，特征卡片显示“人工修改”；确认标记与修改标记分开，不另加公共契约字段。

后端独立比较当前内容，不接受客户端标记作为免校验依据。面引用比较包含模型、拓扑和实体身份，忽略列表顺序；方向先归一化。未变化的已确认方案、属性编辑和已确认输入不新建快照／事实，不使原计划和结果失效；真正的修订继续走原提交、恢复日志和依赖失效流程。

首次接受候选仍须记录确认。默认结构、属性及完整成型方案只写 Hermes 审核记录，不调用 Worker 修订，不新建几何快照或重建 Viewer。Desktop 请求 `compact: true`，接收 `review_update` 状态增量并复用原选面和网格。实际属性、选面、方向或机构修改继续发送差异字段；未知字段、重复 ID 和过期几何编辑仍拒绝。

计算时由计划片段固定已采纳的方案／外观标注 ID，通过 `geometrics.compute.review_approvals` 传入 Worker 的私有计算视图。Worker 必须公布 `review_approvals: true`，否则提示升级，不退回耗时的确认修订。更新此功能需要重新编译并安装 Worker、重启 DFM 后台、重新构建启动 Desktop。旧计划固定旧能力指纹，需要重新生成计划；已保存的识别结果与实际几何修订继续保留。

批量确认若因排队使用旧快照，后端可核对所选组的内容指纹和创建历史后安全接续；另一请求已接受的相同结果无需重复接受。修改过的组、新建组、修改后恢复原值的组仍要求刷新确认。同一快照和组列表的并发确认合并执行，安全接续返回 `review_rebased: true`，Desktop 显示同步提示。单独的旧快照接续修复不改变 Worker；本节新的默认确认计算视图则需要安装新版 Worker。验收需覆盖“无变化的旧快照确认成功”和“实际修改仍返回 409”，不能移除快照校验。

技术指标慢点也须分层定位。本机一个复杂槽的已保存诊断中，截面曲线距离累计约 100.7 秒、材料内外判断约 108.7 秒，横截面构造本身约 3.1 秒；主要开销不只是加载 STEP。槽宽、高、底厚的 `calculation_reused` 已证明后两项复用首次几何计算。后续算法优化应优先考虑候选边对空间筛选与材料查询，保持见证点验证和覆盖不足状态，不能用截断数据代替优化。

Agent 已将计划的 Feature/G 绑定校验改为索引查询，保留精确 context 比较。同一份 3,859 片段、2,808 绑定的计划，构造校验的剖析用时约从 2.65 秒降至 0.50 秒；这是局部测试，不代表整轮计算时间。指标和判定 JSON 改为紧凑编码，减少 Python 格式化和文件体积，仍保留原子替换、SHA256、缓存预算及最终完整性校验。批次发布的审核屏障读取小投影。

日志 `DFM batch` 增加 `prior_findings_ready`、`rule_evaluation_ready`、`viewer_ready`、`batch_published` 的耗时。前三项从该批结果刷新开始累计，最后一项为发布阶段独立计时，不能直接相加。结合 `DFM geometry job` 判断几何求解、规则评估、三维生成和持久化各自用时。

本批修改涉及 Python 和 Desktop 源码，Worker EXE 不变。Python 修改须重启实际 DFM 后端；Desktop 开发模式由 Vite 更新，使用 dist 时运行 `npm run build --workspace apps/desktop` 后重新打开窗口。本次已执行构建。正在进行的分析保持运行，完成后再重启后端，不通过中断任务加载这些修改。专项测试及隔离剖析记录位于 `D:/workspace/Mold/work/dfm-noop-20261215`。

### 真实模型闭环验证（2026-12-14）

本机通过真实 DFMService、Worker、规则评估及 HTML 生成器验证 `6_steel.stp`，复用原项目已确认的方向、材料等输入；没有模拟几何数值。测试产物独立于用户原项目。

| 项目 | 验证结果 |
| --- | --- |
| 模型 | 45,548,280 字节，7,819 个面，21,187 条边，1 个实体 |
| 规则 | `RS_INJECTION_MOLDING_BASE@V1.0.15`，哈希 `cf883da1bc797e7dcc95e714d36a2d424dca71500351bb0444c79ab722709db2` |
| 识别及计算 | 2,057 个特征实例；2,809 个就绪计划片段完成；10,589 条指标返回，其中 9,898 条 `ok` |
| 风险及报告 | 8,168 条判定，6,229 条未通过；合并后 6,215 条问题，含 8 处薄钢区域；2,562 张原始证据图，6,218 页报告 |
| 尚未覆盖 | 1,050 个计划片段标为 `unavailable`，1,092 条判定无法确定，`analysis_coverage.status=partial`；完成报告不代表全部算法已覆盖或所有检查通过 |
| 浏览器 | Chromium 实际打开独立网页及编辑器；页数、摘要统计、模型像素、薄钢高亮、WebP 证据及离线源哈希校验通过，无脚本异常 |
| 小模型回归 | `gap.stp` 仍有 2 处物理薄钢区域，51 条未通过判定合并成 47 条展示问题；三维与 50 页报告可打开 |

当时的 Worker 构建与 `out/install/hermes-subprocess/bin/dfm-geometry.exe` 一致，版本 `3.4.2`、bundle `2.13.0`、构建指纹 `3ce4d022cd1c1ac0ce15b690afe5ecfecf7f289dcc100b5367b8c6a9509d1c83`。本机配置已经指向该安装目录，重启 Hermes 后台加载 Python 修改及新进程；Desktop 无源码改动，不需要重新构建。

验证目录：`D:/workspace/Mold/work/dfm-full-e2e-20261214`。大模型报告位于 `workspace/projects/dfm_583e3116ef474299/runs/run_a0877e737ede4ea1/artifacts/report.html`，普通网页为同目录 `report-standalone.html`；完整结果与浏览器记录见 `large-report-verification.json`。原始指标 SHA-256 始终为 `d13f7019d0fbf215e7d62d3b109f5057a6ef8954774af8ddcd133a92a86bd072`。

本次调试包含任务恢复及报告重生成，保留相应审计文件，不作为一次连续执行的整轮耗时基准。恢复产生两份模型扫描，二者的 `model_import_count` 均为 1；健康会话内继续复用模型。报告生成专项回归 27 项、证据图专项 32 项通过；Native 材料分类及孔槽集成回归 56 项、5,953 个断言通过。几何定位与规则检出结果仍需样件工程评审，浏览器验收不代替精度验收。

2026-12-10 曾以原失败项目做只读计划核对：2849 个就绪 G 请求完整分配到 48 批，自动阶段收尾一次，无遗漏或重复分配。约 239 MB 清单的热缓存任务摘要读取中位数约 0.14 ms，隔离进度文件约 400 字节，100 次进度写入的中位数约 11.20 ms。该历史记录只验证调度和进度开销。实测数据在本机 `D:/workspace/Mold/work/dfm-metric-performance-20261210/large-project-audit.json`；当时运行包的 EXE 哈希、真实能力指纹和 stdio 握手核对记录见同目录的 `runtime-verification.json`。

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

2026-12-07 薄钢报告及不等高侧壁修复已同步：开发构建、`out/install/hermes-subprocess` 与 Hermes 随仓目录均为指纹 `ed75bbd1ed538e12fa50fc8a29ebb42595b3549373d00546f2b20970884fcf2b`，版本仍为 3.4.2 / 2.13.0。完整运行包的 59 个文件逐一核对哈希，包含九类特征和六个正式薄钢 G。当时配置的 `dfm-geometry-exe/windows-x64/dfm-geometry.exe` 路径无需改变，重启 Hermes 后台及 Desktop 即可加载修复。旧项目应重新识别、确认并生成计划，不能静默恢复旧构建的审查快照。具体身份和验收见[薄钢核对](dfm-thin-steel-rule-alignment.md)。

> 2026-12-11 一般孔运行包已迁入：合并后的完整 59 文件已同步到 `dfm-geometry-exe/windows-x64`，保留正式孔芯五项及共享底厚兼容，增加一般孔指标。Worker 3.4.2 / bundle 2.13.0，构建指纹前缀 `7ea2f3228e14`。194 项消费端／真实联调与 22 项会话契约通过；随仓路径另复测 12 项通过（已计入前述覆盖范围）。身份、底厚模式、备份及重启说明见[一般孔指标接入](dfm-geometric-session-contract.md#一般孔指标按加强筋通用链路接入2026-12-11)。本次未强制重启现有后台。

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
