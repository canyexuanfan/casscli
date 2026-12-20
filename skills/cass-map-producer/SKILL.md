---
name: cass-map-producer
description: Orchestrate the installed casscli pipeline to inspect CASS readiness, extract candidate map features from a 3D model, route them through wall-plane/topology QA and approval gates, and draw a rule-driven CASS 10.1 terrain-map DWG. Use when an Agent must produce, review, or verify a CASS map or map feature file through CLI commands rather than by clicking CASS/AutoCAD. Do not use this for unrelated CAD editing.
---

# CASS Map Producer

本 Skill 是 **Agent 编排层**：只调用 `casscli` 和已定义的绘图/提取规则 profile，不实现几何算法，不硬编码要素代码、图层、标签或本机路径。

## 输入

开始前向调用者收集或确认：

- `MODEL`：模型路径。Production_3 目录/`Data` 目录用于 `map dom`；CASS3D ContextCapture 使用 `metadata.xml` 作为原生模型路径。
- `WORKDIR`：候选文件、QA 图和最终 DWG 的输出目录；使用新的或空的目录。
- `RULES`：CASS 绘图规则 profile JSON（生产默认用 `cassmap/profiles/drawing_production_3d_v1.json`，它不写 `房屋1/道路1` 这类合成标签，只写真实属性和几何；`drawing_cass10.1.json` 带合成标签，用于 QA/调试；`cass10.1.json` 保留为绘图+提取的兼容组合 profile）。生产任务应使用经确认的生产 profile。
- `EXTRACTION`：提取参数 profile JSON（默认可用 `cassmap/profiles/extraction_cass10.1.json`）；只控制 DOM/检测阈值，不参与 CASS 编码/图层/标签映射。
- 可选的 `AOI`、`RESOLUTION`、`EXTRACT_KINDS`、`MODEL_MODE`（`production3` 或 `cass3d`）。
- `SESSION_MODE`：`desktop`（默认，当前交互桌面后台 CASS）或 `isolated`（专用隐藏 desktop 的 CASS；用户当前桌面不可见输入窗口，但仍是 GUI 进程）。

不得把样例坐标、样例模型路径或本机项目路径当成通用输入。

## 环境预检

1. 运行：

   ```text
   casscli doctor
   ```

   只读确认离线与运行环境：`offline.oda.exists`、`live.cass_home_exists`、AutoCAD 候选路径、运行时目录。`live.cass_home_exists=false` 或缺少必要依赖时停止并报告，不要继续生成或写图。

2. 需要实际操作 CASS 时，先运行：

   ```text
   casscli session ensure --mode SESSION_MODE
   casscli live-doctor
   casscli status
   ```

   `session ensure` 返回 `ok=true` 且会话可用（窗口存在、AutoLISP 桥接可响应）才继续；`session ensure` 负责复用或拉起后台 CASS。选择 `isolated` 后，本 Skill 后续的所有 `casscli` 命令必须使用同一个 `CADCLI_RUNTIME`，CLI 会从保存的 desktop 状态自动回到隐藏桌面；不要手动切换 Windows 桌面。结束时用 `casscli session stop --force` 清理隔离状态。

3. 校验绘图规则与提取参数：

   ```text
   casscli map rules validate --file RULES --check-cass
   casscli map rules validate-extraction --file EXTRACTION
   ```

   规则中有未映射类、未知要素代码或无法解析的标签模板时停止，不要自行补代码；提取 profile 不合法时停止，不要用坐标或置信度硬编码替代。生产 `drawing_production_3d_v1` 是不带合成标签的规则 profile，`label_count` 为 0 是预期值；`drawing_cass10.1` 带合成标签，只用于 QA/调试。

## 模型与候选要素

### 离线模型 DOM / 候选提取

`map dom` 当前从 Production_3 的 OBJ/MTL/纹理网格生成地理参考 DOM/DSM：

```text
casscli map dom --model MODEL --out WORKDIR/dom --resolution RESOLUTION
casscli map extract --dom WORKDIR/dom --out WORKDIR/features.candidates.json --rules RULES --extraction EXTRACTION --kinds EXTRACT_KINDS
```

默认建议从 `RESOLUTION=0.05` 开始；资源受限时可由调用者显式指定。`map dom` 和 `map extract` 生成的 manifest、候选要素和 QA 图必须保留在 `WORKDIR`。

### CASS3D 原生模型（需要时）

若模型是 CASS3D 的 `metadata.xml`，先安装可选依赖组 `cass3d`（`python -m pip install -e ".[cass3d]"`），再执行：

```text
casscli cass3d start --timeout 180
casscli cass3d open --path MODEL --wait 20
casscli cass3d status
```

`cass3d` 只驱动本机已安装并正常启动的 CASS3D；若 `status` 报错或 `ok=false`，停止并报告，不要尝试绕过版本或环境校验。需要原生 DSM 时再运行 `casscli map native-dsm --dom WORKDIR/dom --out WORKDIR/native-dsm --model MODEL`；原生 DOM 不是本 Skill 的必要前置。

## 候选、QA 与批准 gate

`features.candidates.json` 不是最终成果，尤其不能把未经确认的房屋轮廓、道路中心线或井盖候选项直接写入最终图。

1. 检查候选统计、置信度/证据字段和 QA 叠加图；如果 `map extract` 没有生成可检查的 overlay，先停止，要求上游 CLI 补齐。
2. 检查房屋外墙、道路拓扑和井盖裁片；低置信度、未通过几何 QA 或处于人工复核范围的要素必须进入人工确认流程。
3. 只有通过 QA 并经调用者确认的要素才可形成 `WORKDIR/features.approved.json`。不得由 Agent 自行把候选文件复制为批准文件，也不得把候选置信度当成生产验收。
4. 对于当前尚未达到生产精度的提取器，默认在候选 gate 停止，向调用者报告未通过项；只有已通过校准的 profile/模型和显式确认的批准文件才进入写图。

### 房屋墙线/多环 QA gate

对 `features` 中每个 `class=building` 的要素，写图前必须检查并拒绝以下情况：

- `attributes.wall_plane.status` 不是 `ok`；其中 `ok_with_fallback`、非空 `fallback_edges` 或非空 `fallback_holes` 都视为墙线未闭环，不能直接批准。
- 多边形存在非相邻、小于约 1 m 的近重复顶点或针状狭缝；这可能是单环轮廓把内圈折进外圈的拓扑伪影，不能当成真实墙缝。
- 建筑存在院落/内圈，但候选几何只有单环、没有明确的 holes/多环结构；此时必须保留候选并等待多环拓扑或人工复核。
- `geometry.holes` 存在时，`attributes.wall_plane.hole_count` 必须与实际 holes 数一致，hole 环必须参与墙线拟合且没有退回原轮廓的 `fallback_holes`；否则不能批准。
- 墙面拟合的 `length_m`、`area_m2`、`height_m`、`triangles` 明显不足，或相邻墙没有按规则完成垂直锁定。
- 道路和井盖的 `features` 检查仍按原有置信度和上下文规则执行。

Skill 不实现这些几何判断，只读取 CLI 输出的 `wall_plane`、`fallback_edges` 和几何字段做批准/拒绝决策。遇到上述任一情况，报告具体 building id、边号和原因，不生成最终 DWG。

## 规则规划与实际写图

先做无副作用的规则规划：

```text
casscli map draw --features WORKDIR/features.approved.json --rules RULES --dry-run
```

检查 `feature_count`、`label_count`、`draw_item_count`、`hole_count`、`classes`、计划中的 `feature_code`、`layer`、几何类型和标签；带内院 hole 的房屋应体现为同一要素的多个闭合绘制项。出现未知规则、未批准的类或不一致时停止。

确认后实际写入当前 CASS 图纸并保存到新文件：

```text
casscli map draw --features WORKDIR/features.approved.json --rules RULES --save WORKDIR/map.dwg
```

禁止覆盖源模型、源 DOM 或已有成果文件；如果目标 DWG 已存在，先停止并要求新的输出路径。

## 结果验证

写图后必须运行：

```text
casscli inspect WORKDIR/map.dwg
casscli render WORKDIR/map.dwg --out WORKDIR/map.preview.png --dpi 200
```

核对：

- 实体类型/数量、图层、标签文本、坐标范围；
- 每个类是否按 `RULES` 绑定到预期要素代码；
- 是否存在写图失败、缺标签、空几何或不期望的实体；
- 带内院建筑的 hole 是否已作为闭合线写入；
- 保存的文件确实存在且可被离线 inspect/render 打开。

验证失败时报告具体文件、命令和失败层，不要把命令退出码为 0 或实体数存在当作生产合格。

## 失败处理

- 任一 `casscli` 命令 `ok=false` 或非零退出：停止后续写图步骤，报告 JSON 中的错误和当前层状态。
- `session ensure` / `live-doctor` / `status` 显示会话不可用：报告具体字段与缺失项，不要盲目重试或改成手工点击。
- 规则校验失败：保留候选文件，等待修正规则；不要在 Skill 内临时写死要素代码或图层。
- 房屋出现 `wall_plane` 非 `ok`、`fallback_edges`、近重复顶点夹缝或内院单环缺口：保留候选和 QA 图，报告 building/edge，不生成最终 DWG。
- QA/审批未通过：保留候选文件和 QA 图，等待调用者确认，不生成最终 DWG。

## 输出

向调用者交付：

- `WORKDIR/features.candidates.json` 和对应的 QA 叠加图；
- `WORKDIR/features.approved.json`（如已批准）；
- `WORKDIR/map.dwg`；
- `WORKDIR/map.preview.png`；
- 写图验证摘要：实体/图层/标签/范围、成功项与未解决项。

如果图形精度问题仍在重做阶段，必须明确说明当前成果是候选或样本，不是合格生产地形图；只有当前 profile、模型和 QA 结果满足验收标准时才能把地图标为生产成果。
