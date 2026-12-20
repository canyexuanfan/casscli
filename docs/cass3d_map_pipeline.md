# CASS3D 三维模型地图流水线

## 1. 目标

把 CASS3D 模型上的 DOM/DSM 生成、房屋/道路/井盖检测和 CASS 制图规则做成可测试、可复用的流水线，并通过少量 CLI 子命令调用。

非目标：不在本阶段实现网页界面；不把本机样本、路径或影像写进公开包；不要求一次运行就自动完成全部地形图要素。

## 2. 分层

```text
casscli/                 CLI：参数、命令调度、JSON 输出、CASS 会话
cassmap/                 领域层：DOM/DSM、检测、规则、CASS 要素写入
  rules.py               规则加载、校验、语义类解析
  profiles/cass10.1.json 内置规则配置
  dom.py                 DOM/DSM 生成（后续）
  detect/                房屋/道路/井盖检测（后续）
  write_cass.py          按规则写 CASS 要素（后续）
```

- `cassmap` 不导入 `casscli` 的 CLI 或桌面自动化模块；领域逻辑可单独离线测试。
- CLI 不硬编码 CASS 特征码、图层、注记模板或检测阈值；只负责选择规则配置、调用领域层并输出 JSON。
- 规则是数据：使用可编辑 JSON；可传入 `--file` 覆盖内置配置。
- CASS 特征码对应的图层、符号、宽度仍以 CASS `WORK.def` 为唯一事实源。规则只引用特征码，不复制符号库定义。
- 暂不拆成独立进程/微服务；同仓库独立包已足以隔离依赖，后续需要其他前端时可单独发布。

## 3. 规则配置（schema_version 1）

顶层字段：

- `schema_version`：整数，当前为 `1`。
- `profile`：配置名，例如 `cass10.1`。
- `description`：说明。
- `classes`：语义类到 CASS 特征码的映射。
- `detection`：检测阈值与默认输出设置，领域实现读取；规则校验只检查结构。

每个 `classes.<name>`：

- `feature_code`：CASS `WORK.def` 特征码，必填。
- `geometry`：`point` / `polyline` / `polygon`，必填。
- `closed`：布尔值，必填。
- `label`：可选；`template`、`layer`、`height`。模板占位符由具体领域实现解释。

校验分两层：

1. 纯规则校验：字段、类型、允许值、唯一性和空值。
2. 特征码校验：若提供 CASS 特征目录（或 `--check-cass`），再确认每个 `feature_code` 在 `WORK.def` 中存在。

## 4. CLI 约定

第一阶段：

```text
casscli map rules validate [--file PATH] [--check-cass]
casscli map rules show [--file PATH] [--class-name NAME]
```

后续阶段：

```text
casscli map dom ...      生成 DOM/DSM
casscli map extract ...  房屋/道路/井盖检测并输出要素 JSON
casscli map draw ...     按规则写 CASS 地图
```

所有命令输出单个 JSON 对象；验证结果包含 `ok`、配置路径、类数量和错误清单。

## 5. 实施顺序

1. 规则数据、`cassmap.rules`、CLI 的 `map rules validate/show` 和离线测试。
2. DOM/DSM 导出：先封装已验证的网格正射/高度渲染，再接入 CASS3D 原生导出路线。
3. 自动识别：房屋屋顶颜色/高度与轮廓规则化，道路中心线/边线，井盖圆检测和置信度。
4. 地图写入：要素 JSON + 规则 → CASS 特征实体，保留目标图层、特征码、标签和验证报告。
5. 在自备模型上回归验证精度后交付。

## 6. 验收原则

- 退出码、文件存在或命令无报错不能作为完成证据；要核对实际实体、图层、特征码和要素数量。
- 规则校验不依赖 CASS 安装；接 CASS 的校验必须显式请求并报告校验来源。
- 公开包不包含样本模型、正射影像、坐标点或本机路径。
- 涉及地图定位的结果要报告相对模型精度、分辨率、置信度和未验证的绝对精度。

## 7. 实现状态

- `map rules validate|show`：规则加载、结构校验与可选的 `WORK.def` 特征码校验；`validate-extraction` 校验只含提取参数的 profile。
- `map dom`：离线 Production_3 OBJ 瓦片渲染。
  - `--model` 支持 Production_3 根目录或其 `Data` 目录。
  - 输出 `dom.png`、`dom_valid.png`、`dom.pgw`、`dom.json`、`dsm.npy`、`dsm_preview.png`、`dsm.pgw`、`dsm.json`、`manifest.json`。
  - DOM 背景为白色，`dom_valid.png` 标记有效像素；DSM 为绝对高程（局部 z + SRSOrigin.z），nodata 为 -9999。
  - 默认使用按三角形质心着色的快速模式；`--texture-mode true` 对每个三角形做逐像素纹理仿射采样（适合高分辨率裁剪）。
  - 输出有像素数、三角形数上限保护；未提供 `--bbox` 时范围为所选瓦片全部顶点包络。
- `map extract`：支持 `building,road,manhole` 三类候选检测，默认三类都跑；检测器输出语义 class，规则层在 `extract_map` 末尾绑定特征码（内置 profile 为 `141101 / 164400 / 174900`）。
  - building（`cassmap/detect/building.py`）：DOM 亮/低饱和屋顶掩膜、形态学清理、连通域与 DSM 高度（组件内部中位数 − 外围环中位数）判定；随后进行轮廓规则化、墙面拟合（`wall_plane`）并保留内院多环（`holes`）。
  - road（`cassmap/detect/road.py`）：沥青掩膜、Zhang-Suen 细化、边框接触点与 Dijkstra 路径；两条边框接触输出一条中心线，多接触输出接到中心结点的分支；带剪枝、环路与颜色守卫。
  - manhole（`cassmap/detect/manhole.py`）：灰度 Hough 圆检测 + 圆内/外环灰度差评分，输出点位、半径、对比度与 confidence；不判断用途类别，并以铺装上下文守卫过滤。
- `map native-dsm`：通过 `cass3d` 桥在 DOM 像元中心网格上采样 CASS3D 原生 `getZ`，重发布 DSM 包并在 manifest 中记录 provenance。
- `map draw`（`cassmap/write_cass.py` + `casscli/mapdraw.py`）：规则重绑定、几何校验、标签模板/锚点计划与可插拔 drawer；支持 `--dry-run`、`--no-labels`、`--save`，内院 `holes` 以同特征码闭合多段线写入。
- 后续增强：CASS3D 原生 DOM 导出路线、检测阈值与提取精度的校准。
