using System.Net.Http.Json;
using System.Text.Json;

namespace Jellyfin.Plugin.ComCut;

public sealed record Span(double Start, double End);

public sealed record SegmentsReply(bool Known, bool Ready, IReadOnlyList<Span> Segments);

public sealed record ChangesReply(string Library, long Revision, IReadOnlyList<string> Paths);

/// <summary>Talks to the Com-Cut scanner.</summary>
public sealed class ScannerClient : IDisposable
{
    private static readonly JsonSerializerOptions _json = new(JsonSerializerDefaults.Web);
    private readonly HttpClient _http = new() { Timeout = TimeSpan.FromSeconds(10) };

    public Task<SegmentsReply> GetSegments(string path, long size, CancellationToken token) =>
        Get<SegmentsReply>($"api/segments?path={Uri.EscapeDataString(path)}&size={size}", token);

    public Task<ChangesReply> GetChanges(long since, CancellationToken token) =>
        Get<ChangesReply>($"api/changes?since={since}", token);

    public void Dispose() => _http.Dispose();

    private async Task<T> Get<T>(string query, CancellationToken token)
    {
        var address = Plugin.Instance!.Configuration.ScannerUrl.TrimEnd('/');
        return await _http.GetFromJsonAsync<T>(new Uri($"{address}/{query}"), _json, token).ConfigureAwait(false)
            ?? throw new HttpRequestException("The scanner sent an empty answer.");
    }
}
