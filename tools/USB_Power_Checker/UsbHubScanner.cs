using System.Management;
using System.Text.RegularExpressions;

namespace USB_Power_Checker;

/// <summary>
/// Finds USB root hubs and generic USB hubs and reads/writes the Device Manager
/// "Power Management > Allow the computer to turn off this device to save power" checkbox.
/// That checkbox is exposed by Windows through the WMI class root\wmi : MSPower_DeviceEnable.
/// </summary>
public static class UsbHubScanner
{
    private static readonly Regex InstanceSuffix = new(@"_\d+$", RegexOptions.Compiled);

    private static string NormalizeInstanceName(string instanceName) =>
        InstanceSuffix.Replace(instanceName, "").ToUpperInvariant();

    /// <summary>Returns every USB hub currently present, with its power-off checkbox state.</summary>
    public static List<UsbHub> Scan()
    {
        var power = ReadPowerMap();
        var hubs = new List<UsbHub>();

        using var searcher = new ManagementObjectSearcher(
            @"root\cimv2",
            "SELECT Name, DeviceID, Service, Status FROM Win32_PnPEntity WHERE PNPClass = 'USB'");

        foreach (ManagementBaseObject obj in searcher.Get())
        {
            using (obj)
            {
                string id = obj["DeviceID"] as string ?? "";
                string name = obj["Name"] as string ?? "";
                string service = obj["Service"] as string ?? "";
                string status = obj["Status"] as string ?? "";

                bool isRoot = id.StartsWith(@"USB\ROOT_HUB", StringComparison.OrdinalIgnoreCase);

                // USB host controllers (e.g. "USB xHCI Compliant Host Controller") sit above the root hubs and
                // have their own "Allow the computer to turn off this device" checkbox.
                bool isController = !isRoot
                    && (service.Equals("USBXHCI", StringComparison.OrdinalIgnoreCase)
                        || service.Equals("USBEHCI", StringComparison.OrdinalIgnoreCase)
                        || service.Equals("USBOHCI", StringComparison.OrdinalIgnoreCase)
                        || service.Equals("USBUHCI", StringComparison.OrdinalIgnoreCase)
                        || name.Contains("host controller", StringComparison.OrdinalIgnoreCase)
                        || name.Contains("xhci", StringComparison.OrdinalIgnoreCase));

                bool isHub = isRoot || isController
                    || service.Equals("USBHUB", StringComparison.OrdinalIgnoreCase)
                    || service.Equals("USBHUB3", StringComparison.OrdinalIgnoreCase)
                    || name.Contains("hub", StringComparison.OrdinalIgnoreCase);
                if (!isHub) continue;

                var hub = new UsbHub
                {
                    DeviceId = id,
                    Name = name,
                    Status = status,
                    HubType = isController ? "Host Controller"
                        : isRoot ? "Root Hub"
                        : name.Contains("generic", StringComparison.OrdinalIgnoreCase) ? "Generic Hub"
                        : "USB Hub"
                };

                hub.PowerOff = power.TryGetValue(id.ToUpperInvariant(), out bool enabled)
                    ? (enabled ? PowerOffState.Allowed : PowerOffState.Blocked)
                    : PowerOffState.NotSupported;

                hubs.Add(hub);
            }
        }

        List<UsbHub> sorted = hubs
            .OrderBy(h => h.HubType == "Host Controller" ? 0 : h.HubType == "Root Hub" ? 1 : 2)
            .ThenBy(h => h.Name, StringComparer.OrdinalIgnoreCase)
            .ThenBy(h => h.DeviceId, StringComparer.OrdinalIgnoreCase)
            .ToList();
        AssignLabels(sorted);
        return sorted;
    }

    private static readonly Regex VidPid = new(@"^(?:USB\\VID_([0-9A-F]{4})&PID_|PCI\\VEN_([0-9A-F]{4})&DEV_)([0-9A-F]{4})", RegexOptions.IgnoreCase | RegexOptions.Compiled);

    /// <summary>Hubs often share a name (three "USB Root Hub (USB 3.0)"), so number them and add the USB ID.</summary>
    private static void AssignLabels(List<UsbHub> sorted)
    {
        foreach (var group in sorted.GroupBy(h => h.Name, StringComparer.OrdinalIgnoreCase))
        {
            int total = group.Count();
            int n = 0;
            foreach (UsbHub hub in group)
            {
                n++;
                string label = total > 1 ? $"{hub.Name} #{n}" : hub.Name;
                Match m = VidPid.Match(hub.DeviceId);
                if (m.Success)
                {
                    string vendor = m.Groups[1].Success ? m.Groups[1].Value : m.Groups[2].Value;
                    label += $" ({vendor.ToUpperInvariant()}:{m.Groups[3].Value.ToUpperInvariant()})";
                }
                hub.Label = label;
            }
        }
    }

    /// <summary>Sets the "allow the computer to turn off this device" checkbox. Returns null on success, else an error text.</summary>
    public static string? SetAllowPowerOff(UsbHub hub, bool allow)
    {
        if (hub.PowerOff == PowerOffState.NotSupported)
            return "no power management entry for this device";

        try
        {
            string wanted = hub.DeviceId.ToUpperInvariant();
            bool found = false;

            using var searcher = new ManagementObjectSearcher(@"root\wmi", "SELECT * FROM MSPower_DeviceEnable");
            foreach (ManagementObject obj in searcher.Get())
            {
                using (obj)
                {
                    string inst = obj["InstanceName"] as string ?? "";
                    if (NormalizeInstanceName(inst) != wanted) continue;

                    obj["Enable"] = allow;
                    obj.Put();
                    found = true;
                }
            }

            if (!found) return "WMI power entry not found";

            // Read back to verify the change really stuck.
            bool? now = ReadPowerMap().TryGetValue(wanted, out bool v) ? v : null;
            if (now != allow) return "Windows did not accept the change (a driver may be overriding it)";

            hub.PowerOff = allow ? PowerOffState.Allowed : PowerOffState.Blocked;
            return null;
        }
        catch (Exception ex)
        {
            return ex.Message;
        }
    }

    /// <summary>Map of upper-case PnP device ID -> "Enable" (true = computer may turn the device off).</summary>
    private static Dictionary<string, bool> ReadPowerMap()
    {
        var map = new Dictionary<string, bool>();
        try
        {
            using var searcher = new ManagementObjectSearcher(@"root\wmi", "SELECT InstanceName, Enable FROM MSPower_DeviceEnable");
            foreach (ManagementBaseObject obj in searcher.Get())
            {
                using (obj)
                {
                    string inst = obj["InstanceName"] as string ?? "";
                    if (inst.Length == 0 || obj["Enable"] is not bool enable) continue;
                    map[NormalizeInstanceName(inst)] = enable;
                }
            }
        }
        catch
        {
            // Leave map empty: all hubs will show "Not available".
        }
        return map;
    }
}
