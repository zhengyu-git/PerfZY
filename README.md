# PerfZY

PerfZY 是一个 Windows 桌面性能测试工具，可采集 Windows 本机、Android 和 iOS 应用的性能。采集过程中实时查看指标和截图、标记测试场景，完成后可比较记录、导出报告或用自己的 AI 接口分析。

![PerfZY 记录查看界面，使用示例数据](docs/images/record-view.png)

## 下载和启动

**Windows x64 便携版**可从 [GitHub Releases](https://github.com/zhengyu-git/PerfZY/releases) 或 [Gitee 发行版](https://gitee.com/yugengitee/perfzy/releases) 下载。选择 Windows x64 完整压缩包，解压到可写目录并双击 `PerfZY.exe`。将 EXE 与解压后的 `_internal` 目录放在一起。便携版已包含 Python、Qt 和 PresentMon。

**源码运行**需要 Windows x64 和 Python 3.11 或更新版本。在源码目录安装依赖，再双击 `START_PERFZY.bat`。

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

| 采集目标 | 首次连接 |
| --- | --- |
| Windows 本机 | 便携版内有 PresentMon。用源码运行时，将 [PresentMon CLI](https://github.com/GameTechDev/PresentMon/releases/tag/v2.5.1) 放到 `tools/PresentMon.exe` 或加入 PATH。按提示授予帧采集权限。 |
| Android | 安装 [Android SDK Platform-Tools](https://developer.android.com/tools/releases/platform-tools)，把 `platform-tools` 加入 PATH。在设备上启用 USB 调试并确认授权。 |
| iOS | 安装 [Apple Devices](https://support.apple.com/guide/devices-windows/welcome/windows)，通过 USB 连接，按提示解锁、信任电脑并启用所需的开发者模式。 |

在「设置 → 连接诊断」可检查设备连接、采集组件和权限。

## 功能

### 实时性能采集

- 选择设备、目标应用或 Windows 进程。Windows 可选定采集和截图窗口。界面显示设备与应用信息、采集状态、连接提示和运行日志。
- 可选择性能指标，开始、暂停、继续和停止采集。图表与截图共享时间轴，可拖动选区，标注场景的起止时间并编辑名称、范围和颜色。
- 停止时为记录命名，可保存记录或同时生成本地 HTML 报告。截图、场景和指标都能在历史记录中回看。

| 平台 | 可采集指标示例 |
| --- | --- |
| Windows | FPS、帧耗时、1% Low、0.1% Low、卡顿，进程与整机 CPU、内存、GPU 利用率和显存，以及可读的进程 I/O、线程、句柄与网卡吞吐。 |
| Android | FPS、帧耗时与卡顿，应用与系统 CPU、应用 PSS、系统可用内存、GPU 频率与负载、网络吞吐、温度和电池指标。支持的设备还可读取屏幕刷新率等数据。 |
| iOS | FPS、显示帧间隔与卡顿，进程 CPU、整机 CPU、Physical Footprint、进程线程与调度活动、GPU 渲染器与 Tiler、网络及电池指标。 |

实际可用项由设备、系统版本、驱动、权限和采集来源决定。系统级指标的范围会随指标显示。

### 回看、剪辑和版本对比

- 在「采集记录」查看、筛选、重命名和管理本地记录。可设置对比基准，生成两份记录的对比报告。
- 在「记录查看」放大曲线、按场景或框选时间段浏览，查看对应截图，编辑测试备注和场景标记。支持截取和合并记录，可撤销上次覆盖剪辑。
- 「HTML 报告」集中管理采集报告和对比报告。可在浏览器离线查看指标与截图、按场景选区分析、导出 CSV 或保存编辑版 HTML。分享报告文件即可回看。

### 弱网场景测试

- Windows 可对选中进程测试，Android 通过 USB VPN 对设备流量测试。可分别设置上下行延迟、抖动、丢包率与带宽，按 TCP、UDP 或远端地址筛选。
- iOS 使用设备开发者服务开放的弱网预设。连接诊断后可选择设备支持的预设，按阶段自动切换。
- 方案支持多阶段、持续时间、排序、循环与导入导出。运行中可跳到下一阶段或停止并恢复网络。支持和普通采集同时运行，保留阶段时间、匹配包数和独立报告。 [弱网测试说明](docs/弱网测试.md)

### 深度性能分析

| 平台 | 录制与导入 |
| --- | --- |
| Windows | Unreal 引擎跟踪。按界面提示用支持 UE Trace 的 Development/Test 游戏，或直接导入已有 `.utrace`。 |
| Android | Unreal、Unity，以及 Systrace、Perfetto 系统时间线和 Simpleperf CPU 调用栈。可用功能由设备和应用开放的接口决定。 |
| iOS | Instruments 逐帧与进程资源、Unreal Wi-Fi 跟踪，以及 Unity Profiler 记录。 |

深度报告可以定位慢帧、逐帧浏览，查看线程、事件耗时和调用关系，分享整份报告或当前选区。跟踪原件与离线 `analysis.html` 保存在 `data/deep-analysis/`。Unreal 可使用本机 Unreal Insights，也附带读取器和截图插件的源码。Unity 移动端需将 `tools/unity/` 下的脚本放到 Editor 工程中，并连接 Unity Development Player。 [深度分析说明](docs/深度分析功能对照.md)

### 桌面与 HTML 报告的 AI 分析

- **桌面**支持整条记录、指定区间或两个版本对比。可保存多份 Chat Completions 兼容配置，自定义 API 地址、模型和请求参数。发送前可预览统计摘要，按需附带截图和手动粘贴的日志。结果支持追问、定位原始曲线和导出分享。 [桌面 AI 说明](docs/AI分析.md)
- **HTML 报告**可在浏览器内分析整份报告或当前统计范围，查看证据、追问和下载分析结果。远程接口需支持 HTTPS 和浏览器跨域访问。 [HTML 报告 AI 说明](docs/HTML报告AI分析.md)

### 自定义上传与 Python SDK

- 可将选中的记录、指标和场景发往自己配置的服务，按需附带截图。服务返回报告链接时，可从回执打开。 [自定义上传接口](docs/自定义上传接口.md)
- Python SDK 提供设备发现、脚本采集、记录读取、剪辑、合并、比较、导出和测试集成。 [SDK 使用说明](docs/PythonSDK使用说明.md) · [示例代码](examples)

### 外观和语言

在「设置 → 外观」切换浅色、深色和界面语言。支持简体中文与 English，选择即时生效并随设置保存。

## 第一次测试

1. 打开「常规测试」，选择设备与应用。点击「性能指标」勾选需要的采集项。
2. 开始采集，按需要标记场景、暂停或继续，结束后保存记录。
3. 从「采集记录」打开结果，可回看截图和曲线、与基准对比、分析或生成报告。

记录与导出报告分别放在软件目录的 `data/` 和 `exports/`。详细的 Windows 便携版构建步骤见 [构建说明](tools/windows-release/README.md)。

## 反馈与许可

在 [GitHub Issues](https://github.com/zhengyu-git/PerfZY/issues) 或 [Gitee Issues](https://gitee.com/yugengitee/perfzy/issues) 提交问题时，请提供软件版本、目标平台、应用类型、出现问题的指标和复现步骤。

PerfZY 源码采用 GPL-3.0-or-later。第三方组件保留各自的授权和版权声明。 [GPLv3 正文](LICENSE) · [便携版第三方组件](tools/windows-release/THIRD_PARTY_NOTICES.md)

## 赞赏

如果 PerfZY 帮你节省了测试时间，欢迎用微信扫码自愿赞赏。点击图片可查看原图。

<a href="docs/images/wechat-sponsor.jpg"><img src="docs/images/wechat-sponsor.jpg" alt="Zephyr Yard 的微信赞赏码" width="340"></a>
