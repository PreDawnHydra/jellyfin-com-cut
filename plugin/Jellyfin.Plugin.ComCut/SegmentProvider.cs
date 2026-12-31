using Jellyfin.Database.Implementations.Enums;
using MediaBrowser.Controller.Entities;
using MediaBrowser.Controller.Library;
using MediaBrowser.Controller.MediaSegments;
using MediaBrowser.Model;
using MediaBrowser.Model.MediaSegments;
using Microsoft.Extensions.Logging;

namespace Jellyfin.Plugin.ComCut;

/// <summary>Gives Jellyfin the commercial breaks of a recording.</summary>
public sealed class SegmentProvider(
    ScannerClient scanner,
    SegmentCache cache,
    ILibraryManager library,
    ILogger<SegmentProvider> logger) : IMediaSegmentProvider
{
    public string Name => "Com-Cut";

    public ValueTask<bool> Supports(BaseItem item) =>
        ValueTask.FromResult(item is Video && item.IsFileProtocol && !string.IsNullOrEmpty(item.Path));

    public async Task<IReadOnlyList<MediaSegmentDto>> GetMediaSegments(MediaSegmentGenerationRequest request, CancellationToken cancellationToken)
    {
        if (library.GetItemById(request.ItemId) is not { Path: { Length: > 0 } path })
        {
            return [];
        }

        IReadOnlyList<Span>? spans;
        try
        {
            var file = new FileInfo(path);
            var reply = await scanner.GetSegments(path, file.Exists ? file.Length : 0, cancellationToken).ConfigureAwait(false);
            if (reply.Known && reply.Ready)
            {
                spans = reply.Segments;
                cache.Set(request.ItemId, spans);
            }
            else
            {
                spans = reply.Known ? cache.Get(request.ItemId) : null;
            }
        }
        catch (Exception ex) when (ex is HttpRequestException or System.Text.Json.JsonException or UriFormatException
            || (ex is OperationCanceledException && !cancellationToken.IsCancellationRequested))
        {
            logger.LogDebug(ex, "The Com-Cut scanner cannot be reached; using what is known about {Path}", path);
            spans = cache.Get(request.ItemId);
            if (spans is null)
            {
                return request.ExistingSegments;
            }
        }

        return (spans ?? []).Select(span => new MediaSegmentDto
        {
            Id = Guid.NewGuid(),
            ItemId = request.ItemId,
            Type = MediaSegmentType.Commercial,
            StartTicks = TimeSpan.FromSeconds(span.Start).Ticks,
            EndTicks = TimeSpan.FromSeconds(span.End).Ticks,
        }).ToList();
    }

    public Task CleanupExtractedData(Guid itemId, CancellationToken cancellationToken)
    {
        cache.Remove(itemId);
        return Task.CompletedTask;
    }
}
