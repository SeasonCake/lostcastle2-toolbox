namespace LC2ToolboxFeatures.Modules;

internal interface IBuiltinModule
{
    string Name { get; }
    void OnUpdate(ToolboxSettings settings, float unscaledDeltaTime);
    void OnLateUpdate(ToolboxSettings settings, float unscaledDeltaTime);
    void OnGui(ToolboxSettings settings);
    void OnDisableModule();
}
