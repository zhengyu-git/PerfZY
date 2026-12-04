using UnrealBuildTool;
public class PerfZYAnalysis : ModuleRules {
    public PerfZYAnalysis(ReadOnlyTargetRules Target) : base(Target) {
        PCHUsage = PCHUsageMode.UseExplicitOrSharedPCHs;
        PrivatePCHHeaderFile = "PerfZYPch.h";
        PrivateDependencyModuleNames.AddRange(new string[] { "Core", "CoreUObject", "Engine", "TraceServices", "TraceAnalysis", "Json" });
    }
}
