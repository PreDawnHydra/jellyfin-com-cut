using System.Text.Json;
using MediaBrowser.Common.Api;
using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Mvc;

namespace Jellyfin.Plugin.ComCut;

/// <summary>What the settings page shows about the connection.</summary>
public sealed record Report(string? Address, bool Automatic, string? Problem, StatusReply? Scanner = null, int Analysed = 0, int InLibrary = 0);

/// <summary>Lets the settings page check the connection. For administrators only.</summary>
[ApiController]
[Authorize(Policy = Policies.RequiresElevation)]
[Route("ComCut")]
public sealed class StatusController(ScannerClient scanner, Recordings recordings) : ControllerBase
{
    [HttpGet("Status")]
    public async Task<ActionResult<Report>> Get(CancellationToken token)
    {
        var automatic = ScannerClient.Automatic;
        string? used = null;
        try
        {
            used = await scanner.Locate(token).ConfigureAwait(false);
            if (!Uri.TryCreate(used, UriKind.Absolute, out var uri) || (uri.Scheme != Uri.UriSchemeHttp && uri.Scheme != Uri.UriSchemeHttps))
            {
                return new Report(used, automatic, "that is not a web address");
            }

            var status = await scanner.GetStatus(used, token).ConfigureAwait(false);
            if (string.IsNullOrEmpty(status.Version))
            {
                return new Report(used, automatic, "something answers there, but it is not Com-Cut");
            }

            var paths = (await scanner.GetChanges(0, token).ConfigureAwait(false)).Paths;
            return new Report(used, automatic, null, status, paths.Count, recordings.Find(paths).Count);
        }
        catch (JsonException)
        {
            return new Report(used, automatic, "something answers there, but it is not Com-Cut");
        }
        catch (Exception ex) when (ex is HttpRequestException or UriFormatException || (ex is OperationCanceledException && !token.IsCancellationRequested))
        {
            return new Report(used, automatic, ex is OperationCanceledException ? "no answer" : ex.Message);
        }
    }
}
