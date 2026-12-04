#pragma once

#include "Commandlets/Commandlet.h"
#include "PerfZYExportCommandlet.generated.h"

UCLASS()
class UPerfZYExportCommandlet : public UCommandlet
{
    GENERATED_BODY()
public:
    UPerfZYExportCommandlet();
    virtual int32 Main(const FString& Params) override;
};
