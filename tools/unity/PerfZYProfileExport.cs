// Install in Assets/Editor in the editor used to inspect the player's Profiler capture.
#if UNITY_EDITOR && UNITY_2020_3_OR_NEWER
using System;
using System.Collections.Generic;
using System.IO;
using System.Text;
using UnityEditor;
using UnityEditor.Profiling;
using UnityEditorInternal;
using UnityEngine;

public static class PerfZYProfileExport
{
    [Serializable]
    private sealed class Row
    {
        public string kind, thread, threadName, name;
        public int frame, depth;
        public double start, duration;
    }

    [MenuItem("Tools/PerfZY/Export recorded Profiler frames")]
    public static void Export()
    {
        int first = ProfilerDriver.firstFrameIndex;
        int last = ProfilerDriver.lastFrameIndex;
        if (first < 0 || last < first || ProfilerDriver.enabled)
        {
            EditorUtility.DisplayDialog("PerfZY", "请在 Unity Profiler 记录或加载目标 Player 的数据，并停止录制。", "确定");
            return;
        }
        string path = EditorUtility.SaveFilePanel("导出 Unity Profiler 记录", "", "player", "pzyunity");
        if (string.IsNullOrEmpty(path)) return;
        string temporary = path + "." + Guid.NewGuid().ToString("N") + ".tmp";
        try
        {
            int frames = 0;
            using (var writer = new StreamWriter(temporary, false, new UTF8Encoding(false)))
            {
                writer.WriteLine("PerfZY Unity Profiler 1");
                for (int frame = first; frame <= last; frame++)
                {
                    if (EditorUtility.DisplayCancelableProgressBar("PerfZY", "Frame " + frame,
                            (float)(frame - first) / Math.Max(1, last - first + 1))) return;
                    double start, duration;
                    if (WriteFrame(writer, frame, true, null, out start, out duration)) frames++;
                }
            }
            if (frames == 0) throw new InvalidDataException("记录中没有有效的 CPU 帧。");
            if (File.Exists(path)) File.Replace(temporary, path, null);
            else File.Move(temporary, path);
            Debug.Log("PerfZY 已导出 " + frames + " 帧：" + path);
        }
        catch (Exception error) { EditorUtility.DisplayDialog("PerfZY", error.Message, "确定"); }
        finally
        {
            EditorUtility.ClearProgressBar();
            if (File.Exists(temporary)) File.Delete(temporary);
        }
    }

    public static bool WriteFrame(TextWriter writer, int frame, bool events, Action<string, double> observe,
                                  out double start, out double duration)
    {
        start = duration = 0;
        for (int thread = 0; ; thread++)
        {
            using (var view = ProfilerDriver.GetRawFrameDataView(frame, thread))
            {
                if (!view.valid) break;
                if (thread == 0)
                {
                    start = view.frameStartTimeMs;
                    duration = view.frameTimeMs;
                    if (duration <= 0) return false;
                    writer.WriteLine(JsonUtility.ToJson(new Row { kind = "frame", frame = frame,
                        start = start, duration = duration }));
                    if (!events) break;
                }
                WriteSamples(writer, view, start, start + duration, observe);
            }
        }
        return duration > 0;
    }

    private static void WriteSamples(TextWriter writer, RawFrameDataView view, double begin, double end,
                                     Action<string, double> observe)
    {
        var ends = new Stack<int>();
        var row = new Row { kind = "event", thread = view.threadId.ToString(), threadName = view.threadName };
        for (int i = 0; i < view.sampleCount; i++)
        {
            while (ends.Count > 0 && i >= ends.Peek()) ends.Pop();
            row.depth = ends.Count;
            row.duration = view.GetSampleTimeMs(i);
            if (row.duration > 0)
            {
                row.start = view.GetSampleStartTimeMs(i);
                row.name = view.GetSampleName(i);
                writer.WriteLine(JsonUtility.ToJson(row));
                if (observe != null)
                    observe(row.name, Math.Max(0, Math.Min(row.start + row.duration, end) - Math.Max(row.start, begin)));
            }
            int descendants = view.GetSampleChildrenCountRecursive(i);
            if (descendants > 0) ends.Push(i + descendants + 1);
        }
    }
}
#endif
