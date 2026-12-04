#include "PerfZYLive.h"
#include "HAL/FileManager.h"
#include "HAL/PlatformProcess.h"
#include "Misc/FileHelper.h"
#include "Trace/DataStream.h"
#include "TraceServices/AnalysisService.h"
#include "TraceServices/Model/AnalysisSession.h"
#include "TraceServices/Model/Frames.h"
#include "TraceServices/Model/Threads.h"
#include "TraceServices/Model/TimingProfiler.h"

#include <cstdio>
#include <share.h>

using namespace TraceServices;
namespace
{
class FTailTrace final : public UE::Trace::IInDataStream
{
    FString FileName, Done;
    FILE* File = nullptr;
public:
    FTailTrace(const FString& Input, const FString& Marker) : FileName(Input), Done(Marker) {}
    ~FTailTrace() override { if (File) std::fclose(File); }
    int32 Read(void* Data, uint32 Size) override
    {
        // Bounded inactivity also releases the reader after an interrupted host process.
        const double Deadline = FPlatformTime::Seconds() + 100;
        while (FPlatformTime::Seconds() < Deadline)
        {
            if (!File) File = _wfsopen(*FileName, L"rb", _SH_DENYNO);
            if (File)
            {
                std::clearerr(File);
                size_t Count = std::fread(Data, 1, Size, File);
                if (Count) return static_cast<int32>(Count);
                if (std::ferror(File)) return 0;
            }
            if (IFileManager::Get().FileExists(*Done)) return 0;
            FPlatformProcess::Sleep(0.04f);
        }
        return 0;
    }
};

FString Clean(const TCHAR* Text)
{
    return FString(Text ? Text : TEXT("")).Replace(TEXT("\t"), TEXT(" ")).Replace(TEXT("\n"), TEXT(" ")).Replace(TEXT("\r"), TEXT(" "));
}

void Snapshot(const IAnalysisSession& Session, const FString& Destination, const TArray<FString>& Watched)
{
    FString Text;
    {
        FAnalysisSessionReadScope Lock(Session);
        const auto& Frames = ReadFrameProvider(Session);
        const uint64 Count = Frames.GetFrameCount(TraceFrameType_Game);
        const uint64 First = Count > 120 ? Count - 120 : 0;
        TArray<TraceServices::FFrame> Recent;
        Frames.EnumerateFrames(TraceFrameType_Game, First, Count, [&](const TraceServices::FFrame& F)
        {
            if (FMath::IsFinite(F.EndTime) && F.EndTime > F.StartTime && F.EndTime <= Session.GetDurationSeconds() + 1.e-6)
                Recent.Add(F);
        });
        if (Recent.IsEmpty()) return;
        Text = FString::Printf(TEXT("I\t%llu\n"), static_cast<unsigned long long>(Recent.Last().Index));
        TArray<TArray<double>> Metrics;
        for (const FString& Name : Watched)
        {
            Text += TEXT("W\t") + Clean(*Name) + TEXT("\n");
            Metrics.AddDefaulted_GetRef().SetNumZeroed(Recent.Num());
        }
        const auto* Timing = ReadTimingProfilerProvider(Session);
        if (Timing)
        {
            Timing->ReadTimers([&](const ITimingProfilerTimerReader& Reader)
            {
                TMap<uint32, int32> Matching;
                for (uint32 Id = 0; Id < Reader.GetTimerCount(); ++Id)
                {
                    const auto* Timer = Reader.GetTimer(Id);
                    if (!Timer || !Timer->Name) continue;
                    // Names are written once per snapshot, not repeated for every event.
                    Text += TEXT("N\t") + Clean(Timer->Name) + TEXT("\n");
                    int32 Which = Watched.IndexOfByKey(FString(Timer->Name));
                    if (Which != INDEX_NONE) Matching.Add(Timer->Id, Which);
                }
                if (Matching.IsEmpty()) return;
                ReadThreadProvider(Session).EnumerateThreads([&](const FThreadInfo& T)
                {
                    uint32 Index;
                    if (!Timing->GetCpuThreadTimelineIndex(T.Id, Index)) return;
                    Timing->ReadTimeline(Index, [&](const ITimingProfilerProvider::Timeline& Track)
                    {
                        Track.EnumerateEvents(Recent[0].StartTime, Recent.Last().EndTime,
                            [&](double Begin, double End, uint32 Depth, const FTimingProfilerEvent& E)
                        {
                            const auto* Timer = Reader.GetTimer(E.TimerIndex);
                            const int32* Which = Timer ? Matching.Find(Timer->Id) : nullptr;
                            if (Which && FMath::IsFinite(End))
                            {
                                int32 Lo = 0, Hi = Recent.Num();
                                while (Lo < Hi) { int32 Mid = (Lo+Hi)/2; if (Recent[Mid].EndTime <= Begin) Lo = Mid+1; else Hi = Mid; }
                                for (int32 I = Lo; I < Recent.Num() && Recent[I].StartTime < End; ++I)
                                    Metrics[*Which][I] += FMath::Max(0.0, FMath::Min(End, Recent[I].EndTime) - FMath::Max(Begin, Recent[I].StartTime));
                            }
                            return EEventEnumerate::Continue;
                        });
                    });
                });
            });
        }
        for (int32 I = 0; I < Recent.Num(); ++I)
        {
            Text += FString::Printf(TEXT("F\t%.5f\t%.5f"), Recent[I].StartTime*1000, (Recent[I].EndTime-Recent[I].StartTime)*1000);
            for (const auto& Series : Metrics) Text += FString::Printf(TEXT("\t%.5f"), Series[I]*1000);
            Text += TEXT("\n");
        }
    }
    FString Temp = Destination + TEXT(".tmp");
    if (FFileHelper::SaveStringToFile(Text, *Temp, FFileHelper::EEncodingOptions::ForceUTF8WithoutBOM))
        IFileManager::Get().Move(*Destination, *Temp, true, false, false, true);
}
}

int32 PerfZYLive(IAnalysisService& Service, const FString& Input, const FString& Preview)
{
    auto Data = MakeUnique<FTailTrace>(Input, Preview + TEXT(".done"));
    auto Session = Service.StartAnalysis(~0u, *Input, MoveTemp(Data));
    if (!Session.IsValid()) return 3;
    while (!Session->IsAnalysisComplete())
    {
        FString Selection;
        FFileHelper::LoadFileToString(Selection, *(Preview + TEXT(".watch")));
        TArray<FString> Names;
        Selection.ParseIntoArrayLines(Names, true);
        Snapshot(*Session, Preview, Names);
        FPlatformProcess::Sleep(0.6f);
    }
    FString Selection;
    FFileHelper::LoadFileToString(Selection, *(Preview + TEXT(".watch")));
    TArray<FString> Names;
    Selection.ParseIntoArrayLines(Names, true);
    Snapshot(*Session, Preview, Names);
    return 0;
}

