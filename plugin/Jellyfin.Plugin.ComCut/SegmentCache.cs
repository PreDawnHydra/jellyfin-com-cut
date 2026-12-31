using System.Collections.Concurrent;
using System.Text.Json;
using Microsoft.Extensions.Logging;

namespace Jellyfin.Plugin.ComCut;

/// <summary>
/// Remembers the last answer for each recording. Jellyfin drops markers a provider no longer
/// returns, so without this a scanner that is briefly offline would cost every marker.
/// </summary>
public sealed class SegmentCache(ILogger<SegmentCache> logger)
{
    private readonly ConcurrentDictionary<Guid, IReadOnlyList<Span>> _memory = new();

    private static string Folder => Path.Combine(Plugin.Instance!.DataFolderPath, "segments");

    public IReadOnlyList<Span>? Get(Guid item)
    {
        if (_memory.TryGetValue(item, out var known))
        {
            return known;
        }

        try
        {
            var stored = JsonSerializer.Deserialize<List<Span>>(File.ReadAllText(FileFor(item)));
            return stored is null ? null : _memory[item] = stored;
        }
        catch (Exception ex) when (ex is IOException or JsonException or UnauthorizedAccessException)
        {
            return null;
        }
    }

    public void Set(Guid item, IReadOnlyList<Span> spans)
    {
        _memory[item] = spans;
        try
        {
            Directory.CreateDirectory(Folder);
            var draft = FileFor(item) + ".tmp";
            File.WriteAllText(draft, JsonSerializer.Serialize(spans));
            File.Move(draft, FileFor(item), true);
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            logger.LogWarning(ex, "Could not remember the commercials of {Item}", item);
        }
    }

    public void Remove(Guid item)
    {
        _memory.TryRemove(item, out _);
        try
        {
            File.Delete(FileFor(item));
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            logger.LogDebug(ex, "Could not forget {Item}", item);
        }
    }

    private static string FileFor(Guid item) => Path.Combine(Folder, $"{item:N}.json");
}
