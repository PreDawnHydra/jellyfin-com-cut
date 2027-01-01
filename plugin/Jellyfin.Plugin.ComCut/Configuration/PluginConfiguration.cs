using MediaBrowser.Model.Plugins;

namespace Jellyfin.Plugin.ComCut.Configuration;

public class PluginConfiguration : BasePluginConfiguration
{
    /// <summary>Gets or sets the address of the Com-Cut scanner. Empty: find it automatically.</summary>
    public string ScannerUrl { get; set; } = string.Empty;
}
