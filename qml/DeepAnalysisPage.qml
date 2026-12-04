import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs
import QtQuick.Layouts

Rectangle {
    id: page
    objectName: "deepAnalysisPage"
    color: Theme.content
    readonly property var profiler: appController.deepAnalysis
    readonly property var modes: profiler.modes
    readonly property var mode: modeBox.currentIndex >= 0 ? modes[modeBox.currentIndex] : null
    readonly property var record: profiler.record
    readonly property bool hasRecord: !!record.id
    readonly property var live: profiler.liveOverview
    property var watched: []

    function toggleEvent(name) {
        if (!name) return
        watched = watched.indexOf(name) < 0 ? watched.concat([name]) : watched.filter(v => v !== name)
        profiler.watchEvents(watched.join("\n"))
    }

    onVisibleChanged: if (visible) profiler.refresh()

    FileDialog {
        id: traceDialog
        title: qsTr("打开跟踪文件")
        nameFilters: [qsTr("跟踪记录 (*.utrace *.pzyunity *.atrace *.systrace *.perfetto-trace *.pftrace *.json)"), "Unreal Trace (*.utrace)", qsTr("Unity Profiler 导出 (*.pzyunity)"), qsTr("Android 系统跟踪 (*.atrace *.systrace *.perfetto-trace *.pftrace)"), qsTr("iOS 帧与资源采样 (*.json)")]
        onAccepted: {
            const suffix = selectedFile.toString().toLowerCase()
            if (suffix.endsWith(".atrace") || suffix.endsWith(".systrace")) profiler.importSystrace(selectedFile)
            else if (suffix.endsWith(".perfetto-trace") || suffix.endsWith(".pftrace")) profiler.importPerfetto(selectedFile)
            else if (suffix.endsWith(".json")) profiler.importIOSFrames(selectedFile)
            else if (suffix.endsWith(".pzyunity")) profiler.importUnity(selectedFile)
            else profiler.importUnreal(selectedFile)
        }
    }
    FileDialog {
        id: insightsDialog
        title: qsTr("选择 Unreal Insights")
        nameFilters: ["UnrealInsights.exe (UnrealInsights.exe)"]
        onAccepted: profiler.setInsights(selectedFile)
    }

    function outputAction(mode) {
        if (mode === "unreal" || String(mode).endsWith("_unreal")) return qsTr("用 Unreal Insights 打开")
        if (mode === "android_systrace" || mode === "unity" || String(mode).endsWith("_unity")) return qsTr("生成离线报告")
        if (mode === "android_system") return qsTr("打开 Perfetto 查看器")
        if (mode === "android_cpu") return qsTr("查看调用栈摘要")
        if (mode === "ios_frames") return qsTr("查看帧明细 JSON")
        return qsTr("用 WPA 打开")
    }

    function hasWebReport(mode) {
        return ["ios_frames", "android_systrace", "android_system", "unreal", "unity"].includes(mode)
                || String(mode).endsWith("_unreal") || String(mode).endsWith("_unity")
    }
    function viewSelected() {
        if (hasWebReport(page.record.mode)) profiler.makeReport()
        else profiler.openSelected()
    }

    ColumnLayout {
        anchors.fill: parent
        anchors.margins: 22
        spacing: 14

        RowLayout {
            Layout.fillWidth: true
            Text { text: qsTr("深度性能分析"); color: Theme.text; font.pixelSize: 20; font.weight: Font.DemiBold }
            Item { Layout.fillWidth: true }
            CaptureButton {
                objectName: "deepImportUnreal"
                text: qsTr("打开跟踪文件"); enabled: !profiler.busy
                onClicked: traceDialog.open()
            }
            CaptureButton {
                text: qsTr("选择 Insights"); enabled: !profiler.busy
                onClicked: insightsDialog.open()
            }
            CaptureButton {
                text: qsTr("平台配置")
                onClicked: Qt.openUrlExternally(profiler.platformGuide)
            }
        }

        Rectangle {
            Layout.fillWidth: true
            implicitHeight: setup.implicitHeight + 28
            color: Theme.sidebar; border.color: Theme.border; radius: 8
            ColumnLayout {
                id: setup
                anchors.left: parent.left; anchors.right: parent.right; anchors.top: parent.top
                anchors.margins: 14
                spacing: 9
                RowLayout {
                    Layout.fillWidth: true; spacing: 8
                    CaptureComboBox {
                        id: modeBox
                        objectName: "deepAnalysisMode"
                        model: page.modes; textRole: "title"; translateLabels: true
                        Layout.fillWidth: true; Layout.minimumWidth: 120; Layout.preferredHeight: 34
                        placeholderText: qsTr("请先选择设备")
                        enabled: !profiler.busy
                    }
                    Label { text: qsTr("时长（秒）"); color: Theme.text }
                    SpinBox {
                        id: durationBox
                        objectName: "deepAnalysisDuration"
                        from: 1; to: 2147483647; value: 10; editable: true
                        Layout.preferredWidth: 110; Layout.preferredHeight: 34
                        enabled: !profiler.busy
                    }
                    CaptureButton {
                        objectName: "deepRecordButton"
                        tone: "primary"; accentColor: Theme.primaryFill
                        text: profiler.canStop ? qsTr("停止并保存") : qsTr("开始录制")
                        enabled: profiler.canStop || (!!page.mode && appController.canStart && !appController.busy && !profiler.busy)
                        onClicked: {
                            if (profiler.canStop) profiler.stop()
                            else {
                                liveChart.snapshot = []
                                liveChart.selection = []
                                profiler.startConfigured(page.mode.key, durationBox.value, {
                                "device_ip": phoneIp.text.trim(), "cpu_events": engineEvents.checked,
                                "frequency": sampleFrequency.value, "unwind": unwind.currentText,
                                "symbols": symbolPath.text.trim(), "screenshots": takeShots.visible && takeShots.checked,
                                "system_tracks": systemTracks.visible && systemTracks.checked
                                })
                            }
                        }
                    }
                }
                RowLayout {
                    Layout.fillWidth: true
                    visible: !!page.mode && (String(page.mode.key).endsWith("_unreal") || String(page.mode.key).endsWith("_unity") || page.mode.key === "ios_frames")
                    enabled: !profiler.busy
                    CheckBox {
                        id: engineEvents
                        visible: !!page.mode && (String(page.mode.key).endsWith("_unreal") || String(page.mode.key).endsWith("_unity"))
                        text: page.mode && page.mode.key === "windows_unreal" ? qsTr("启动参数包含引擎 CPU 事件") : qsTr("保留引擎 CPU 事件")
                        checked: true
                    }
                    TextField {
                        id: phoneIp
                        visible: !!page.mode && page.mode.key === "ios_unreal"
                        Layout.preferredWidth: 175
                        placeholderText: qsTr("手机 Wi-Fi IPv4 地址")
                    }
                    CheckBox {
                        id: takeShots
                        visible: !!page.mode && (page.mode.key === "ios_frames" || String(page.mode.key).endsWith("_unreal"))
                        text: page.mode && (page.mode.key === "windows_unreal" || page.mode.key === "ios_unreal")
                            ? qsTr("每 2 秒截图（需游戏插件）") : (page.mode && page.mode.key === "ios_frames" ? qsTr("每 2 秒截设备画面") : qsTr("每 2 秒截图"))
                        checked: true
                    }
                    CheckBox {
                        id: systemTracks
                        visible: !!page.mode && String(page.mode.key).endsWith("_unreal")
                        text: qsTr("请求调度和栈采样")
                        checked: true
                    }
                }
                RowLayout {
                    Layout.fillWidth: true
                    visible: !!page.mode && page.mode.key === "android_cpu"
                    enabled: !profiler.busy
                    Label { text: qsTr("回溯"); color: Theme.text }
                    CaptureComboBox { id: unwind; model: ["fp", "dwarf"]; Layout.preferredWidth: 90 }
                    Label { text: qsTr("采样 Hz"); color: Theme.text }
                    SpinBox { id: sampleFrequency; from: 1; to: 10000; value: 1000; editable: true }
                    TextField { id: symbolPath; Layout.fillWidth: true; placeholderText: qsTr("本地调试符号目录（可选）") }
                }
                RowLayout {
                    Layout.fillWidth: true
                    Text {
                        Layout.fillWidth: true
                        text: page.mode ? Theme.displayText(page.mode.detail) : qsTr("在左侧选择设备和应用，或导入游戏生成的 UE 跟踪文件。")
                        wrapMode: Text.Wrap; color: Theme.muted; font.pixelSize: 12
                    }
                    CaptureButton {
                        objectName: "deepCopyUnrealArgs"
                        visible: !!page.mode && page.mode.key === "windows_unreal"
                        enabled: !profiler.busy
                        text: qsTr("复制启动参数")
                        onClicked: appController.copyLogText("-notraceserver -trace="
                            + (engineEvents.checked ? "cpu,gpu,frame,bookmark,counters,task" : "frame")
                            + (systemTracks.checked ? ",ContextSwitch,StackSampling" : "")
                            + (takeShots.checked ? ",Screenshot -PerfZYTraceScreens" : "")
                            + (engineEvents.checked ? " -statnamedevents" : ""))
                    }
                }
                Text {
                    objectName: "deepAnalysisStatus"
                    Layout.fillWidth: true; visible: !!profiler.message
                    wrapMode: Text.Wrap; textFormat: Text.PlainText
                    text: Theme.displayText(profiler.message); color: profiler.failed ? Theme.red : Theme.blue
                    font.pixelSize: 12
                }
            }
        }

        RowLayout {
            Layout.fillWidth: true
            Text { text: qsTr("本地跟踪"); color: Theme.text; font.pixelSize: 15; font.weight: Font.DemiBold }
            Item { Layout.fillWidth: true }
            CaptureButton {
                text: qsTr("刷新"); enabled: !profiler.busy
                onClicked: profiler.refresh()
            }
            CaptureButton {
                text: qsTr("打开目录"); enabled: !profiler.busy
                onClicked: profiler.showFolder()
            }
        }

        RowLayout {
            Layout.fillWidth: true; Layout.fillHeight: true
            spacing: 12
            Rectangle {
                Layout.preferredWidth: 250; Layout.minimumWidth: 190; Layout.fillHeight: true
                color: Theme.sidebar; border.color: Theme.border; radius: 8
                ListView {
                    objectName: "deepTraceRecords"
                    anchors.fill: parent; anchors.margins: 6
                    model: profiler.records; clip: true; spacing: 4
                    ScrollBar.vertical: ScrollBar {}
                    Text {
                        anchors.centerIn: parent
                        visible: parent.count === 0
                        text: qsTr("还没有本地跟踪"); color: Theme.muted
                    }
                    delegate: ItemDelegate {
                        required property var modelData
                        width: ListView.view.width
                        height: 66
                        onClicked: profiler.select(modelData.id)
                        onDoubleClicked: {
                            profiler.select(modelData.id)
                            if (!profiler.busy) page.viewSelected()
                        }
                        background: Rectangle {
                            radius: 6
                            color: page.record.id === modelData.id ? Theme.selected : (parent.hovered ? Theme.hover : "transparent")
                        }
                        contentItem: ColumnLayout {
                            spacing: 3
                            ElidedLabel {
                                Layout.fillWidth: true; color: Theme.text; font.pixelSize: 12
                                fullText: modelData.original_name || modelData.target || modelData.title
                            }
                            ElidedLabel {
                                Layout.fillWidth: true; color: Theme.muted; font.pixelSize: 11
                                fullText: Theme.displayText(modelData.title) + "  ·  " + String(modelData.started).slice(0, 16).replace("T", " ")
                            }
                        }
                    }
                }
            }

            Rectangle {
                Layout.fillWidth: true; Layout.fillHeight: true
                color: Theme.chartBackground; border.color: Theme.border; radius: 8
                ScrollView {
                    anchors.fill: parent; anchors.margins: 14; clip: true
                    contentWidth: availableWidth
                    ColumnLayout {
                        width: parent ? parent.width : 0
                        spacing: 10
                        ColumnLayout {
                            Layout.fillWidth: true
                            visible: profiler.busy && (!!page.live.message || !!page.live.frames)
                            Label {
                                text: Theme.displayText(page.live.message) || (qsTr("实时 Overview · ") + (page.live.source || ""))
                                Layout.fillWidth: true; wrapMode: Text.Wrap; color: Theme.text
                            }
                            RowLayout {
                                Layout.fillWidth: true; visible: !!page.live.names && page.live.names.length > 0
                                TextField { id: searchEvent; Layout.fillWidth: true; placeholderText: qsTr("搜索引擎事件") }
                                CaptureComboBox {
                                    id: eventMatches
                                    Layout.fillWidth: true; Layout.minimumWidth: 80
                                    model: (page.live.names || []).filter(v => v.toLowerCase().includes(searchEvent.text.toLowerCase())).slice(0, 100)
                                }
                                CaptureButton { text: qsTr("添加"); enabled: !!eventMatches.currentText && page.watched.indexOf(eventMatches.currentText) < 0
                                    onClicked: page.toggleEvent(eventMatches.currentText) }
                            }
                            Flow {
                                Layout.fillWidth: true
                                spacing: 5
                                Repeater { model: page.watched; delegate: CaptureButton {
                                    required property string modelData
                                    text: modelData + " ×"; onClicked: page.toggleEvent(modelData)
                                } }
                            }
                            Canvas {
                                id: liveChart
                                objectName: "deepLiveChart"
                                Layout.fillWidth: true; Layout.preferredHeight: 95
                                visible: !!page.live.frames && page.live.frames.length > 0
                                property var latestRows: page.live.frames || []
                                property var snapshot: []
                                property var selection: []
                                property var frozenNames: []
                                readonly property var rows: snapshot.length ? snapshot : latestRows
                                readonly property var columns: snapshot.length ? frozenNames : (page.live.watched || [])
                                readonly property real firstTime: rows.length ? rows[0][0] : 0
                                readonly property real lastTime: rows.length ? rows[rows.length-1][0]+rows[rows.length-1][1] : 1
                                function freeze() {
                                    if (!snapshot.length) {
                                        frozenNames = (page.live.watched || []).slice()
                                        snapshot = latestRows.slice()
                                    }
                                }
                                function setRange(a, b) {
                                    selection = a < b ? [a, b] : []
                                    profiler.setOverviewRange(a, b)
                                    requestPaint()
                                }
                                function choosePeak(column) {
                                    freeze()
                                    let best = null
                                    for (const row of rows) {
                                        if (selection.length && (row[0] < selection[0] || row[0] + row[1] > selection[1]+.00001)) continue
                                        if (row[column] > 0 && (!best || row[column] > best[column])) best = row
                                    }
                                    if (best) setRange(best[0], best[0] + best[1])
                                }
                                readonly property var palette: ["#198579", "#b66653", "#666bb2", "#986a28", "#4f83aa"]
                                onRowsChanged: requestPaint()
                                onWidthChanged: requestPaint()
                                onPaint: {
                                    const ctx = getContext("2d")
                                    ctx.clearRect(0, 0, width, height)
                                    if (!rows.length) return
                                    let peak = 1
                                    for (const r of rows) for (let c = 1; c < r.length; ++c) peak = Math.max(peak, r[c])
                                    const start = rows[0][0]
                                    const span = Math.max(.001, lastTime - start)
                                    for (let c = 1; c < rows[0].length; ++c) {
                                        ctx.beginPath(); ctx.strokeStyle = palette[(c-1) % palette.length]; ctx.lineWidth = 1.5
                                        for (let i = 0; i < rows.length; ++i) {
                                            let x = (rows[i][0]-start)/span*(width-2)+1
                                            let y = height-3-rows[i][c]/peak*(height-17)
                                            if (i) ctx.lineTo(x,y); else ctx.moveTo(x,y)
                                        }
                                        ctx.stroke()
                                    }
                                    if (selection.length) {
                                        ctx.fillStyle = "#387e8050"
                                        ctx.fillRect((selection[0]-start)/span*width, 0, Math.max(2,(selection[1]-selection[0])/span*width), height)
                                    }
                                }
                                MouseArea {
                                    anchors.fill: parent
                                    property real pressedTime: 0
                                    function timeAt(x) { return liveChart.firstTime + Math.min(1,Math.max(0,x/width))*(liveChart.lastTime-liveChart.firstTime) }
                                    onPressed: mouse => { liveChart.freeze(); pressedTime = timeAt(mouse.x) }
                                    onReleased: mouse => {
                                        const end = timeAt(mouse.x)
                                        if (Math.abs(end - pressedTime) > .01) liveChart.setRange(Math.min(end,pressedTime), Math.max(end,pressedTime))
                                        else for (const row of liveChart.rows)
                                            if (row[0] <= end && row[0]+row[1] >= end) { liveChart.setRange(row[0], row[0]+row[1]); break }
                                    }
                                }
                            }
                            RowLayout {
                                visible: liveChart.rows.length > 0
                                Layout.fillWidth: true
                                CaptureComboBox {
                                    id: liveSeries
                                    model: ["FrameTime"].concat(liveChart.columns)
                                    Layout.fillWidth: true; Layout.minimumWidth: 85
                                }
                                CaptureButton { text: qsTr("定位最大帧"); onClicked: liveChart.choosePeak(liveSeries.currentIndex+1) }
                                CaptureButton { text: qsTr("跟随最新"); enabled: liveChart.snapshot.length > 0
                                    onClicked: { liveChart.snapshot=[]; liveChart.setRange(0,0) } }
                            }
                            Label {
                                visible: liveChart.selection.length === 2
                                text: visible ? (qsTr("已选 ") + (liveChart.selection[0]/1000).toFixed(3) + " – " +
                                    (liveChart.selection[1]/1000).toFixed(3) + qsTr(" 秒，将在离线报告打开此区间")) : ""
                                wrapMode: Text.Wrap; Layout.fillWidth: true; color: Theme.muted
                            }
                            Label {
                                Layout.fillWidth: true; color: Theme.muted; wrapMode: Text.Wrap
                                text: {
                                    const frames = page.live.frames || []
                                    if (!frames.length) return ""
                                    const last = frames[frames.length-1]
                                    return ["FrameTime"].concat(page.live.watched || []).map((v,i) =>
                                        v + " " + Number(last[i+1]).toFixed(2) + " ms").join("　")
                                }
                            }
                        }
                        Text {
                            Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
                            text: page.hasRecord ? Theme.displayText(page.record.title) : qsTr("选择一条记录查看跟踪结果")
                            color: Theme.text; font.pixelSize: 15; font.weight: Font.DemiBold
                        }
                        Text {
                            visible: page.hasRecord; Layout.fillWidth: true
                            wrapMode: Text.Wrap; textFormat: Text.PlainText
                            color: Theme.muted; font.pixelSize: 12
                            text: [page.record.device, page.record.target, page.record.pid ? "PID " + page.record.pid : "",
                                   page.record.original_name].filter(Boolean).join(" · ")
                        }
                        Text {
                            visible: page.hasRecord
                            color: Theme.muted; font.pixelSize: 12
                            text: !page.hasRecord ? "" : (page.record.duration !== undefined ? page.record.duration + qsTr(" 秒 · ")
                                  : (page.record.planned_seconds ? qsTr("计划 ") + page.record.planned_seconds + qsTr(" 秒 · ") : ""))
                                  + (page.record.bytes / 1048576).toFixed(2) + " MB"
                        }
                        CaptureButton {
                            visible: page.hasRecord; enabled: !profiler.busy
                            objectName: "deepViewRecord"
                            text: page.hasWebReport(page.record.mode) ? qsTr("查看分析") : page.outputAction(page.record.mode)
                            onClicked: page.viewSelected()
                        }
                        CaptureButton {
                            visible: page.hasRecord && (page.record.mode === "ios_frames" || page.record.mode === "android_system" || page.record.mode === "unreal"
                                     || String(page.record.mode).endsWith("_unreal"))
                            enabled: !profiler.busy
                            text: page.outputAction(page.record.mode)
                            onClicked: profiler.openSelected()
                        }
                        Text {
                            visible: !!page.record.note
                            Layout.fillWidth: true; wrapMode: Text.Wrap; textFormat: Text.PlainText
                            text: page.record.note || ""; color: Theme.chartWarning
                        }
                        Text {
                            visible: page.record.mode === "ios_frames"
                            Layout.fillWidth: true; wrapMode: Text.Wrap
                            color: Theme.text; font.pixelSize: 12
                            text: qsTr("实测帧事件 ") + (page.record.frames || 0) + qsTr(" 条 · 进程样本 ")
                                  + (page.record.samples || 0) + qsTr(" 条\n最长的 ≥50 ms 帧（最多 20 条）")
                        }
                        Repeater {
                            model: page.record.hotspots || []
                            delegate: Text {
                                required property var modelData
                                Layout.fillWidth: true; wrapMode: Text.Wrap; color: Theme.muted
                                font.pixelSize: 12
                                text: modelData.elapsed.toFixed(2) + " s   " + modelData.frame_ms.toFixed(2) + " ms"
                                      + (modelData.cpu == null ? "" : "   CPU " + modelData.cpu.toFixed(1) + "%")
                                      + (modelData.footprint == null ? "" : "   Footprint " + modelData.footprint.toFixed(1) + " MB")
                            }
                        }
                    }
                }
            }
        }
    }
}
