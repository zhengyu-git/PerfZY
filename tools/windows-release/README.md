# 构建 PerfZY Windows x64 便携版

从对应的发行标签检出源码。此目录包含 Windows 便携版的 PyInstaller 配置和构建依赖版本。

准备 Windows x64 和 Python 3.14.3 x64。将 [PresentMon 2.5.1 CLI](https://github.com/GameTechDev/PresentMon/releases/tag/v2.5.1) 的 `PresentMon-2.5.1-x64.exe` 复制到 `tools/PresentMon.exe`，SHA-256 为 `9bec3083069f58f911e6a512f4806db51a27bd096103087bc1d05ef54c80a191`。将 Windows 版 [Perfetto Trace Processor](https://perfetto.dev/docs/analysis/trace-processor) 放到 `tools/trace_processor_shell.exe`。

在源码根目录打开 PowerShell。

```powershell
py -3.14 -m venv .venv-release
.\.venv-release\Scripts\python.exe -m pip install -r .\tools\windows-release\requirements-build.txt
.\.venv-release\Scripts\python.exe -m PyInstaller --noconfirm --distpath .\dist --workpath .\build .\tools\windows-release\PerfZY.spec
```

启动 `dist\PerfZY\PerfZY.exe`。复制或分发时保留整个 `dist\PerfZY` 目录，并随包附上 `LICENSE`、`THIRD_PARTY_NOTICES.md`、构建依赖清单及所用依赖的许可文件。

```powershell
.\dist\PerfZY\PerfZY.exe --smoke-test --history-preview
.\dist\PerfZY\PerfZY.exe --ios-bridge preflight
```

第二条命令应输出 `[]`。Android 与 iOS 的连接环境见仓库 README。
