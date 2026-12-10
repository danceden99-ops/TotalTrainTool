using System.Management;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.RegularExpressions;

namespace USB_Power_Checker;

/// <summary>How sure we are that a USB device is train equipment.</summary>
public enum MatchKind
{
    /// <summary>You saved this VID:PID in train_devices.txt.</summary>
    Saved,
    /// <summary>VID:PID is on the built-in list of known interfaces.</summary>
    Known,
    /// <summary>Device name / manufacturer contains a train-related keyword.</summary>
    NameMatch,
    /// <summary>A USB-serial (COM port) device: could be a DCS52, NCE USB, LocoBuffer, etc.</summary>
    Possible,
    /// <summary>Anything else (only listed when "show all USB devices" is on).</summary>
    Other
}

public sealed class TrainDevice
{
    public string Label { get; init; } = "";
    public MatchKind Kind { get; init; }
    public string Vid { get; init; } = "";
    public string Pid { get; init; } = "";
    public string DeviceId { get; init; } = "";
    public string Name { get; init; } = "";
    public string ComPorts { get; init; } = "";

    /// <summary>Hubs between the device and the PC, nearest hub first, root hub last.</summary>
    public List<UsbHub> HubChain { get; } = new();

    public string KindText => Kind switch
    {
        MatchKind.Saved => "Saved by you",
        MatchKind.Known => "Known USB ID",
        MatchKind.NameMatch => "Name match",
        MatchKind.Possible => "Possible (USB-serial)",
        _ => "Other USB device"
    };

    public string ChainText => HubChain.Count == 0
        ? "(hub not identified)"
        : string.Join("  >  ", HubChain.Select(h => h.Label));
}

/// <summary>
/// Finds USB devices that look like model-railroad interfaces and works out which USB hub(s) they sit behind.
/// Only a few USB IDs are known for certain, so devices are matched three ways: known ID, name keyword,
/// and "any USB-serial / COM device". Add your own with train_devices.txt (see SavedFilePath).
/// </summary>
public static class TrainDeviceScanner
{
    private sealed record KnownId(string Vid, string Pid, string Label);
    private sealed record Entry(string Id, string Name, string Manufacturer, string PnpClass);

    // IDs confirmed from public driver / kernel sources.
    private static readonly KnownId[] KnownIds =
    {
        new("0403", "C7D0", "RR-CirKits LocoBuffer-USB (LocoNet)"),
        new("0403", "D780", "Lenz LI-USB (XpressNet; Lenz-based Bachmann E-Z Command)"),
    };

    private static readonly (Regex Rx, string Label)[] NameRules =
    {
        (Rx(@"\bDCS\s?52\b"), "Digitrax DCS52"),
        (Rx(@"\bEVOX\b|Evolution\s+Express"), "Digitrax EVOX"),
        (Rx(@"\bDCS\s?\d{2,3}\b|\bPR[34]\b|Digitrax"), "Digitrax device (LocoNet)"),
        (Rx(@"Loco\s?Buffer[\s-]*NG"), "LocoBuffer-NG (LocoNet)"),
        (Rx(@"Loco\s?Buffer|LocoNet"), "LocoBuffer / LocoNet interface"),
        (Rx(@"Power\s?Cab|\bNCE\b"), "NCE (Power Cab / USB interface)"),
        (Rx(@"\bLT-?50\b|\bTCS\b|\bLCC\b"), "TCS LT-50 / LCC interface"),
        (Rx(@"RR-?CirKits"), "RR-CirKits interface"),
        (Rx(@"\bLI-?USB\b|\bLenz\b"), "Lenz interface"),
        (Rx(@"E-?Z\s?Command|\bDynamis\b|\bBachmann\b"), "Bachmann E-Z Command"),
    };

    private static readonly HashSet<string> BridgeVids = new() { "0403", "10C4", "067B", "1A86", "04D8" };

    private static readonly Regex IdRx = Rx(@"^USB\\VID_([0-9A-F]{4})&PID_([0-9A-F]{4})");
    private static readonly Regex ComRx = Rx(@"\((COM\d+)\)");

    private static Regex Rx(string pattern) =>
        new(pattern, RegexOptions.IgnoreCase | RegexOptions.CultureInvariant | RegexOptions.Compiled);

    /// <summary>Text file next to the .exe where you can list your own USB IDs, one per line: 0403:6001 = My DCS52</summary>
    public static string SavedFilePath =>
        Path.Combine(Path.GetDirectoryName(Environment.ProcessPath) ?? AppContext.BaseDirectory, "train_devices.txt");

    public static List<TrainDevice> Scan(IReadOnlyList<UsbHub> hubs, bool includeAll)
    {
        foreach (UsbHub h in hubs) h.TrainDevices.Clear();

        var hubById = new Dictionary<string, UsbHub>();
        foreach (UsbHub h in hubs) hubById.TryAdd(h.DeviceId.ToUpperInvariant(), h);

        List<Entry> entries = ReadEntries();
        Dictionary<string, string> saved = LoadSaved();

        var parentCache = new Dictionary<string, string?>(StringComparer.OrdinalIgnoreCase);
        string? Parent(string id)
        {
            if (!parentCache.TryGetValue(id, out string? p))
            {
                p = ParentOf(id);
                parentCache[id] = p;
            }
            return p;
        }

        string? TopUsb(string id)
        {
            string? cur = id;
            for (int i = 0; i < 8 && cur != null; i++)
            {
                if (IsTopUsb(cur)) return cur;
                cur = Parent(cur);
            }
            return null;
        }

        // COM ports belong to the top-level USB device above them (FTDI, CP210x, CDC, composite interfaces...).
        var comsByTop = new Dictionary<string, List<string>>(StringComparer.OrdinalIgnoreCase);
        var portTextByTop = new Dictionary<string, StringBuilder>(StringComparer.OrdinalIgnoreCase);
        foreach (Entry e in entries)
        {
            if (!e.PnpClass.Equals("Ports", StringComparison.OrdinalIgnoreCase)) continue;
            // "Standard Serial over Bluetooth link (COMn)" ports are virtual, not a cable to train equipment.
            if (IsBluetoothId(e.Id)) continue;
            Match m = ComRx.Match(e.Name);
            if (!m.Success) continue;
            string? top = TopUsb(e.Id);
            if (top == null) continue;

            if (!comsByTop.TryGetValue(top, out var list)) comsByTop[top] = list = new List<string>();
            if (!list.Contains(m.Groups[1].Value)) list.Add(m.Groups[1].Value);
            if (!portTextByTop.TryGetValue(top, out var sb)) portTextByTop[top] = sb = new StringBuilder();
            sb.Append(e.Name).Append(' ');
        }

        var result = new List<TrainDevice>();
        foreach (Entry e in entries)
        {
            if (!IsTopUsb(e.Id) || hubById.ContainsKey(e.Id.ToUpperInvariant())) continue;
            Match idm = IdRx.Match(e.Id);
            if (!idm.Success) continue;

            string vid = idm.Groups[1].Value.ToUpperInvariant();
            string pid = idm.Groups[2].Value.ToUpperInvariant();
            comsByTop.TryGetValue(e.Id, out var coms);
            portTextByTop.TryGetValue(e.Id, out var portText);
            bool hasCom = coms is { Count: > 0 } || ComRx.IsMatch(e.Name);
            string comText = coms is { Count: > 0 } ? string.Join(", ", coms)
                : ComRx.Match(e.Name) is { Success: true } cm ? cm.Groups[1].Value : "";
            if (e.PnpClass.Equals("Bluetooth", StringComparison.OrdinalIgnoreCase))
            {
                hasCom = false;
                comText = "";
            }

            string searchText = $"{e.Name} {e.Manufacturer} {portText}";
            (MatchKind kind, string label) = Classify(vid, pid, searchText, hasCom, saved);
            if (kind == MatchKind.Other && !includeAll) continue;

            var dev = new TrainDevice
            {
                Label = kind == MatchKind.Other || (label == GenericSerialLabel && e.Name.Length > 0) ? e.Name : label,
                Kind = kind,
                Vid = vid,
                Pid = pid,
                DeviceId = e.Id,
                Name = e.Name,
                ComPorts = comText
            };

            // Walk up through every hub between the device and the PC.
            string? cur = Parent(e.Id);
            for (int i = 0; i < 16 && cur != null; i++)
            {
                if (hubById.TryGetValue(cur.ToUpperInvariant(), out UsbHub? hub)) dev.HubChain.Add(hub);
                cur = Parent(cur);
            }

            if (kind != MatchKind.Other)
            {
                string tag = comText.Length > 0 ? $"{dev.Label} ({comText})" : dev.Label;
                foreach (UsbHub hub in dev.HubChain) hub.TrainDevices.Add(tag);
            }

            result.Add(dev);
        }

        return result
            .OrderBy(d => d.Kind)
            .ThenBy(d => d.Label, StringComparer.OrdinalIgnoreCase)
            .ToList();
    }

    private static (MatchKind, string) Classify(string vid, string pid, string text, bool hasCom, Dictionary<string, string> saved)
    {
        if (saved.TryGetValue($"{vid}:{pid}", out string? mine)) return (MatchKind.Saved, mine);

        KnownId? known = KnownIds.FirstOrDefault(k => k.Vid == vid && k.Pid == pid);
        if (known != null) return (MatchKind.Known, known.Label);

        foreach ((Regex rx, string label) in NameRules)
            if (rx.IsMatch(text)) return (MatchKind.NameMatch, label);

        if (hasCom || BridgeVids.Contains(vid)) return (MatchKind.Possible, BridgeLabel(vid, pid));
        return (MatchKind.Other, "");
    }

    private static string BridgeLabel(string vid, string pid) => vid switch
    {
        "0403" => "FTDI USB-serial adapter",
        "10C4" => "Silicon Labs CP210x USB-serial (NCE USB interface uses this type)",
        "067B" => "Prolific USB-serial adapter",
        "1A86" => "WCH CH340 USB-serial adapter",
        "04D8" => "Microchip USB device",
        _ => GenericSerialLabel
    };

    private const string GenericSerialLabel = "USB-serial (COM port) device";

    private static bool IsBluetoothId(string id) =>
        id.StartsWith(@"BTHENUM\", StringComparison.OrdinalIgnoreCase)
        || id.StartsWith(@"BTH\", StringComparison.OrdinalIgnoreCase);

    private static bool IsTopUsb(string id) =>
        id.StartsWith(@"USB\VID_", StringComparison.OrdinalIgnoreCase)
        && id.IndexOf("&MI_", StringComparison.OrdinalIgnoreCase) < 0;

    // ---------------------------------------------------------------- saved list

    /// <summary>Appends "VID:PID = label" to train_devices.txt. Returns null on success, else an error text.</summary>
    public static string? SaveDevice(string vid, string pid, string label)
    {
        try
        {
            string line = $"{vid}:{pid} = {label.Replace('\r', ' ').Replace('\n', ' ')}";
            string path = SavedFilePath;
            if (!File.Exists(path))
                File.WriteAllText(path,
                    "# USB_Power_Checker: your own train equipment. One per line:  VID:PID = label" + Environment.NewLine);
            File.AppendAllText(path, line + Environment.NewLine);
            return null;
        }
        catch (Exception ex)
        {
            return ex.Message;
        }
    }

    private static Dictionary<string, string> LoadSaved()
    {
        var map = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        try
        {
            if (!File.Exists(SavedFilePath)) return map;
            foreach (string raw in File.ReadAllLines(SavedFilePath))
            {
                string line = raw.Trim();
                if (line.Length == 0 || line.StartsWith('#')) continue;
                int eq = line.IndexOf('=');
                if (eq < 0) continue;
                string key = line[..eq].Trim().ToUpperInvariant();
                string label = line[(eq + 1)..].Trim();
                if (Regex.IsMatch(key, @"^[0-9A-F]{4}:[0-9A-F]{4}$") && label.Length > 0) map[key] = label;
            }
        }
        catch
        {
            // Ignore an unreadable file; built-in matching still works.
        }
        return map;
    }

    // ---------------------------------------------------------------- Windows device tree

    private static List<Entry> ReadEntries()
    {
        var list = new List<Entry>();
        using var searcher = new ManagementObjectSearcher(
            @"root\cimv2", "SELECT Name, DeviceID, Manufacturer, PNPClass FROM Win32_PnPEntity");
        foreach (ManagementBaseObject obj in searcher.Get())
        {
            using (obj)
            {
                string id = obj["DeviceID"] as string ?? "";
                if (id.Length == 0) continue;
                list.Add(new Entry(
                    id,
                    obj["Name"] as string ?? "",
                    obj["Manufacturer"] as string ?? "",
                    obj["PNPClass"] as string ?? ""));
            }
        }
        return list;
    }

    private static string? ParentOf(string deviceId)
    {
        if (CM_Locate_DevNodeW(out uint inst, deviceId, 0) != 0) return null;
        if (CM_Get_Parent(out uint parent, inst, 0) != 0) return null;
        var sb = new StringBuilder(512);
        return CM_Get_Device_IDW(parent, sb, (uint)sb.Capacity, 0) == 0 ? sb.ToString() : null;
    }

    [DllImport("cfgmgr32.dll", CharSet = CharSet.Unicode)]
    private static extern int CM_Locate_DevNodeW(out uint devInst, string deviceId, uint flags);

    [DllImport("cfgmgr32.dll")]
    private static extern int CM_Get_Parent(out uint parentDevInst, uint devInst, uint flags);

    [DllImport("cfgmgr32.dll", CharSet = CharSet.Unicode)]
    private static extern int CM_Get_Device_IDW(uint devInst, StringBuilder buffer, uint bufferLen, uint flags);
}
