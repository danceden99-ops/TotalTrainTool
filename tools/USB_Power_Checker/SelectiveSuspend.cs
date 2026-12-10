using System.ComponentModel;
using System.Runtime.InteropServices;

namespace USB_Power_Checker;

/// <param name="Ac">Plugged in value (null = not readable).</param>
/// <param name="Dc">On battery value (null = not readable).</param>
public sealed record PowerValue(string PlanName, uint? Ac, uint? Dc);

/// <summary>Reads/writes settings in the "USB settings" subgroup of the active Windows power plan.</summary>
public static class PowerPlan
{
    private static readonly Guid SubUsb = new("2a737441-1930-4402-8d77-b2bebba308a3");

    public static PowerValue Read(Guid setting)
    {
        Guid scheme = GetActiveScheme();
        Guid sub = SubUsb;

        uint? ac = PowerReadACValueIndex(IntPtr.Zero, ref scheme, ref sub, ref setting, out uint a) == 0 ? a : null;
        uint? dc = PowerReadDCValueIndex(IntPtr.Zero, ref scheme, ref sub, ref setting, out uint d) == 0 ? d : null;
        return new PowerValue(GetPlanName(scheme), ac, dc);
    }

    /// <summary>Writes the value for both plugged-in and battery on the active plan. Returns null on success, else an error text.</summary>
    public static string? Write(Guid setting, uint value)
    {
        try
        {
            Guid scheme = GetActiveScheme();
            Guid sub = SubUsb;

            uint r = PowerWriteACValueIndex(IntPtr.Zero, ref scheme, ref sub, ref setting, value);
            if (r != 0) return new Win32Exception((int)r).Message;
            r = PowerWriteDCValueIndex(IntPtr.Zero, ref scheme, ref sub, ref setting, value);
            if (r != 0) return new Win32Exception((int)r).Message;

            // Re-apply the plan so the change takes effect immediately.
            r = PowerSetActiveScheme(IntPtr.Zero, ref scheme);
            return r == 0 ? null : new Win32Exception((int)r).Message;
        }
        catch (Exception ex)
        {
            return ex.Message;
        }
    }

    private static Guid GetActiveScheme()
    {
        uint r = PowerGetActiveScheme(IntPtr.Zero, out IntPtr p);
        if (r != 0) throw new Win32Exception((int)r);
        try { return Marshal.PtrToStructure<Guid>(p); }
        finally { LocalFree(p); }
    }

    private static string GetPlanName(Guid scheme)
    {
        try
        {
            uint size = 0;
            PowerReadFriendlyName(IntPtr.Zero, ref scheme, IntPtr.Zero, IntPtr.Zero, IntPtr.Zero, ref size);
            if (size == 0) return scheme.ToString();

            IntPtr buf = Marshal.AllocHGlobal((int)size);
            try
            {
                uint r = PowerReadFriendlyName(IntPtr.Zero, ref scheme, IntPtr.Zero, IntPtr.Zero, buf, ref size);
                return r == 0 ? Marshal.PtrToStringUni(buf) ?? scheme.ToString() : scheme.ToString();
            }
            finally { Marshal.FreeHGlobal(buf); }
        }
        catch
        {
            return scheme.ToString();
        }
    }

    [DllImport("powrprof.dll")]
    private static extern uint PowerGetActiveScheme(IntPtr userRootPowerKey, out IntPtr activePolicyGuid);

    [DllImport("powrprof.dll")]
    private static extern uint PowerSetActiveScheme(IntPtr userRootPowerKey, ref Guid schemeGuid);

    [DllImport("powrprof.dll")]
    private static extern uint PowerReadACValueIndex(IntPtr rootPowerKey, ref Guid schemeGuid, ref Guid subGroupGuid, ref Guid settingGuid, out uint acValueIndex);

    [DllImport("powrprof.dll")]
    private static extern uint PowerReadDCValueIndex(IntPtr rootPowerKey, ref Guid schemeGuid, ref Guid subGroupGuid, ref Guid settingGuid, out uint dcValueIndex);

    [DllImport("powrprof.dll")]
    private static extern uint PowerWriteACValueIndex(IntPtr rootPowerKey, ref Guid schemeGuid, ref Guid subGroupGuid, ref Guid settingGuid, uint acValueIndex);

    [DllImport("powrprof.dll")]
    private static extern uint PowerWriteDCValueIndex(IntPtr rootPowerKey, ref Guid schemeGuid, ref Guid subGroupGuid, ref Guid settingGuid, uint dcValueIndex);

    [DllImport("powrprof.dll")]
    private static extern uint PowerReadFriendlyName(IntPtr rootPowerKey, ref Guid schemeGuid, IntPtr subGroupGuid, IntPtr settingGuid, IntPtr buffer, ref uint bufferSize);

    [DllImport("kernel32.dll")]
    private static extern IntPtr LocalFree(IntPtr hMem);
}

/// <summary>Power Options > Advanced settings > USB settings > USB selective suspend setting. 1 = Enabled, 0 = Disabled.</summary>
public static class SelectiveSuspend
{
    private static readonly Guid Setting = new("48e6b7a6-50f5-4782-a5d4-53bb8f07e226");

    public static PowerValue Read() => PowerPlan.Read(Setting);
    public static string? Write(bool enable) => PowerPlan.Write(Setting, enable ? 1u : 0u);
    public static bool AnyEnabled(PowerValue? v) => v != null && (v.Ac == 1 || v.Dc == 1);

    public static string Describe(uint? value) => value switch
    {
        1 => "Enabled (power saving ON)",
        0 => "Disabled (power saving OFF)",
        null => "Not available",
        _ => $"Unknown value {value}"
    };
}

/// <summary>
/// Power Options > Advanced settings > USB settings > USB 3 Link Power Management
/// (hidden by default in Windows, but readable and writable).
/// 0 = Off, 1 = Minimum, 2 = Moderate, 3 = Maximum power savings.
/// </summary>
public static class Usb3LinkPm
{
    private static readonly Guid Setting = new("d4e98f31-5ffe-4ce1-be31-1b38b384c009");

    public static readonly string[] Choices =
    {
        "Off (no link power saving)",
        "Minimum power savings",
        "Moderate power savings",
        "Maximum power savings"
    };

    public static PowerValue Read() => PowerPlan.Read(Setting);
    public static string? Write(uint value) => PowerPlan.Write(Setting, value);
    public static bool AnyEnabled(PowerValue? v) => v != null && (v.Ac > 0 || v.Dc > 0);

    public static string Describe(uint? value) => value switch
    {
        null => "Not available on this PC",
        < 4 => Choices[(int)value.Value] + (value == 0 ? "  - power saving OFF" : "  - power saving ON"),
        _ => $"Unknown value {value}"
    };
}
