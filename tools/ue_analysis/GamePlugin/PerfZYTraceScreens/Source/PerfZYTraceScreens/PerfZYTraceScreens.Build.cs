using UnrealBuildTool;

public class PerfZYTraceScreens : ModuleRules
{
    public PerfZYTraceScreens(ReadOnlyTargetRules Target) : base(Target)
    {
        PCHUsage = PCHUsageMode.UseExplicitOrSharedPCHs;
        PrivatePCHHeaderFile = "Private/TraceScreensPch.h";
        PrivateDependencyModuleNames.AddRange(new[] { "Core", "CoreUObject", "Engine", "TraceLog" });
    }
}

