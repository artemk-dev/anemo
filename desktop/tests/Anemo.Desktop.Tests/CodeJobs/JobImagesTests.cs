using System.Text.Json.Nodes;
using Anemo.Desktop.Core.CodeJobs;
using Anemo.Desktop.Core.Commands;
using Anemo.Desktop.Core.Control;
using Anemo.Desktop.Core.Protocol;
using Anemo.Desktop.Core.Storage;
using Anemo.Desktop.Tests.Fakes;

namespace Anemo.Desktop.Tests.CodeJobs;

/// <summary>1.14.0 (device-contracts.md §7.9): <c>code_image</c>, an image a job looked at.</summary>
public sealed class JobImagesTests : IDisposable
{
    private static readonly DeviceInfo Trusted = new("dev-1", "Desk PC", "computer", "trusted");
    private static readonly byte[] Png = [0x89, 0x50, 0x4E, 0x47, 0x0D, 0x0A, 0x1A, 0x0A, 1, 2, 3];
    private static readonly byte[] Jpeg = [0xFF, 0xD8, 0xFF, 0xE0, 4, 5, 6];

    private readonly JobsFolder _jobs = new();
    private readonly CommandProcessor _processor;
    private readonly FakeJob _job;

    public JobImagesTests()
    {
        var time = new ManualTime();
        Settings = new DesktopSettings { ShareCodeJobs = true, CodeJobsFolder = _jobs.Jobs };
        // Control is off: looking at what a job saw needs sharing only.
        var control = new ControlState(time, allow: false, pausedUntil: null);
        var jobControl = new CodeJobControl(() => Settings, FakeCodeHost.WithEverything(), new FakeProcesses(), time, new CodeJobControlOptions());
        _processor = new CommandProcessor(new FakePlatform().Services, control, () => Settings, new CommandLog(Path.Combine(_jobs.Root, "log"), time), null, jobControl);
        _job = _jobs.Add(new DateTimeOffset(2026, 12, 2, 10, 0, 0, TimeSpan.Zero));
    }

    private DesktopSettings Settings { get; set; }

    public void Dispose() => _jobs.Dispose();

    [Fact]
    public async Task An_image_of_a_tool_result_comes_whole_from_the_log()
    {
        _job.Write(CodeEvents.Init("s-1"), "", ReadResult(Png, Jpeg)); // blank lines have no seq

        var first = await ImageAsync(2, 0);
        var second = await ImageAsync(2, 1);

        Assert.True(first.Ok, first.Error);
        Assert.Equal("image/png", (string?)first.State!["mime"]);
        Assert.Equal(Png, Convert.FromBase64String((string)first.State["data"]!));
        Assert.Equal("image/jpeg", (string?)second.State!["mime"]);
    }

    [Fact]
    public async Task An_image_OpenCode_read_is_an_attachment_of_its_call()
    {
        _job.Write(new JsonObject
        {
            ["type"] = "tool_use",
            ["part"] = new JsonObject
            {
                ["tool"] = "read",
                ["state"] = new JsonObject
                {
                    ["attachments"] = new JsonArray(
                        new JsonObject { ["mime"] = "application/pdf", ["url"] = "data:application/pdf;base64,AAAA" },
                        new JsonObject { ["mime"] = "image/png", ["url"] = "data:image/png;base64," + Convert.ToBase64String(Png) }),
                },
            },
        }.ToJsonString());

        var outcome = await ImageAsync(1, 0);

        Assert.True(outcome.Ok, outcome.Error);
        Assert.Equal(Png, Convert.FromBase64String((string)outcome.State!["data"]!));
    }

    [Fact]
    public async Task An_image_Antigravity_viewed_is_read_from_its_file()
    {
        var path = Path.Combine(_jobs.Root, "shot.png");
        File.WriteAllBytes(path, Png);
        var secret = Path.Combine(_jobs.Root, "secret.png");
        File.WriteAllText(secret, "not an image");
        _job.Write(ViewFile(path), ViewFile(secret), ViewFile(Path.Combine(_jobs.Root, "gone.png")), ViewFile(@"\\host\share\a.png"), ViewFile("shot.png"));

        var outcome = await ImageAsync(1, 0);

        Assert.True(outcome.Ok, outcome.Error);
        Assert.Equal(Png, Convert.FromBase64String((string)outcome.State!["data"]!));
        Assert.Equal(JobImages.NotAnImageMessage, (await ImageAsync(2, 0)).Error);
        Assert.Equal(JobImages.GoneMessage, (await ImageAsync(3, 0)).Error);
        Assert.Equal(JobImages.NoImageMessage, (await ImageAsync(4, 0)).Error);
        Assert.Equal(JobImages.NoImageMessage, (await ImageAsync(5, 0)).Error);
    }

    [Fact]
    public async Task What_isnt_there_is_not_found()
    {
        _job.Write(ReadResult(Png), "not json", CodeEvents.Text("hello"));

        foreach (var (seq, position) in new[] { (1, 1), (2, 0), (3, 0), (4, 0) })
        {
            var outcome = await ImageAsync(seq, position);
            Assert.Equal(ResultCodes.NotFound, outcome.Code);
        }

        Assert.Equal(ResultCodes.NotFound, (await ImageAsync(1, 0, "20261202-100000-zzzz")).Code);
        Assert.Equal(ResultCodes.NotFound, (await ImageAsync(1, 0, "../jobs")).Code);
    }

    [Fact]
    public async Task It_needs_sharing()
    {
        _job.Write(ReadResult(Png));
        Settings = Settings with { ShareCodeJobs = false };

        Assert.Equal(ResultCodes.Refused, (await ImageAsync(1, 0)).Code);
    }

    private Task<CommandOutcome> ImageAsync(int seq, int position, string? job = null) => _processor.ExecuteAsync(
        new JsonObject
        {
            ["type"] = "device.command",
            ["id"] = Guid.NewGuid().ToString(),
            ["action"] = "code_image",
            ["job_id"] = job ?? _job.Id,
            ["seq"] = seq,
            ["position"] = position,
        },
        Trusted,
        CancellationToken.None);

    private static string ReadResult(params byte[][] images)
    {
        var content = new JsonArray(new JsonObject { ["type"] = "text", ["text"] = "ok" });
        foreach (var image in images)
        {
            content.Add(new JsonObject
            {
                ["type"] = "image",
                ["source"] = new JsonObject { ["type"] = "base64", ["media_type"] = "image/png", ["data"] = Convert.ToBase64String(image) },
            });
        }

        return new JsonObject
        {
            ["type"] = "user",
            ["message"] = new JsonObject
            {
                ["role"] = "user",
                ["content"] = new JsonArray(new JsonObject { ["type"] = "tool_result", ["tool_use_id"] = "toolu_1", ["content"] = content }),
            },
        }.ToJsonString();
    }

    private static string ViewFile(string path) => new JsonObject
    {
        ["event"] = "step_update",
        ["step_update"] = new JsonObject
        {
            ["state"] = "DONE",
            ["tool_name"] = "view_file",
            ["tool_info"] = new JsonObject { ["name"] = "view_file", ["parameters"] = new JsonObject { ["AbsolutePath"] = path } },
        },
    }.ToJsonString();
}
