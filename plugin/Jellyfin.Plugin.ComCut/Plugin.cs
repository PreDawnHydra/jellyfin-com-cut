using Jellyfin.Plugin.ComCut.Configuration;
using MediaBrowser.Common.Configuration;
using MediaBrowser.Common.Plugins;
using MediaBrowser.Controller;
using MediaBrowser.Controller.MediaSegments;
using MediaBrowser.Controller.Plugins;
using MediaBrowser.Model.Plugins;
using MediaBrowser.Model.Serialization;
using Microsoft.Extensions.DependencyInjection;

namespace Jellyfin.Plugin.ComCut;

/// <summary>Shows the commercials found by the Com-Cut scanner as skippable segments.</summary>
public class Plugin : BasePlugin<PluginConfiguration>, IHasWebPages
{
    public Plugin(IApplicationPaths paths, IXmlSerializer serializer)
        : base(paths, serializer)
    {
        Instance = this;
    }

    public static Plugin? Instance { get; private set; }

    public override string Name => "Com-Cut";

    public override string Description => "Skip commercials in recordings.";

    public override Guid Id => Guid.Parse("5b0f3a4e-8c55-4f0a-9f5e-0c7a1d2b6e93");

    public IEnumerable<PluginPageInfo> GetPages() =>
    [
        new PluginPageInfo { Name = Name, EmbeddedResourcePath = $"{GetType().Namespace}.Configuration.config.html" },
    ];
}

/// <summary>Registers the plugin's parts with Jellyfin.</summary>
public class ServiceRegistrator : IPluginServiceRegistrator
{
    public void RegisterServices(IServiceCollection services, IServerApplicationHost host)
    {
        services.AddSingleton<ScannerClient>();
        services.AddSingleton<SegmentCache>();
        services.AddSingleton<Recordings>();
        services.AddSingleton<IMediaSegmentProvider, SegmentProvider>();
        services.AddHostedService<Updater>();
    }
}
