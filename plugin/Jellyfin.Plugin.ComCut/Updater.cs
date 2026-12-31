using Jellyfin.Data.Enums;
using MediaBrowser.Controller.Entities;
using MediaBrowser.Controller.Library;
using MediaBrowser.Controller.MediaSegments;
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
    ILogger<Updater> logger) : BackgroundService
{
    private static readonly TimeSpan _pause = TimeSpan.FromMinutes(1);

    // Recordings the scanner finished before Jellyfin added them to a library.
    private readonly Dictionary<string, DateTime> _notYetInLibrary = [];
    private string? _library;
    private long _revision;
    private bool _reachable = true;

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
        var videos = library.GetItemList(new InternalItemsQuery
        {
            MediaTypes = [MediaType.Video],
            IsFolder = false,
            IsVirtualItem = false,
            Recursive = true,
        });
        foreach (var path in _notYetInLibrary.Keys.ToList())
        {
            var matches = videos.Where(v => v.Path is not null && v.Path.Replace('\\', '/').EndsWith("/" + path, StringComparison.Ordinal)).ToList();
            foreach (var item in matches)
            {
                // Not forced: that would also wipe the markers of other plugins first.
                await segments.RunSegmentPluginProviders(item, library.GetLibraryOptions(item), false, token).ConfigureAwait(false);
                logger.LogInformation("Updated the commercials of {Name}", item.Name);
            }

            if (matches.Count > 0 || DateTime.UtcNow - _notYetInLibrary[path] > TimeSpan.FromDays(2))
            {
                _notYetInLibrary.Remove(path);
            }
        }
    }
}
