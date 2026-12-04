#include "PerfZYExportCommandlet.h"

#include "HAL/FileManager.h"
#include "Misc/Base64.h"
#include "Misc/Parse.h"
#include "Modules/ModuleManager.h"
#include "TraceServices/AnalysisService.h"
#include "TraceServices/ITraceServicesModule.h"
#include "TraceServices/Model/AnalysisSession.h"
#include "TraceServices/Model/ContextSwitches.h"
#include "TraceServices/Model/Diagnostics.h"
#include "TraceServices/Model/Frames.h"
#include "TraceServices/Model/Log.h"
#include "TraceServices/Model/Screenshot.h"
#include "TraceServices/Model/StackSamples.h"
#include "TraceServices/Model/Threads.h"
#include "TraceServices/Model/TimingProfiler.h"
#include "PerfZYLive.h"

using namespace TraceServices;

namespace
{
void Line(FArchive& Output, const FString& Text)
{
    FTCHARToUTF8 Bytes(*Text);
    Output.Serialize((void*)Bytes.Get(), Bytes.Length());
    uint8 LF = '\n';
    Output.Serialize(&LF, 1);
}

FString Label(const TCHAR* Text)
{
    return FString(Text ? Text : TEXT("")).Replace(TEXT("\t"), TEXT(" ")).Replace(TEXT("\r"), TEXT(" ")).Replace(TEXT("\n"), TEXT(" "));
}

bool ClosedInterval(double Begin, double End, double Limit)
{
    return FMath::IsFinite(Begin) && Begin >= 0 && End > Begin && End <= Limit + 0.000001;
}

void Events(FArchive& File, const IAnalysisSession& Session, double Limit)
{
    const auto* Timing = ReadTimingProfilerProvider(Session);
    const auto* Switches = ReadContextSwitchesProvider(Session);
    const auto& Samples = ReadStackSamplesProvider(Session);
    const auto& Threads = ReadThreadProvider(Session);
    TSet<uint32> WrittenTimers;
    Threads.EnumerateThreads([&](const FThreadInfo& Thread)
    {
        uint32 SystemId = 0;
        if (Switches) Switches->GetSystemThreadId(Thread.Id, SystemId);
        Line(File, FString::Printf(TEXT("T\t%u\t%u\t%s"), Thread.Id, SystemId, *Label(Thread.Name)));
        uint32 Index;
        if (Timing && Timing->GetCpuThreadTimelineIndex(Thread.Id, Index))
        {
            Timing->ReadTimers([&](const ITimingProfilerTimerReader& Timers)
            {
                Timing->ReadTimeline(Index, [&](const ITimingProfilerProvider::Timeline& Track)
                {
                    Track.EnumerateEvents(0, Limit, [&](double Begin, double End, uint32 Depth, const FTimingProfilerEvent& Event)
                    {
                        if (ClosedInterval(Begin, End, Limit))
                        {
                            const auto* Timer = Timers.GetTimer(Event.TimerIndex);
                            if (Timer)
                            {
                                if (!WrittenTimers.Contains(Timer->Id))
                                {
                                    WrittenTimers.Add(Timer->Id);
                                    Line(File, FString::Printf(TEXT("N\t%u\t%s"), Timer->Id, *Label(Timer->Name)));
                                }
                                Line(File, FString::Printf(TEXT("E\t%.9f\t%.9f\t%u\t%u\t%u"), Begin, End, Thread.Id, Timer->Id, Depth));
                            }
                        }
                        return EEventEnumerate::Continue;
                    });
                });
            });
        }
        const auto* Stacks = SystemId ? Samples.GetStackSamples(SystemId) : nullptr;
        for (uint64 I = 0; Stacks && I < Stacks->Num(); ++I)
        {
            const auto& Stack = (*Stacks)[I];
            if (!Stack.Count || !Stack.Addresses) continue;
            FString Addresses;
            for (uint32 J = 0; J < Stack.Count; ++J)
                Addresses += FString::Printf(TEXT("\t0x%llx"), static_cast<unsigned long long>(Stack.Addresses[J]));
            Line(File, FString::Printf(TEXT("K\t%.9f\t%u%s"), Stack.Time, Thread.Id, *Addresses));
        }
    });
    if (Switches && Switches->HasData())
    {
        Switches->EnumerateCpuCores([&](const FCpuCoreInfo& Core)
        {
            Switches->EnumerateCpuCoreEvents(Core.CoreNumber, 0, Limit, [&](const FCpuCoreEvent& Run)
            {
                if (ClosedInterval(Run.Start, Run.End, Limit))
                    Line(File, FString::Printf(TEXT("C\t%.9f\t%.9f\t%u\t%u"), Run.Start, Run.End, Core.CoreNumber, Run.SystemThreadId));
                return EContextSwitchEnumerationResult::Continue;
            });
        });
    }
}
}

UPerfZYExportCommandlet::UPerfZYExportCommandlet()
{
    IsClient = false;
    IsServer = false;
    IsEditor = true;
    LogToConsole = false;
}

int32 UPerfZYExportCommandlet::Main(const FString& Params)
{
    FString Input, Output;
    if (!FParse::Value(*Params, TEXT("Input="), Input)) return 2;
    auto& Module = FModuleManager::LoadModuleChecked<ITraceServicesModule>("TraceServices");
    FString Preview;
    if (FParse::Value(*Params, TEXT("Preview="), Preview))
        return PerfZYLive(*Module.GetAnalysisService(), Input, Preview);
    if (!FParse::Value(*Params, TEXT("Output="), Output)) return 2;
    auto Session = Module.GetAnalysisService()->Analyze(*Input);
    if (!Session.IsValid() || !Session->IsAnalysisComplete()) return 3;
    FAnalysisSessionReadScope Lock(*Session);
    const double Limit = Session->GetDurationSeconds();
    TUniquePtr<FArchive> File(IFileManager::Get().CreateFileWriter(*Output));
    if (!File) return 4;
    Line(*File, TEXT("PerfZY UE TraceServices 1"));
    const auto* Diagnostics = ReadDiagnosticsProvider(*Session);
    if (Diagnostics && Diagnostics->IsSessionInfoAvailable())
        Line(*File, TEXT("P\t") + Label(*Diagnostics->GetSessionInfo().Platform));
    const auto& Frames = ReadFrameProvider(*Session);
    for (ETraceFrameType Kind : {TraceFrameType_Game, TraceFrameType_Rendering})
    {
        Frames.EnumerateFrames(Kind, uint64(0), Frames.GetFrameCount(Kind), [&](const TraceServices::FFrame& Frame)
        {
            if (ClosedInterval(Frame.StartTime, Frame.EndTime, Limit))
                Line(*File, FString::Printf(TEXT("F\t%.9f\t%.9f\t%llu\t%d"), Frame.StartTime, Frame.EndTime,
                                           static_cast<unsigned long long>(Frame.Index), int(Kind)));
        });
    }
    Events(*File, *Session, Limit);
    const auto& Screens = ReadScreenshotProvider(*Session);
    ReadLogProvider(*Session).EnumerateMessages(0, Limit, [&](const FLogMessageInfo& Msg)
    {
        if (Msg.Category && Msg.Category->Name && FCString::Strcmp(Msg.Category->Name, TEXT("Screenshot")) == 0)
        {
            const auto Image = Screens.GetScreenshot(Msg.Line);
            if (Image && Image->Size && Image->Data.Num() == int64(Image->Size))
                Line(*File, FString::Printf(TEXT("I\t%.9f\t%s"), Image->Timestamp, *FBase64::Encode(Image->Data)));
        }
    });
    Line(*File, TEXT("Done"));
    return File->Close() && !File->IsError() ? 0 : 5;
}

