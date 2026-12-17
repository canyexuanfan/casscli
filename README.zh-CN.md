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

## 安装

在仓库根目录执行：

```powershell
python -m pip install -e .
python -m casscli --help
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

## 命令分组

运行 `casscli <command> --help` 可查看具体命令的参数。

- **环境与会话**：`doctor`、`live-doctor`、`session start|stop|status|ensure|heal`
- **实时查询与控制**：`ping`、`status`、`info`、`snapshot`、`command`、`eval`、`run-script`、`open`、`save`、`shot`、`plot`
- **图形与数据操作**：`draw`、`feature`、`entities`、`layer`、`topo`、`tfzs`、`panel`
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
```

依赖本机 AutoCAD/CASS 安装的实时测试不在本通用公开版中。

## 仓库结构

```text
casscli/          Python 包：offline、live、session、task、verify 与 GUI 辅助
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
