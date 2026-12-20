# casscli

[English](README.md) | 简体中文

`casscli` 是一个面向智能体（agent）的命令行桥接工具，用于在 Windows 上驱动 AutoCAD 2016 与南方 CASS 10.1。每个子命令默认只输出一个 JSON 对象，因此脚本和 agent 无需点击菜单或面板，就能完成 CAD/CASS 操作。

本公开版只包含通用的自动化层，不包含本机路径、个人配置、示例图纸、运行产物和内部笔记。

> **免责声明**：`casscli` 是第三方社区项目，与 Autodesk 及南方 CASS 的厂商无关，也未获得其认可或赞助。本项目不附带任何许可或激活能力，不提供、不修改、不绕过任何第三方软件的授权机制。请仅在软件已获得合法授权的前提下使用本项目，并遵守相关法律法规及上游许可条款。

## 两层执行架构

- **离线层**（`casscli/offline.py`）：DXF 检查、文字提取、PNG 渲染、哈希计算，以及通过 ODA File Converter 进行 DWG/DXF 格式转换。无需运行 CASS。
- **实时层**（`casscli/live.py`）：通过 AutoLISP 作业文件、无焦点窗口消息、COM 与 UI 自动化，驱动本机已运行的 AutoCAD/CASS 会话。可直接打开/保存 DWG 文件，无需格式转换步骤。

内置的任务层基于实时层：前置检查 → 带期望校验的步骤 → 保存到暂存区 → 重新打开并校验快照 → 原子发布。任务失败时，原有输出保持不变。

## 环境要求

- Windows 10/11 x64
- Python 3.10 或更高版本
- 本机已安装 AutoCAD 2016 + 南方 CASS 10.1，且能够正常启动。CLI 直接使用本机现有安装，不做激活或授权检查。
- [ODA File Converter](https://www.opendesign.com/guestfiles/oda_file_converter)（用于离线 DWG/DXF 转换）
- `pyproject.toml` 中列出的 Python 依赖
- 模型地图流水线可选依赖：通过 `pip install -e ".[map]"` 安装 `numpy` 与 `opencv-python`

## 安装

在仓库根目录执行：

```powershell
python -m pip install -e .
python -m casscli --help
```

使用模型地图流水线时安装可选依赖：

```powershell
python -m pip install -e ".[map]"
```

或者不安装，直接使用启动脚本：

```bat
bin\casscli.cmd --help
```

`bin\casscli.cmd` 默认使用 `PATH` 中的 `python`；需要时可通过环境变量 `CADCLI_PYTHON` 指定其它解释器。

## 配置

环境变量是指定本机安装位置的主要方式，默认值均为通用路径，不含硬编码的本机路径。

| 变量 | 用途 | 默认值 / 解析顺序 |
|---|---|---|
| `CADCLI_RUNTIME` | 作业文件、工作文件与锁文件所在的运行时目录 | `%TEMP%\casscli_rt` |
| `CASS_HOME` | CASS 安装目录 | `%ProgramFiles%\Cass10.1 For AutoCAD2016` |
| `ACAD_EXE` | `acad.exe` 的完整路径 | CASS 同级的 `AutoCAD 2016\acad.exe`，其次 `%ProgramFiles%\Autodesk\AutoCAD 2016\acad.exe` |
| `ODA_FILE_CONVERTER` | `ODAFileConverter.exe` 的完整路径 | `PATH` 中的 `ODAFileConverter`，其次 `%ProgramFiles%\ODA\ODAFileConverter\ODAFileConverter.exe` |
| `CADCLI_PYTHON` | `bin\casscli.cmd` 使用的 Python | `python` |

每次调用也可用全局选项覆盖：`--runtime`、`--cass-home`、`--oda`。运行时路径会传递给 CASS/LISP 作业加载器，建议使用 ASCII 路径。

## 快速开始

```powershell
casscli doctor
casscli session ensure --timeout 150
casscli open "C:\path\to\drawing.dwg"
casscli status
casscli snapshot
casscli save --as "C:\path\to\result.dwg"
casscli session stop --timeout 30
```

离线命令就是普通的文件操作：

```powershell
casscli inspect "C:\path\to\drawing.dxf"
casscli texts "C:\path\to\drawing.dxf" --limit 50
casscli render "C:\path\to\drawing.dxf" --out "C:\path\to\preview.png"
casscli convert "C:\path\to\input.dwg" "C:\path\to\output.dxf" --to DXF
casscli hash "C:\path\to\file.dwg"
```

## 实时会话行为

实时层不检测、不校验、也不激活 CASS 许可，CLI 本身不会联系 Autodesk 进行授权。当正在运行的 CASS 会话的 AutoLISP 桥有响应时，`session ensure` 会直接复用该会话；否则以 `Cass10.1` 配置启动本机已安装的 `acad.exe`，并等待桥接就绪。CLI 不会修改 CASS 安装目录。只要本机 CASS 安装本身能够启动并接受命令（包括在本 CLI 之外已自行处理过本地激活的安装），就会被直接使用。

`session start` 与 `session ensure` 支持 `--mode desktop|isolated`。`isolated` 会通过 `CreateDesktopW` 创建一个专用的隐藏 Windows 桌面，把 `acad.exe` 启动在该桌面上，并把当前 CLI 线程切换到该桌面；之后使用同一运行时目录的 CLI 调用会自动回到已保存的桌面，`session stop` 会清理该状态。`session status` 会报告 `session_mode`、`desktop` 与 `window_desktop`。

## CASS3D 原生桥

`cass3d` 命令通过一个仅监听本机回环地址的桥接守护进程，与运行中的 CASS 进程内的 CASS3D 模块通信，全程不点击面板、不移动鼠标。支持两种模式：`start` / `open`（由桥接创建并持有原生三维模型对象并加载模型），以及 `attach`（复用用户在 CASS3D 界面中已打开模型的三维对象）。`get-z`、`profile`、`contour`、`line3d` 可查询高程并绘制等高线或三维折线。`attach` 查找面板中已打开的模型，存在多个实例时返回候选列表，可用 `--index`（默认 0）或 `--context` 选择。若目标机器上的 CASS3D 与默认版本不是同一编译产物，可加 `--vtable-rva`（十进制或 `0x` 前缀十六进制）覆盖 `attach` 使用的上下文表偏移，例如 `casscli cass3d attach --vtable-rva 0x000000`；该参数可与 `--context` 组合。该功能需要可选依赖组 `cass3d`（`pip install "casscli[cass3d]"`），用法见 `casscli cass3d --help`。

## 模型地图流水线

可选的 `map` 额外依赖在 ContextCapture **Production_3** 网格瓦片之上提供离线、规则驱动的制图流水线。规则是数据，不是写死在 CLI 里的代码：各类 profile 位于 `cassmap/profiles/`，由 `cassmap.rules` 加载与校验；可用 `--rules` / `--extraction` 指定自己的 profile。CASS 图层、点符号与宽度仍以本机 `WORK.def` 为唯一来源，规则只引用特征码。

| Profile | 用途 |
|---|---|
| `cass10.1.json` | 检测参数 + 绘图规则的兼容组合 |
| `drawing_cass10.1.json` | 仅绘图规则，带合成标签（`房屋1`、`道路1` 等），用于 QA / 调试 |
| `drawing_production_3d_v1.json` | 生产绘图规则：只含特征码、几何与闭合规则，不写合成标签 |
| `extraction_cass10.1.json` | 仅提取参数：DOM 分辨率、房屋墙面拟合、道路与井盖检测阈值 |

```powershell
python -m pip install -e ".[map]"

# 校验绘图规则与提取参数（可选对照 WORK.def）
casscli map rules validate --file cassmap/profiles/drawing_production_3d_v1.json --check-cass
casscli map rules validate-extraction --file cassmap/profiles/extraction_cass10.1.json

# 从 Production_3 / Data 目录生成带地理参考的 DOM + DSM
casscli map dom --model "D:\models\Production_3" --out "D:\map\dom" --resolution 0.2
casscli map dom --model "D:\models\Production_3" --out "D:\map\crop" `
  --resolution 0.05 --cols 0-1 --rows 0-1 --bbox "500000,3000000,500050,3000050" `
  --texture-mode true

# 检测房屋 / 道路 / 井盖候选
casscli map extract --dom "D:\map\dom" --out "D:\map\features.json" `
  --rules cassmap/profiles/drawing_production_3d_v1.json `
  --extraction cassmap/profiles/extraction_cass10.1.json --kinds building,road,manhole

# 可选：用 CASS3D 原生 getZ 采样替换 DSM（需要 cass3d 桥）
casscli map native-dsm --dom "D:\map\dom" --out "D:\map\native-dsm" --model "D:\models\metadata.xml"

# 把要素写入当前 CASS 会话（可先 dry-run）
casscli map draw --features "D:\map\features.json" --rules cassmap/profiles/drawing_production_3d_v1.json --dry-run
casscli map draw --features "D:\map\features.json" --rules cassmap/profiles/drawing_production_3d_v1.json --save "D:\map\result.dwg"
```

`map dom` 输出 `dom.png`、`dom_valid.png`、`dom.pgw`、`dom.json`、`dsm.npy`、`dsm_preview.png`、`dsm.pgw`、`dsm.json` 与 `manifest.json`，world file 采用像元中心约定。`map extract` 采用启发式检测：

- **房屋**：屋顶掩膜分割后进行边界正则化，可选地用竖直墙面三角面拟合墙线，并支持内院（hole）内环；拟合结果会报告 `wall_plane` 状态、回退边与 hole 数量，存在内环时几何中带 `holes`
- **道路**：沥青颜色/高度分割、骨架化、剪枝，并配合环路与颜色守卫生成连通中心线
- **井盖**：Hough 圆候选，结合地表/铺装上下文过滤

结果均带 confidence 与证据，测绘成果使用前需复核。`map draw` 会把 `holes` 作为同一特征码的闭合线一并写入，并通过 `casscli feature` / `casscli draw` 使用的同一套原生特征接口写入当前 CASS 会话。`map native-dsm` 在 DOM 像元中心网格上采样 CASS3D 原生 `getZ`，重新发布 DSM 包并在 manifest 中记录来源。

## 命令分组

运行 `casscli <command> --help` 可查看具体命令的参数。

- **环境与会话**：`doctor`、`live-doctor`、`session start|stop|status|ensure|heal`
- **实时查询与控制**：`ping`、`status`、`info`、`snapshot`、`command`、`eval`、`run-script`、`open`、`save`、`shot`、`plot`
- **图形与数据操作**：`draw`、`feature`、`entities`、`layer`、`topo`、`tfzs`、`panel show|open|categories|texts|windows|controls|click-control|select-category|click|scroll`
- **模型地图流水线**：`map rules validate|validate-extraction|show`、`map dom`、`map extract`、`map native-dsm`、`map draw`（需可选 `map` 依赖）
- **GUI 自动化**：`catalog`、`menu`、`prompt`、`answer`、`wait-idle`、`dialogs`、`dialog-controls`、`dialog-fill`、`dialog-click`、`dialog-cancel`、`drive`
- **批量与事务**：`batch`、`task validate`、`task run`
- **离线**：`inspect`、`texts`、`render`、`convert`、`hash`

## 事务任务

事务计划是一个 JSON 对象，包含 `input`、`output` 和有序的 `steps`。每个步骤就是一组标准的 casscli 参数，并可用 `expect` 与 `state_expect` 做校验。顶层的 `pre_expect`、`post_expect`、`final_expect` 对整个事务前后进行检查。

```powershell
casscli task validate --plan examples\task_draw_line.json
casscli task run --plan examples\task_draw_line.json --input input.dwg --output result.dwg
```

生命周期命令（`session`、`open`、`save`、`task`、`batch`）禁止出现在计划步骤中，这些操作由事务执行器统一负责。示例见 `examples/task_draw_line.json`。

## 测试

公开版包含生成自身临时数据的离线测试：

```powershell
python tests/test_task_offline.py
python tests/test_offline.py
python tests/test_map_rules_offline.py
python tests/test_map_dom_offline.py
python tests/test_map_detect_offline.py
python tests/test_map_road_offline.py
python tests/test_map_manhole_offline.py
python tests/test_map_draw_offline.py
python tests/test_map_building_regularize_offline.py
python tests/test_map_building_wallfit_offline.py
python tests/test_map_manhole_guard_offline.py
python tests/test_map_native_dsm_offline.py
python tests/test_map_road_color_filter_offline.py
python tests/test_map_road_loop_offline.py
python tests/test_map_wallplane_offline.py
```

依赖本机 AutoCAD/CASS 安装的实时测试不在本通用公开版中。

## 仓库结构

```text
casscli/          Python 包：offline、live、session、task、verify 与 GUI 辅助
cassmap/          领域包：规则、DOM/DSM、要素检测与 CASS 写入
cassmap/detect/   房屋正则化、墙面拟合、道路与井盖检测器
skills/           Agent Skill（cass-map-producer），编排地图流水线
docs/             设计说明
bin/              Windows 启动脚本
examples/         通用事务计划示例
tests/            自包含的离线测试
.github/          在 Windows 上运行离线测试的 CI 工作流
pyproject.toml    包元数据与依赖
LICENSE           Apache License 2.0
```

## 许可证

基于 [Apache License 2.0](LICENSE) 许可发布。

AutoCAD 是 Autodesk, Inc. 的商标；南方 CASS 是其各自权利人的商标。其它商标均为其各自所有者的财产。
