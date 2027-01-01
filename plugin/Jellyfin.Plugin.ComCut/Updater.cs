using System.Net;
using MediaBrowser.Common.Configuration;
using MediaBrowser.Controller.Configuration;
using MediaBrowser.Controller.Entities;
using MediaBrowser.Controller.Library;
using MediaBrowser.Controller.MediaSegments;
using MediaBrowser.Controller.Providers;
using MediaBrowser.Model.IO;
using MediaBrowser.Model.LiveTv;
using Microsoft.Extensions.Hosting;
using Microsoft.Extensions.Logging;

namespace Jellyfin.Plugin.ComCut;

/// <summary>
/// Asks the scanner once a minute what is new and has Jellyfin fetch just those recordings, so
/// markers appear without waiting for a library scan or the nightly task.
/// </summary>
public sealed class Updater(
    ScannerClient scanner,
    ILibraryManager library,
    IMediaSegmentManager segments,
    Recordings recordings,
    IServerConfigurationManager configuration,
    IProviderManager providers,
    IFileSystem files,
    ILogger<Updater> logger) : BackgroundService
{
    private static readonly TimeSpan _pause = TimeSpan.FromMinutes(1);

    // Recordings the scanner finished before Jellyfin added them to a library.
    private readonly Dictionary<string, DateTime> _notYetInLibrary = [];
    private string? _library;
    private long _revision;
    private bool _reachable = true;
    private bool _paddingFailed;

    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        using var timer = new PeriodicTimer(_pause);
        try
        {
            do
            {
                await Round(stoppingToken).ConfigureAwait(false);
            }
            while (await timer.WaitForNextTickAsync(stoppingToken).ConfigureAwait(false));
        }
        catch (OperationCanceledException) when (stoppingToken.IsCancellationRequested)
        {
            // Jellyfin is shutting down.
        }
    }

    private async Task Round(CancellationToken token)
    {
        try
        {
            var changes = await scanner.GetChanges(_revision, token).ConfigureAwait(false);
            if (changes.Library != _library)
            {
                // Another scanner, or one that started over with fresh data: its revisions are unrelated.
                changes = await scanner.GetChanges(0, token).ConfigureAwait(false);
            }

            if (!_reachable)
            {
                logger.LogInformation("The Com-Cut scanner is back");
                _reachable = true;
            }

            await TellPadding(changes.Padding, token).ConfigureAwait(false);
            foreach (var path in changes.Paths)
            {
                _notYetInLibrary[path] = DateTime.UtcNow;
            }

            if (_notYetInLibrary.Count > 0)
            {
                await Update(token).ConfigureAwait(false);
            }

            _revision = changes.Revision;
            _library = changes.Library;
        }
        catch (Exception ex) when (!token.IsCancellationRequested)
        {
            if (_reachable)
            {
                logger.LogWarning("The Com-Cut scanner cannot be used right now ({Reason}). Known markers stay in place", ex.Message);
                _reachable = false;
            }
        }
    }

    private async Task Update(CancellationToken token)
    {
        var found = recordings.Find(_notYetInLibrary.Keys);
        foreach (var path in _notYetInLibrary.Keys.ToList())
        {
            foreach (var item in found[path])
            {
                // Not forced: that would also wipe the markers of other plugins first.
                await segments.RunSegmentPluginProviders(item, library.GetLibraryOptions(item), false, token).ConfigureAwait(false);
                logger.LogInformation("Updated the commercials of {Name}", item.Name);
                RefreshIfReplaced(item);
            }

            if (found.Contains(path) || DateTime.UtcNow - _notYetInLibrary[path] > TimeSpan.FromDays(2))
            {
                _notYetInLibrary.Remove(path);
            }
        }
    }

    /// <summary>After breaks were deleted from the file, Jellyfin still has the old length, chapters and preview pictures.</summary>
    private void RefreshIfReplaced(BaseItem item)
    {
        var file = new FileInfo(item.Path);
        if (file.Exists && item.Size is > 0 && item.Size != file.Length)
        {
            var options = new MetadataRefreshOptions(new DirectoryService(files))
            {
                MetadataRefreshMode = MetadataRefreshMode.FullRefresh,
                RegenerateTrickplay = true,
            };
            providers.QueueRefresh(item.Id, options, RefreshPriority.High);
            logger.LogInformation("The file of {Name} has changed, refreshing it", item.Name);
        }
    }

    /// <summary>The minutes before and after a program are set in Jellyfin, and the scanner needs to know them.</summary>
    private async Task TellPadding(Padding? known, CancellationToken token)
    {
        if (known is { ByHand: true })
        {
            return;
        }

        try
        {
            var options = configuration.GetConfiguration<LiveTvOptions>("livetv");
            var (pre, post) = (Math.Clamp(options.PrePaddingSeconds, 0, 7200), Math.Clamp(options.PostPaddingSeconds, 0, 7200));
            if (known is null || known.Pre != pre || known.Post != post)
            {
                await scanner.SetPadding(pre, post, token).ConfigureAwait(false);
                logger.LogInformation("Told the scanner that recordings start {Pre} s early and stop {Post} s late", pre, post);
            }
        }
        catch (HttpRequestException ex) when (ex.StatusCode == HttpStatusCode.NotFound)
        {
            logger.LogDebug("This scanner is too old to be told about the padding");
        }
        catch (Exception ex) when (!token.IsCancellationRequested)
        {
            // The breaks matter more, so this is no reason to stop.
            if (!_paddingFailed)
            {
                logger.LogWarning("Could not tell the scanner how early and late recordings run ({Reason})", ex.Message);
                _paddingFailed = true;
            }
        }
    }
}
