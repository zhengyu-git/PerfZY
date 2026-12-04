#include "Containers/Ticker.h"
#include "Engine/Engine.h"
#include "Misc/CommandLine.h"
#include "Misc/Parse.h"
#include "Modules/ModuleManager.h"
#include "ProfilingDebugging/MiscTrace.h"
#include "ProfilingDebugging/TraceScreenshot.h"
#include "Trace/Trace.h"

class FPerfZYTraceScreens final : public IModuleInterface
{
public:
    void StartupModule() override
    {
#if MISCTRACE_ENABLED
        if (FParse::Param(FCommandLine::Get(), TEXT("PerfZYTraceScreens")))
        {
            Timer = FTSTicker::GetCoreTicker().AddTicker(FTickerDelegate::CreateLambda([](float)
            {
                if (GEngine && GEngine->GameViewport && UE::Trace::IsTracing() && FMiscTrace::ShouldTraceScreenshot())
                {
                    FTraceScreenshot::RequestScreenshot(TEXT("PerfZY"), false);
                }
                return true;
            }), 2.0f);
        }
#endif
    }

    void ShutdownModule() override
    {
        if (Timer.IsValid())
        {
            FTSTicker::GetCoreTicker().RemoveTicker(Timer);
        }
    }

private:
    FTSTicker::FDelegateHandle Timer;
};

IMPLEMENT_MODULE(FPerfZYTraceScreens, PerfZYTraceScreens)

