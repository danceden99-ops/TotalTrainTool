namespace USB_Power_Checker;

/// <summary>State of the "Allow the computer to turn off this device to save power" checkbox.</summary>
public enum PowerOffState
{
    /// <summary>Device has no power-management WMI entry (checkbox not available).</summary>
    NotSupported,
    /// <summary>Checkbox ticked: Windows may power the hub down (can cause dropouts).</summary>
    Allowed,
    /// <summary>Checkbox cleared: Windows keeps the hub powered (stable).</summary>
    Blocked
}

public sealed class UsbHub
{
    public string DeviceId { get; init; } = "";
    public string Name { get; init; } = "";
    public string HubType { get; init; } = "";
    public string Status { get; init; } = "";

    /// <summary>
    /// Unique, human-readable name: numbered when several hubs share a name, with the USB ID for non-root hubs,
    /// e.g. "USB Root Hub (USB 3.0) #2" or "Generic USB Hub #1 (0424:2514)". Set by UsbHubScanner.
    /// </summary>
    public string Label { get; set; } = "";
    public PowerOffState PowerOff { get; set; } = PowerOffState.NotSupported;

    /// <summary>Train equipment plugged in on or below this hub (filled in by TrainDeviceScanner).</summary>
    public List<string> TrainDevices { get; } = new();

    public string PowerOffText => PowerOff switch
    {
        PowerOffState.Allowed => "Yes (power saving ON)",
        PowerOffState.Blocked => "No (power saving OFF)",
        _ => "Not available"
    };
}
