#pragma once
#include "CoreMinimal.h"
namespace TraceServices { class IAnalysisService; }
int32 PerfZYLive(TraceServices::IAnalysisService& Service, const FString& Input, const FString& Preview);
