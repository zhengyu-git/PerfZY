# 第三方组件与源码

PerfZY 采用 GPL-3.0-or-later。Windows 发行版在 GitHub 和 Gitee 提供与发行标签对应的源码，仓库包含 Windows 构建配置和依赖版本。

| 组件 | 版本及许可证 | 对应源码 |
| --- | --- | --- |
| CPython | 3.14.3，PSF License 与随附第三方许可 | [Python 3.14.3](https://www.python.org/downloads/release/python-3143/) |
| Qt、PySide6 Essentials、Shiboken6 | 6.11.1，按上游 GPLv3 开源选项分发，内含组件依上游许可 | [Qt 6.11.1 源码](https://download.qt.io/official_releases/qt/6.11/6.11.1/single/) · [Qt for Python 6.11.1 源码](https://code.qt.io/cgit/pyside/pyside-setup.git/tag/?h=v6.11.1) |
| pymobiledevice3 | 10.3.0，GPL-3.0-or-later | [pymobiledevice3 10.3.0 源码分发包](https://pypi.org/project/pymobiledevice3/10.3.0/#files) |
| PyInstaller 启动程序 | 6.20.0，GPL-2.0-or-later，附启动程序分发例外 | [PyInstaller 6.20.0 源码](https://pypi.org/project/pyinstaller/6.20.0/#files) |
| PresentMon CLI | 2.5.1，MIT | [PresentMon v2.5.1 发行版与源码](https://github.com/GameTechDev/PresentMon/releases/tag/v2.5.1) |
| Wintun x64 | 0.14.1，WireGuard LLC Prebuilt Binaries License | [Wintun](https://www.wintun.net/) · [Wintun 源码](https://git.zx2c4.com/wintun/) |
| Perfetto Trace Processor | Apache-2.0 | [Perfetto 源码](https://github.com/google/perfetto) |
| WinDivert | 2.2.2，随附上游许可 | [WinDivert v2.2.2 源码](https://github.com/basil00/WinDivert/tree/v2.2.2) |
| Gnirehtet | 2.5.1，Apache-2.0 | [Gnirehtet v2.5.1 源码](https://github.com/Genymobile/gnirehtet/tree/v2.5.1) |

运行包的 `LICENSE` 含 GPLv3 正文。`licenses/` 保留构建依赖的许可文本，`BUILD-DEPENDENCIES.txt` 列出构建版本。Qt 与 PySide6 的动态库和插件位于 `_internal/PySide6/`，Shiboken6 位于 `_internal/shiboken6/`。WinDivert 与 Gnirehtet 的许可和来源信息位于各自的 `_internal/tools/` 子目录。
