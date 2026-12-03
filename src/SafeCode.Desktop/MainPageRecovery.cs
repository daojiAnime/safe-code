namespace SafeCode.Desktop;

internal enum MainPageAction { None, Reload, ShowError }

internal sealed class MainPageRecovery
{
    private bool pending;
    private bool retried;
    private bool errorShown;

    public void Failed() => pending = true;
    public void Loaded() => pending = false;

    public void WindowShown()
    {
        retried = false;
        errorShown = false;
    }

    public MainPageAction Next(bool visible)
    {
        if (!pending || !visible) return MainPageAction.None;
        if (!retried)
        {
            pending = false;
            retried = true;
            return MainPageAction.Reload;
        }
        if (errorShown) return MainPageAction.None;
        errorShown = true;
        return MainPageAction.ShowError;
    }
}
