using System.Net.Http.Json;
using System.Net.NetworkInformation;
using System.Net.Sockets;
using System.Text;
using System.Text.Json;
using Microsoft.Extensions.Logging;

namespace Jellyfin.Plugin.ComCut;

public sealed record Span(double Start, double End);

public sealed record SegmentsReply(bool Known, bool Ready, IReadOnlyList<Span> Segments);

/// <summary>How early recordings start and how late they stop. By hand: set at the scanner itself, which then counts.</summary>
public sealed record Padding(double Pre, double Post, bool ByHand);

public sealed record ChangesReply(string Library, long Revision, IReadOnlyList<string> Paths, Padding? Padding);

public sealed record StatusReply(string? App, string Version, bool FolderOk, string? FolderProblem, int Recordings, int Waiting, int Failed, Padding? Padding);

/// <summary>Talks to the Com-Cut scanner, and finds it if no address is set.</summary>
public sealed class ScannerClient(ILogger<ScannerClient> logger) : IDisposable
{
    private const int Port = 8099;

    private static readonly JsonSerializerOptions _json = new(JsonSerializerDefaults.Web) { PropertyNamingPolicy = JsonNamingPolicy.SnakeCaseLower };
    private readonly HttpClient _http = new(new SocketsHttpHandler { ConnectTimeout = TimeSpan.FromSeconds(3), AllowAutoRedirect = false })
    {
        Timeout = TimeSpan.FromSeconds(10),
    };

    private volatile string? _found;
    private volatile bool _answers;

    /// <summary>Gets a value indicating whether the address is found automatically rather than set.</summary>
    public static bool Automatic => Plugin.Instance!.Configuration.ScannerUrl.Trim().Length == 0;

    public async Task<SegmentsReply> GetSegments(string path, long size, CancellationToken token)
    {
        // Jellyfin asks about every video it has. Without a scanner it must not wait for each of them.
        if (!_answers || (Automatic ? _found : Clean(Plugin.Instance!.Configuration.ScannerUrl)) is not { } address)
        {
            throw new HttpRequestException("The scanner does not answer.");
        }

        try
        {
            return await Get<SegmentsReply>(address, $"api/segments?path={Uri.EscapeDataString(path)}&size={size}", token).ConfigureAwait(false);
        }
        catch (Exception) when (!token.IsCancellationRequested)
        {
            _answers = false;
            throw;
        }
    }

    public async Task<ChangesReply> GetChanges(long since, CancellationToken token)
    {
        try
        {
            var reply = await Get<ChangesReply>(await Locate(token).ConfigureAwait(false), $"api/changes?since={since}", token).ConfigureAwait(false);
            _answers = true;
            return reply;
        }
        catch (Exception) when (!token.IsCancellationRequested)
        {
            _answers = false;
            _found = null;
            throw;
        }
    }

    public Task<StatusReply> GetStatus(string address, CancellationToken token) => Get<StatusReply>(address, "api/status", token);

    /// <summary>Tells the scanner which padding Jellyfin uses.</summary>
    public async Task SetPadding(double pre, double post, CancellationToken token)
    {
        using var request = new HttpRequestMessage(HttpMethod.Put, new Uri($"{await Locate(token).ConfigureAwait(false)}/api/padding"))
        {
            // Not JsonContent: that leaves out the length, which the scanner needs.
            Content = new StringContent(JsonSerializer.Serialize(new { pre, post }), Encoding.UTF8, "application/json"),
        };
        request.Headers.Add("X-ComCut", "1");
        request.Headers.ConnectionClose = true;
        using var reply = await _http.SendAsync(request, token).ConfigureAwait(false);
        reply.EnsureSuccessStatusCode();
    }

    /// <summary>The scanner's address: the one that was set, or else the first likely place where one answers.</summary>
    public async Task<string> Locate(CancellationToken token)
    {
        if (!Automatic)
        {
            return Clean(Plugin.Instance!.Configuration.ScannerUrl);
        }

        if (_found is { } known)
        {
            return known;
        }

        var tries = LikelyAddresses().Distinct().Select(address => (Address: address, Scanner: IsScanner(address, token))).ToList();
        foreach (var (address, scanner) in tries)
        {
            if (await scanner.ConfigureAwait(false))
            {
                logger.LogInformation("Found the Com-Cut scanner at {Address}", address);
                return _found = address;
            }
        }

        token.ThrowIfCancellationRequested();
        throw new HttpRequestException("no scanner was found");
    }

    public static string Clean(string address)
    {
        address = address.Trim().TrimEnd('/');
        return address.Contains("://", StringComparison.Ordinal) ? address : "http://" + address;
    }

    public void Dispose() => _http.Dispose();

    /// <summary>The same Docker network, the same computer, or the computer that runs Jellyfin's container.</summary>
    private static IEnumerable<string> LikelyAddresses()
    {
        yield return $"http://comcut:{Port}";
        yield return $"http://com-cut:{Port}";
        yield return $"http://localhost:{Port}";
        yield return $"http://host.docker.internal:{Port}";
        if (!File.Exists("/.dockerenv") && !File.Exists("/run/.containerenv"))
        {
            yield break; // outside a container the gateway is somebody's router
        }

        foreach (var gateway in NetworkInterface.GetAllNetworkInterfaces().SelectMany(n => n.GetIPProperties().GatewayAddresses))
        {
            if (gateway.Address.AddressFamily == AddressFamily.InterNetwork)
            {
                yield return $"http://{gateway.Address}:{Port}";
            }
        }
    }

    private async Task<bool> IsScanner(string address, CancellationToken token)
    {
        try
        {
            return (await GetStatus(address, token).ConfigureAwait(false)).App == "com-cut";
        }
        catch (Exception ex)
        {
            logger.LogDebug("No scanner at {Address}: {Reason}", address, ex.Message);
            return false;
        }
    }

    private async Task<T> Get<T>(string address, string query, CancellationToken token) =>
        await _http.GetFromJsonAsync<T>(new Uri($"{address}/{query}"), _json, token).ConfigureAwait(false)
            ?? throw new HttpRequestException("The scanner sent an empty answer.");
}
