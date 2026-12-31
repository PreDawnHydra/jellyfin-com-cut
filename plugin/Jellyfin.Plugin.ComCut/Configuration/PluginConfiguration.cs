using MediaBrowser.Model.Plugins;

namespace Jellyfin.Plugin.ComCut.Configuration;

public class PluginConfiguration : BasePluginConfiguration
{
    /// <summary>Gets or sets the address of the Com-Cut scanner.</summary>
    public string ScannerUrl { get; set; } = "http://comcut:8099";
}
