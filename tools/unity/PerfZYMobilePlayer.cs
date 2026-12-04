// Copy both PerfZY editor scripts to Assets/Editor in the Unity Editor used for profiling.
#if UNITY_EDITOR && UNITY_2020_3_OR_NEWER
using System;
using System.Collections.Generic;
using System.Globalization;
using System.IO;
using System.Text;
using UnityEditor;
using UnityEditorInternal;
using UnityEngine;

public static class PerfZYMobilePlayer
{
    [Serializable] private class Request { public string device, target, platform; public int seconds; public bool events; }
    [Serializable] private class Result { public string player, note; public int frames, missed; public double duration; }
    private class Preview
    {
        public double start, duration;
        public Dictionary<string, double> totals = new Dictionary<string, double>();
    }

    private static readonly UTF8Encoding Utf8 = new UTF8Encoding(false);
    private static readonly CultureInfo Numbers = CultureInfo.InvariantCulture;
    private static readonly Queue<Preview> history = new Queue<Preview>();
    private static readonly HashSet<string> names = new HashSet<string>();
    private static string directory, player;
    private static int connection, nextFrame, beforeStart, count, missed;
    private static double started, nextPreview, firstFrameTime;
    private static bool ownRecording;
    private static Request request;
    private static StreamWriter writer;

    [MenuItem("Tools/PerfZY/Record mobile Player")]
    public static void Pair()
    {
        if (directory != null || ProfilerDriver.enabled)
        {
            EditorUtility.DisplayDialog("PerfZY", "请先保存并停止当前 Profiler 录制。", "确定");
            return;
        }
        int id = ProfilerDriver.connectedProfiler;
        string label = ProfilerDriver.GetConnectionIdentifier(id) ?? "";
        bool android = label.IndexOf("Android", StringComparison.OrdinalIgnoreCase) >= 0;
        bool ios = label.IndexOf("iPhone", StringComparison.OrdinalIgnoreCase) >= 0 ||
                   label.IndexOf("iPad", StringComparison.OrdinalIgnoreCase) >= 0 ||
                   label.IndexOf("iOS", StringComparison.OrdinalIgnoreCase) >= 0;
        if ((!android && !ios) || label.IndexOf("Editor", StringComparison.OrdinalIgnoreCase) >= 0)
        {
            EditorUtility.DisplayDialog("PerfZY", "请先在 Unity Profiler 的 Attach to Player 选择目标 Android 或 iOS 开发包。当前连接：" + label, "确定");
            return;
        }
        foreach (string dir in Directory.GetDirectories(Path.GetTempPath(), "perfzy-unity-*"))
        {
            string file = Path.Combine(dir, "request.json");
            if (!File.Exists(file) || File.Exists(Path.Combine(dir, "claimed")) ||
                File.Exists(Path.Combine(dir, "stop")) || (DateTime.UtcNow - File.GetLastWriteTimeUtc(file)).TotalSeconds > 120) continue;
            Request candidate;
            try { candidate = JsonUtility.FromJson<Request>(File.ReadAllText(file)); }
            catch (Exception) { continue; }
            if (candidate == null || candidate.seconds < 1 || candidate.platform != (android ? "android" : "ios")) continue;
            if (!EditorUtility.DisplayDialog("PerfZY · 核对所选 Player",
                "PerfZY 设备：" + candidate.device + "\n目标应用：" + candidate.target +
                "\nUnity Player：" + label + "\n录制 " + candidate.seconds + " 秒。", "开始录制", "跳过")) continue;
            try
            {
                using (new FileStream(Path.Combine(dir, "claimed"), FileMode.CreateNew, FileAccess.Write)) {}
            }
            catch (IOException) { continue; }
            directory = dir;
            try
            {
                request = candidate; player = label; connection = id;
                count = missed = 0; history.Clear(); names.Clear();
                beforeStart = ProfilerDriver.lastFrameIndex; nextFrame = Math.Max(0, beforeStart + 1);
                writer = new StreamWriter(Path.Combine(dir, "capture.pzyunity"), false, Utf8);
                writer.WriteLine("PerfZY Unity Profiler 1");
                ProfilerDriver.enabled = true;
                ownRecording = true;
                started = nextPreview = EditorApplication.timeSinceStartup;
                Atomic("started.json", JsonUtility.ToJson(new Result { player = player }));
                EditorApplication.update += Tick;
                AssemblyReloadEvents.beforeAssemblyReload += OnClosing;
                EditorApplication.quitting += OnClosing;
            }
            catch (Exception e) { Finish(e.Message); }
            return;
        }
        EditorUtility.DisplayDialog("PerfZY", "没有匹配的待录请求。请在 PerfZY 选择同一设备、Unity 引擎分析，然后点击开始录制。", "确定");
    }

    private static void Atomic(string name, string text)
    {
        string final = Path.Combine(directory, name), pending = final + ".tmp";
        File.WriteAllText(pending, text, Utf8);
        if (File.Exists(final)) File.Replace(pending, final, null);
        else File.Move(pending, final);
    }

    private static void Tick()
    {
        try
        {
            if (!Directory.Exists(directory) || ProfilerDriver.connectedProfiler != connection || !ProfilerDriver.enabled)
            { Finish("Unity Player 连接或录制提前结束。"); return; }
            int first = ProfilerDriver.firstFrameIndex, last = ProfilerDriver.lastFrameIndex;
            // Some editor versions clear frame indices on starting a new recording.
            if (beforeStart >= 0 && last < beforeStart) nextFrame = Math.Max(0, first);
            beforeStart = last;
            if (first > nextFrame) { missed += first - nextFrame; nextFrame = first; }
            for (; nextFrame <= last; nextFrame++)
            {
                var frame = new Preview();
                bool valid = PerfZYProfileExport.WriteFrame(writer, nextFrame, request.events, (name, ms) => {
                    names.Add(name);
                    double previous; frame.totals.TryGetValue(name, out previous);
                    frame.totals[name] = previous + ms;
                }, out frame.start, out frame.duration);
                if (!valid) { missed++; continue; }
                if (count == 0) firstFrameTime = frame.start;
                frame.start -= firstFrameTime;
                count++;
                history.Enqueue(frame);
                if (history.Count > 120) history.Dequeue();
            }
            double now = EditorApplication.timeSinceStartup;
            if (now >= nextPreview && history.Count > 0)
            {
                nextPreview = now + .35;
                try { PreviewFile(); } catch (IOException) { /* retry on the next refresh */ }
            }
            if (now - started >= request.seconds || File.Exists(Path.Combine(directory, "stop"))) Finish("");
        }
        catch (Exception e) { Finish(e.Message); }
    }

    private static void PreviewFile()
    {
        string watch = Path.Combine(directory, "watch.txt");
        string[] watched = File.Exists(watch) ? File.ReadAllLines(watch) : new string[0];
        var text = new StringBuilder();
        foreach (string key in names) text.Append("N\t").AppendLine(Clean(key));
        foreach (string key in watched) text.Append("W\t").AppendLine(Clean(key));
        foreach (Preview frame in history)
        {
            text.Append("F\t").Append(frame.start.ToString("R", Numbers)).Append('\t').Append(frame.duration.ToString("R", Numbers));
            foreach (string key in watched) { double value; frame.totals.TryGetValue(key, out value); text.Append('\t').Append(value.ToString("R", Numbers)); }
            text.AppendLine();
        }
        Atomic("preview.tsv", text.ToString());
    }

    private static string Clean(string s) { return s.Replace('\r', ' ').Replace('\n', ' ').Replace('\t', ' '); }
    private static void OnClosing() { Finish("Unity 编辑器关闭或重新编译，提前保存。"); }

    private static void Finish(string note)
    {
        if (directory == null) return;
        EditorApplication.update -= Tick;
        AssemblyReloadEvents.beforeAssemblyReload -= OnClosing;
        EditorApplication.quitting -= OnClosing;
        try
        {
            if (ownRecording && ProfilerDriver.connectedProfiler == connection) ProfilerDriver.enabled = false;
            if (writer != null) writer.Dispose();
            if (Directory.Exists(directory))
                Atomic("result.json", JsonUtility.ToJson(new Result { player = player, note = note,
                    frames = count, missed = missed, duration = EditorApplication.timeSinceStartup - started }));
        }
        catch (Exception e) { Debug.LogError("PerfZY: " + e.Message); }
        finally { directory = null; writer = null; ownRecording = false; history.Clear(); names.Clear(); }
    }
}
#endif

