using System.Text.Json;
using System.Text.Json.Nodes;
using Anemo.Desktop.Core.Commands;
using Anemo.Desktop.Core.Protocol;

namespace Anemo.Desktop.Core.CodeJobs;

/// <summary>
/// The images a job looked at (device-contracts.md §7.9, code-sessions.md §18, 1.14.0): a
/// screenshot Claude Code opened with Read, one an MCP tool answered with, a file OpenCode or
/// Antigravity read. What is sent of a job's events has no room for them
/// (<see cref="EventTrimmer"/>), so Anemo asks for one when the page shows it.
///
/// The server names a job, an event (its line in <c>out.jsonl</c>) and a number, never a
/// path. The bytes are the ones in that line; only for Antigravity, which logs no bytes, the
/// file that line says was viewed is read. Nothing but a PNG, JPEG, GIF or WebP is ever sent.
/// </summary>
public static class JobImages
{
    /// <summary>The largest image sent (the server takes answers of up to 12 MB of JSON).</summary>
    public const int MaxBytes = 8 * 1024 * 1024;

    public const int MaxPosition = 99;

    public const string NoImageMessage = "The job's log has no such image.";
    public const string GoneMessage = "The image isn't on this computer any more.";
    public const string TooLargeMessage = "The image is larger than 8 MB.";
    public const string NotAnImageMessage = "This isn't a PNG, JPEG, GIF or WebP image.";

    /// <summary>Image <paramref name="position"/> of line <paramref name="seq"/> of the job in <paramref name="folder"/>.</summary>
    public static JsonObject Read(string folder, long seq, int position)
    {
        var path = Path.Combine(folder, JobFolder.Out);
        var line = JsonlTail.Read(path, JsonlTail.Seek(path, LinePosition.Start, seq - 1), maxLines: 1).FirstOrDefault();
        var bytes = line?.Seq == seq ? Find(line.Text, position) : throw CommandException.NotFound(NoImageMessage);
        if (bytes.Length > MaxBytes)
        {
            throw CommandException.Failed(TooLargeMessage);
        }

        var mime = Mime(bytes) ?? throw CommandException.Failed(NotAnImageMessage);
        return new JsonObject { ["mime"] = mime, ["data"] = Convert.ToBase64String(bytes) };
    }

    private static byte[] Find(string line, int position)
    {
        JsonObject? ev;
        try
        {
            ev = JsonNode.Parse(line) as JsonObject;
            _ = ev?.Count; // duplicate keys throw here, not later
        }
        catch (Exception e) when (e is JsonException or ArgumentException)
        {
            ev = null;
        }

        if (ev is null)
        {
            throw CommandException.NotFound(NoImageMessage);
        }

        if (position == 0 && ViewedFile(ev) is { } file)
        {
            return ReadFile(file);
        }

        var data = InLine(ev).ElementAtOrDefault(position) ?? throw CommandException.NotFound(NoImageMessage);
        try
        {
            return Convert.FromBase64String(data);
        }
        catch (FormatException)
        {
            throw CommandException.Failed(NotAnImageMessage);
        }
    }

    /// <summary>
    /// The images in a line as base64 (null: one without bytes), counted as the server and the
    /// page count them: the image blocks of a Claude Code event's tool results, or the image
    /// attachments of an OpenCode call.
    /// </summary>
    private static IEnumerable<string?> InLine(JsonObject ev)
    {
        if (Wire.Str(ev, "type") == "tool_use")
        {
            var state = (ev["part"] as JsonObject)?["state"] as JsonObject;
            foreach (var item in Objects(state?["attachments"]))
            {
                if (Wire.Str(item, "mime")?.StartsWith("image/", StringComparison.Ordinal) == true)
                {
                    var url = Wire.Str(item, "url") ?? "";
                    var comma = url.IndexOf(',', StringComparison.Ordinal);
                    yield return comma > 0 && url[..comma].EndsWith(";base64", StringComparison.Ordinal) ? url[(comma + 1)..] : null;
                }
            }

            yield break;
        }

        foreach (var block in Objects((ev["message"] as JsonObject)?["content"]))
        {
            if (Wire.Str(block, "type") != "tool_result")
            {
                continue;
            }

            foreach (var part in Objects(block["content"]))
            {
                if (Wire.Str(part, "type") == "image")
                {
                    yield return part["source"] is JsonObject source ? Wire.Str(source, "data") : null;
                }
            }
        }
    }

    private static IEnumerable<JsonObject> Objects(JsonNode? node) =>
        node is JsonArray array ? array.OfType<JsonObject>() : [];

    /// <summary>The image file an Antigravity <c>view_file</c> step names, or null.</summary>
    private static string? ViewedFile(JsonObject ev)
    {
        if (Wire.Str(ev, "event") != "step_update" || ev["step_update"] is not JsonObject step
            || (step["tool_info"] ?? step["tool"]) is not JsonObject tool
            || (Wire.Str(step, "tool_name") ?? Wire.Str(tool, "name") ?? Wire.Str(tool, "tool_name")) != "view_file"
            || tool["parameters"] is not JsonObject parameters)
        {
            return null;
        }

        return Wire.Str(parameters, "AbsolutePath");
    }

    private static byte[] ReadFile(string path)
    {
        // A file on this computer only: opening a network path would sign in to that host.
        if (path.Contains('\0') || !Path.IsPathFullyQualified(path) || path.StartsWith(@"\\", StringComparison.Ordinal) || path.StartsWith("//", StringComparison.Ordinal))
        {
            throw CommandException.NotFound(NoImageMessage);
        }

        try
        {
            var info = new FileInfo(path);
            if (!info.Exists)
            {
                throw CommandException.NotFound(GoneMessage);
            }

            if (info.Length > MaxBytes)
            {
                throw CommandException.Failed(TooLargeMessage);
            }

            using var stream = JobFolder.OpenShared(path);
            var bytes = new byte[info.Length];
            var read = stream.ReadAtLeast(bytes, bytes.Length, throwOnEndOfStream: false);
            return bytes[..read];
        }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException or ArgumentException or NotSupportedException)
        {
            throw CommandException.NotFound(GoneMessage);
        }
    }

    /// <summary>The image's type by its first bytes, or null when it isn't one the page shows.</summary>
    public static string? Mime(ReadOnlySpan<byte> bytes) =>
        bytes.StartsWith((ReadOnlySpan<byte>)[0x89, 0x50, 0x4E, 0x47]) ? "image/png"
        : bytes.StartsWith((ReadOnlySpan<byte>)[0xFF, 0xD8, 0xFF]) ? "image/jpeg"
        : bytes.StartsWith("GIF87a"u8) || bytes.StartsWith("GIF89a"u8) ? "image/gif"
        : bytes.Length > 12 && bytes.StartsWith("RIFF"u8) && bytes[8..12].SequenceEqual("WEBP"u8) ? "image/webp"
        : null;
}
