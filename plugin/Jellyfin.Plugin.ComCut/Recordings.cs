using Jellyfin.Data.Enums;
using MediaBrowser.Controller.Entities;
using MediaBrowser.Controller.Library;

namespace Jellyfin.Plugin.ComCut;

/// <summary>Finds the scanner's recordings in Jellyfin's libraries.</summary>
public sealed class Recordings(ILibraryManager library)
{
    /// <summary>
    /// The library items for each of the scanner's paths. The two usually see the same folder under different
    /// names, so the file and the folder it is in have to match. The scanner has the last word when it is
    /// asked for the breaks: it compares more of the path, and the size.
    /// </summary>
    public ILookup<string, BaseItem> Find(IEnumerable<string> paths)
    {
        var videos = library.GetItemList(new InternalItemsQuery
        {
            MediaTypes = [MediaType.Video],
            IsFolder = false,
            IsVirtualItem = false,
            Recursive = true,
        }).Where(v => !string.IsNullOrEmpty(v.Path)).ToList();
        var inFolder = videos.ToLookup(v => Tail(v.Path, 2), StringComparer.Ordinal);
        var byName = videos.ToLookup(v => Tail(v.Path, 1), StringComparer.Ordinal);
        return paths
            .SelectMany(path => (path.Contains('/', StringComparison.Ordinal) ? inFolder[Tail(path, 2)] : byName[path]).Select(item => (path, item)))
            .ToLookup(x => x.path, x => x.item, StringComparer.Ordinal);
    }

    private static string Tail(string path, int parts) =>
        string.Join('/', path.Replace('\\', '/').Split('/', StringSplitOptions.RemoveEmptyEntries).TakeLast(parts));
}
