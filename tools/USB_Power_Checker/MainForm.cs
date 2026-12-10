using System.Text;

namespace USB_Power_Checker;

public sealed class MainForm : Form
{
    private static readonly Color Good = Color.FromArgb(212, 238, 212);
    private static readonly Color Warn = Color.FromArgb(255, 232, 196);
    private static readonly Color Neutral = Color.FromArgb(235, 235, 235);

    // Power plan: selective suspend
    private readonly Label _lblPlan = new() { AutoSize = true };
    private readonly Label _lblAc = new() { AutoSize = true };
    private readonly Label _lblDc = new() { AutoSize = true };
    private readonly Button _btnSsDisable = new() { Text = "Disable USB selective suspend", AutoSize = true };
    private readonly Button _btnSsEnable = new() { Text = "Enable USB selective suspend", AutoSize = true };

    // Power plan: USB 3 link power management
    private readonly Label _lblLpmAc = new() { AutoSize = true };
    private readonly Label _lblLpmDc = new() { AutoSize = true };
    private readonly ComboBox _cmbLpm = new() { DropDownStyle = ComboBoxStyle.DropDownList, Width = 190 };
    private readonly Button _btnLpmOff = new() { Text = "Set to Off", AutoSize = true };
    private readonly Button _btnLpmApply = new() { Text = "Apply selected level", AutoSize = true };

    // Hubs and devices
    private readonly Label _lblSummary = new() { Dock = DockStyle.Fill, Font = new Font("Segoe UI", 10.5f, FontStyle.Bold), TextAlign = ContentAlignment.MiddleLeft };
    private readonly DataGridView _grid = new();
    private readonly DataGridView _devGrid = new();
    private readonly CheckBox _chkAll = new() { Text = "Show all USB devices (not only train equipment)", AutoSize = true, Margin = new Padding(12, 6, 3, 3) };
    private readonly TextBox _log = new() { Multiline = true, ReadOnly = true, ScrollBars = ScrollBars.Vertical, Dock = DockStyle.Fill, Font = new Font("Consolas", 9f) };

    private readonly Button _btnRescan = new() { Text = "Rescan", AutoSize = true };
    private readonly Button _btnDisableSel = new() { Text = "Turn OFF power saving (selected)", AutoSize = true };
    private readonly Button _btnEnableSel = new() { Text = "Turn ON power saving (selected)", AutoSize = true };
    private readonly Button _btnDisableAll = new() { Text = "Turn OFF power saving (all hubs and controllers)", AutoSize = true };
    private readonly Button _btnEnableAll = new() { Text = "Turn ON power saving (all hubs and controllers)", AutoSize = true };
    private readonly Button _btnFixAll = new() { Text = "Apply recommended for DCS52 (everything OFF)", AutoSize = true, Font = new Font("Segoe UI", 9.5f, FontStyle.Bold) };
    private readonly Button _btnCopy = new() { Text = "Copy report", AutoSize = true };
    private readonly Button _btnRemember = new() { Text = "Remember selected as train equipment...", AutoSize = true };

    private readonly Button[] _allButtons;

    private List<UsbHub> _hubs = new();
    private List<TrainDevice> _devices = new();
    private PowerValue? _ss;
    private PowerValue? _lpm;

    public MainForm()
    {
        Text = "USB Power Checker - DCS52 USB stability";
        StartPosition = FormStartPosition.CenterScreen;
        ClientSize = new Size(1060, 900);
        MinimumSize = new Size(900, 700);
        Font = new Font("Segoe UI", 9f);

        _cmbLpm.Items.AddRange(Usb3LinkPm.Choices);
        _cmbLpm.SelectedIndex = 0;

        _allButtons = new[]
        {
            _btnRescan, _btnDisableSel, _btnEnableSel, _btnDisableAll, _btnEnableAll, _btnFixAll, _btnCopy,
            _btnSsDisable, _btnSsEnable, _btnLpmOff, _btnLpmApply, _btnRemember
        };

        BuildLayout();
        WireEvents();

        Shown += async (_, _) => await RefreshAllAsync();
    }

    // ------------------------------------------------------------------ layout

    private void BuildLayout()
    {
        var root = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 1, RowCount = 6, Padding = new Padding(10) };
        root.RowStyles.Add(new RowStyle(SizeType.AutoSize));       // summary
        root.RowStyles.Add(new RowStyle(SizeType.AutoSize));       // power plan settings
        root.RowStyles.Add(new RowStyle(SizeType.Percent, 34));    // hubs
        root.RowStyles.Add(new RowStyle(SizeType.Percent, 34));    // train equipment
        root.RowStyles.Add(new RowStyle(SizeType.AutoSize));       // note
        root.RowStyles.Add(new RowStyle(SizeType.Percent, 32));    // log
        Controls.Add(root);

        // Summary banner
        var summaryPanel = new Panel { Dock = DockStyle.Fill, Height = 38, Padding = new Padding(8, 0, 8, 0), BackColor = Color.WhiteSmoke };
        summaryPanel.Controls.Add(_lblSummary);
        root.Controls.Add(summaryPanel, 0, 0);

        // Power plan settings (two groups side by side)
        var planRow = new TableLayoutPanel { Dock = DockStyle.Fill, AutoSize = true, ColumnCount = 2, RowCount = 1 };
        planRow.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 50));
        planRow.ColumnStyles.Add(new ColumnStyle(SizeType.Percent, 50));

        var gbSs = new GroupBox { Text = "USB selective suspend setting (Windows power plan)", Dock = DockStyle.Fill, AutoSize = true, AutoSizeMode = AutoSizeMode.GrowAndShrink, Padding = new Padding(8) };
        var ssFlow = new FlowLayoutPanel { Dock = DockStyle.Fill, AutoSize = true, FlowDirection = FlowDirection.TopDown, WrapContents = false };
        var ssButtons = new FlowLayoutPanel { AutoSize = true, FlowDirection = FlowDirection.LeftToRight, Margin = new Padding(0, 6, 0, 0) };
        ssButtons.Controls.AddRange(new Control[] { _btnSsDisable, _btnSsEnable });
        ssFlow.Controls.AddRange(new Control[] { _lblPlan, _lblAc, _lblDc, ssButtons });
        gbSs.Controls.Add(ssFlow);
        planRow.Controls.Add(gbSs, 0, 0);

        var gbLpm = new GroupBox { Text = "USB 3 link power management setting (Windows power plan)", Dock = DockStyle.Fill, AutoSize = true, AutoSizeMode = AutoSizeMode.GrowAndShrink, Padding = new Padding(8) };
        var lpmFlow = new FlowLayoutPanel { Dock = DockStyle.Fill, AutoSize = true, FlowDirection = FlowDirection.TopDown, WrapContents = false };
        var lpmButtons = new FlowLayoutPanel { AutoSize = true, FlowDirection = FlowDirection.LeftToRight, Margin = new Padding(0, 6, 0, 0) };
        lpmButtons.Controls.AddRange(new Control[] { _cmbLpm, _btnLpmApply, _btnLpmOff });
        lpmFlow.Controls.AddRange(new Control[]
        {
            new Label { AutoSize = true, Text = "Controls power saving on idle USB 3 links (hidden in Windows Power Options)" },
            _lblLpmAc, _lblLpmDc, lpmButtons
        });
        gbLpm.Controls.Add(lpmFlow);
        planRow.Controls.Add(gbLpm, 1, 0);

        root.Controls.Add(planRow, 0, 1);

        // Hub grid group
        var gbHubs = new GroupBox { Text = "USB host controllers, root hubs and generic USB hubs: \"Allow the computer to turn off this device to save power\"", Dock = DockStyle.Fill, Padding = new Padding(8) };
        var hubLayout = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 1, RowCount = 2 };
        hubLayout.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
        hubLayout.RowStyles.Add(new RowStyle(SizeType.AutoSize));

        ConfigureHubGrid();
        hubLayout.Controls.Add(_grid, 0, 0);

        var hubButtons = new FlowLayoutPanel { Dock = DockStyle.Fill, AutoSize = true, FlowDirection = FlowDirection.LeftToRight, WrapContents = true };
        hubButtons.Controls.AddRange(new Control[] { _btnRescan, _btnDisableSel, _btnEnableSel, _btnDisableAll, _btnEnableAll, _btnFixAll, _btnCopy });
        hubLayout.Controls.Add(hubButtons, 0, 1);
        gbHubs.Controls.Add(hubLayout);
        root.Controls.Add(gbHubs, 0, 2);

        // Train equipment group
        var gbDev = new GroupBox { Text = "Train equipment found (DCS52, NCE, LocoBuffer, ...) and the USB hub it is plugged into", Dock = DockStyle.Fill, Padding = new Padding(8) };
        var devLayout = new TableLayoutPanel { Dock = DockStyle.Fill, ColumnCount = 1, RowCount = 2 };
        devLayout.RowStyles.Add(new RowStyle(SizeType.Percent, 100));
        devLayout.RowStyles.Add(new RowStyle(SizeType.AutoSize));

        ConfigureDeviceGrid();
        devLayout.Controls.Add(_devGrid, 0, 0);

        var devButtons = new FlowLayoutPanel { Dock = DockStyle.Fill, AutoSize = true, FlowDirection = FlowDirection.LeftToRight, WrapContents = true };
        devButtons.Controls.AddRange(new Control[] { _btnRemember, _chkAll });
        devLayout.Controls.Add(devButtons, 0, 1);
        gbDev.Controls.Add(devLayout);
        root.Controls.Add(gbDev, 0, 3);

        // Note
        var note = new Label
        {
            AutoSize = true,
            MaximumSize = new Size(1020, 0),
            Margin = new Padding(0, 6, 0, 6),
            Text = "Tip: after changing settings, unplug and re-plug the DCS52 USB cable (or restart TotalTrainTool) so the connection is re-established with the new power settings. " +
                   "Windows updates or driver installs can switch power saving back on - run this tool again if the DCS52 connection becomes flaky. " +
                   "If your DCS52 is listed as \"Possible\" or not at all, select it (tick \"Show all USB devices\") and use \"Remember selected\" so it is recognised next time."
        };
        root.Controls.Add(note, 0, 4);

        // Log
        var gbLog = new GroupBox { Text = "Log", Dock = DockStyle.Fill, Padding = new Padding(6) };
        gbLog.Controls.Add(_log);
        root.Controls.Add(gbLog, 0, 5);
    }

    private static void ConfigureCommon(DataGridView g)
    {
        g.Dock = DockStyle.Fill;
        g.AllowUserToAddRows = false;
        g.AllowUserToDeleteRows = false;
        g.AllowUserToResizeRows = false;
        g.ReadOnly = true;
        g.MultiSelect = true;
        g.SelectionMode = DataGridViewSelectionMode.FullRowSelect;
        g.RowHeadersVisible = false;
        g.BackgroundColor = SystemColors.Window;
        g.AutoSizeColumnsMode = DataGridViewAutoSizeColumnsMode.None;
    }

    private void ConfigureHubGrid()
    {
        ConfigureCommon(_grid);
        _grid.Columns.Add(new DataGridViewTextBoxColumn { Name = "Type", HeaderText = "Type", Width = 85 });
        _grid.Columns.Add(new DataGridViewTextBoxColumn { Name = "Name", HeaderText = "Name", Width = 200 });
        _grid.Columns.Add(new DataGridViewTextBoxColumn { Name = "Power", HeaderText = "Computer may turn off to save power", Width = 195 });
        _grid.Columns.Add(new DataGridViewTextBoxColumn { Name = "Train", HeaderText = "Train equipment on this hub", Width = 260 });
        _grid.Columns.Add(new DataGridViewTextBoxColumn { Name = "DeviceId", HeaderText = "Device ID", AutoSizeMode = DataGridViewAutoSizeColumnMode.Fill, MinimumWidth = 160 });
    }

    private void ConfigureDeviceGrid()
    {
        ConfigureCommon(_devGrid);
        _devGrid.Columns.Add(new DataGridViewTextBoxColumn { Name = "Device", HeaderText = "Identified as", Width = 250 });
        _devGrid.Columns.Add(new DataGridViewTextBoxColumn { Name = "Match", HeaderText = "How identified", Width = 130 });
        _devGrid.Columns.Add(new DataGridViewTextBoxColumn { Name = "Com", HeaderText = "COM port", Width = 70 });
        _devGrid.Columns.Add(new DataGridViewTextBoxColumn { Name = "Usb", HeaderText = "USB ID", Width = 95 });
        _devGrid.Columns.Add(new DataGridViewTextBoxColumn { Name = "Via", HeaderText = "Connected through (nearest first)", Width = 260 });
        _devGrid.Columns.Add(new DataGridViewTextBoxColumn { Name = "Risk", HeaderText = "Hub power saving", AutoSizeMode = DataGridViewAutoSizeColumnMode.Fill, MinimumWidth = 150 });
    }

    private void WireEvents()
    {
        _btnRescan.Click += async (_, _) => await RefreshAllAsync();
        _btnDisableSel.Click += async (_, _) => await SetHubsAsync(SelectedHubs(), allow: false);
        _btnEnableSel.Click += async (_, _) => await SetHubsAsync(SelectedHubs(), allow: true);
        _btnDisableAll.Click += async (_, _) => await SetHubsAsync(_hubs.ToList(), allow: false);
        _btnEnableAll.Click += async (_, _) => await SetHubsAsync(_hubs.ToList(), allow: true);
        _btnSsDisable.Click += async (_, _) => await SetSelectiveSuspendAsync(enable: false);
        _btnSsEnable.Click += async (_, _) => await SetSelectiveSuspendAsync(enable: true);
        _btnLpmOff.Click += async (_, _) => await SetLinkPmAsync(0);
        _btnLpmApply.Click += async (_, _) => await SetLinkPmAsync((uint)Math.Max(0, _cmbLpm.SelectedIndex));
        _btnFixAll.Click += async (_, _) => await ApplyRecommendedAsync();
        _btnCopy.Click += (_, _) => CopyReport();
        _btnRemember.Click += async (_, _) => await RememberSelectedAsync();
        _chkAll.CheckedChanged += async (_, _) => await RefreshAllAsync();
    }

    // ------------------------------------------------------------------ actions

    private List<UsbHub> SelectedHubs()
    {
        var list = new List<UsbHub>();
        foreach (DataGridViewRow row in _grid.SelectedRows)
            if (row.Tag is UsbHub h) list.Add(h);
        return list;
    }

    private async Task RefreshAllAsync()
    {
        bool includeAll = _chkAll.Checked;
        await RunBusyAsync(async () =>
        {
            Log("Scanning USB hubs, train equipment and power settings...");
            var r = await Task.Run(() =>
            {
                List<UsbHub> hubs = UsbHubScanner.Scan();
                List<TrainDevice> devices = new();
                string? devErr = null;
                try { devices = TrainDeviceScanner.Scan(hubs, includeAll); } catch (Exception ex) { devErr = ex.Message; }

                PowerValue? ss = null, lpm = null;
                string? ssErr = null, lpmErr = null;
                try { ss = SelectiveSuspend.Read(); } catch (Exception ex) { ssErr = ex.Message; }
                try { lpm = Usb3LinkPm.Read(); } catch (Exception ex) { lpmErr = ex.Message; }
                return (hubs, devices, ss, lpm, devErr, ssErr, lpmErr);
            });

            _hubs = r.hubs;
            _devices = r.devices;
            _ss = r.ss;
            _lpm = r.lpm;
            if (r.devErr != null) Log("Could not identify train equipment: " + r.devErr);
            if (r.ssErr != null) Log("Could not read USB selective suspend: " + r.ssErr);
            if (r.lpmErr != null) Log("Could not read USB 3 link power management: " + r.lpmErr);
            Log($"Found {_hubs.Count} USB hub(s)/controller(s) and {_devices.Count(d => d.Kind != MatchKind.Other)} possible train device(s).");
            UpdateView();
        });
    }

    private async Task SetHubsAsync(List<UsbHub> targets, bool allow)
    {
        if (targets.Count == 0)
        {
            MessageBox.Show(this, "No hubs to change. Select one or more hubs in the list first.", Text, MessageBoxButtons.OK, MessageBoxIcon.Information);
            return;
        }

        await RunBusyAsync(async () =>
        {
            string what = allow ? "ON (computer may turn device off)" : "OFF (computer may NOT turn device off)";
            Log($"Setting power saving {what} for {targets.Count} hub(s)/controller(s)...");
            var results = await Task.Run(() =>
                targets.Select(h => (hub: h, error: UsbHubScanner.SetAllowPowerOff(h, allow))).ToList());

            foreach (var (hub, error) in results)
                Log(error == null ? $"  OK      {hub.Label}  [{hub.DeviceId}]" : $"  FAILED  {hub.Label}  [{hub.DeviceId}] - {error}");

            UpdateView();
        });
    }

    private async Task SetSelectiveSuspendAsync(bool enable)
    {
        await RunBusyAsync(async () =>
        {
            Log($"{(enable ? "Enabling" : "Disabling")} USB selective suspend in the active power plan...");
            string? error = await Task.Run(() => SelectiveSuspend.Write(enable));
            Log(error == null ? "  OK" : "  FAILED - " + error);
            await ReloadPowerPlanAsync();
            UpdateView();
        });
    }

    private async Task SetLinkPmAsync(uint level)
    {
        await RunBusyAsync(async () =>
        {
            Log($"Setting USB 3 link power management to: {Usb3LinkPm.Choices[(int)level]}...");
            string? error = await Task.Run(() => Usb3LinkPm.Write(level));
            Log(error == null ? "  OK" : "  FAILED - " + error);
            await ReloadPowerPlanAsync();
            UpdateView();
        });
    }

    private async Task ApplyRecommendedAsync()
    {
        var confirm = MessageBox.Show(this,
            "This will:\n\n" +
            "  - Disable USB selective suspend in the active Windows power plan (plugged in and battery)\n" +
            "  - Set USB 3 link power management to Off in the active power plan\n" +
            "  - Clear \"Allow the computer to turn off this device to save power\" on every USB host controller and hub listed\n\n" +
            "This keeps USB ports powered for a stable DCS52 connection. You can reverse it with the \"Turn ON\" / \"Enable\" buttons.\n\nContinue?",
            Text, MessageBoxButtons.YesNo, MessageBoxIcon.Question);
        if (confirm != DialogResult.Yes) return;

        await RunBusyAsync(async () =>
        {
            Log("Applying recommended settings...");
            string? ssError = await Task.Run(() => SelectiveSuspend.Write(false));
            Log(ssError == null ? "  USB selective suspend: disabled" : "  USB selective suspend FAILED - " + ssError);

            string? lpmError = await Task.Run(() => Usb3LinkPm.Write(0));
            Log(lpmError == null ? "  USB 3 link power management: off" : "  USB 3 link power management FAILED - " + lpmError);

            var targets = _hubs.ToList();
            var results = await Task.Run(() =>
                targets.Select(h => (hub: h, error: UsbHubScanner.SetAllowPowerOff(h, false))).ToList());
            foreach (var (hub, error) in results)
                if (error != null) Log($"  FAILED  {hub.Label}  [{hub.DeviceId}] - {error}");
            Log($"  Hubs changed: {results.Count(r => r.error == null)} of {results.Count}");

            await ReloadPowerPlanAsync();
            UpdateView();
        });
    }

    private async Task RememberSelectedAsync()
    {
        TrainDevice? dev = null;
        if (_devGrid.SelectedRows.Count > 0) dev = _devGrid.SelectedRows[0].Tag as TrainDevice;
        if (dev == null)
        {
            MessageBox.Show(this, "Select a device in the train equipment list first.\nTip: tick \"Show all USB devices\" to see everything that is plugged in.", Text, MessageBoxButtons.OK, MessageBoxIcon.Information);
            return;
        }

        string? label = Prompt(this, "Remember train equipment",
            $"What is this device? (USB ID {dev.Vid}:{dev.Pid}, saved to train_devices.txt next to the program.)",
            dev.Kind == MatchKind.Other ? "Digitrax DCS52" : dev.Label);
        if (string.IsNullOrWhiteSpace(label)) return;

        string? error = TrainDeviceScanner.SaveDevice(dev.Vid, dev.Pid, label);
        Log(error == null ? $"Saved {dev.Vid}:{dev.Pid} as \"{label}\" in {TrainDeviceScanner.SavedFilePath}" : "Could not save: " + error);
        if (error == null) await RefreshAllAsync();
    }

    private async Task ReloadPowerPlanAsync()
    {
        try { _ss = await Task.Run(SelectiveSuspend.Read); }
        catch (Exception ex) { _ss = null; Log("Could not read USB selective suspend: " + ex.Message); }
        try { _lpm = await Task.Run(Usb3LinkPm.Read); }
        catch (Exception ex) { _lpm = null; Log("Could not read USB 3 link power management: " + ex.Message); }
    }

    // ------------------------------------------------------------------ view

    private static PowerOffState ChainState(TrainDevice d)
    {
        if (d.HubChain.Count == 0) return PowerOffState.NotSupported;
        if (d.HubChain.Any(h => h.PowerOff == PowerOffState.Allowed)) return PowerOffState.Allowed;
        // Entries with no power checkbox can't be powered down through it, so they don't spoil an "OK".
        return d.HubChain.Any(h => h.PowerOff == PowerOffState.Blocked) ? PowerOffState.Blocked : PowerOffState.NotSupported;
    }

    private void UpdateView()
    {
        // Hubs
        _grid.Rows.Clear();
        foreach (UsbHub hub in _hubs)
        {
            int i = _grid.Rows.Add(hub.HubType, hub.Label, hub.PowerOffText, string.Join(", ", hub.TrainDevices), hub.DeviceId);
            DataGridViewRow row = _grid.Rows[i];
            row.Tag = hub;
            row.DefaultCellStyle.BackColor = hub.PowerOff switch
            {
                PowerOffState.Allowed => Warn,
                PowerOffState.Blocked => Good,
                _ => Neutral
            };
            row.DefaultCellStyle.ForeColor = Color.Black;
            if (hub.TrainDevices.Count > 0)
                row.DefaultCellStyle.Font = new Font(_grid.Font, FontStyle.Bold);
        }
        _grid.ClearSelection();

        // Train equipment
        _devGrid.Rows.Clear();
        foreach (TrainDevice d in _devices)
        {
            PowerOffState st = ChainState(d);
            string risk = st switch
            {
                PowerOffState.Allowed => "WARNING: Windows may power down a hub or controller on this path",
                PowerOffState.Blocked => "OK - power saving off on the path",
                _ => "Unknown"
            };
            int i = _devGrid.Rows.Add(d.Label, d.KindText, d.ComPorts, $"{d.Vid}:{d.Pid}", d.ChainText, risk);
            DataGridViewRow row = _devGrid.Rows[i];
            row.Tag = d;
            row.DefaultCellStyle.ForeColor = Color.Black;
            row.DefaultCellStyle.BackColor = d.Kind == MatchKind.Other ? Color.White : st switch
            {
                PowerOffState.Allowed => Warn,
                PowerOffState.Blocked => Good,
                _ => Neutral
            };
        }
        _devGrid.ClearSelection();

        // Power plan settings
        _lblPlan.Text = "Active power plan: " + (_ss?.PlanName ?? _lpm?.PlanName ?? "(unknown)");
        _lblAc.Text = "Plugged in:  " + SelectiveSuspend.Describe(_ss?.Ac);
        _lblDc.Text = "On battery:   " + SelectiveSuspend.Describe(_ss?.Dc);
        _lblLpmAc.Text = "Plugged in:  " + Usb3LinkPm.Describe(_lpm?.Ac);
        _lblLpmDc.Text = "On battery:   " + Usb3LinkPm.Describe(_lpm?.Dc);

        // Summary banner
        int allowed = _hubs.Count(h => h.PowerOff == PowerOffState.Allowed);
        int unsupported = _hubs.Count(h => h.PowerOff == PowerOffState.NotSupported);
        bool ssOn = SelectiveSuspend.AnyEnabled(_ss);
        bool lpmOn = Usb3LinkPm.AnyEnabled(_lpm);
        int trainAtRisk = _devices.Count(d => d.Kind != MatchKind.Other && ChainState(d) == PowerOffState.Allowed);

        if (_hubs.Count == 0)
        {
            SetSummary("No USB hubs found. Try Rescan.", Warn);
        }
        else if (allowed == 0 && !ssOn && !lpmOn)
        {
            string extra = unsupported > 0 ? $" ({unsupported} hub/controller(s) have no power setting)" : "";
            SetSummary("All USB power saving is OFF - good for DCS52 stability." + extra, Good);
        }
        else
        {
            var parts = new List<string>();
            if (trainAtRisk > 0) parts.Add($"{trainAtRisk} train device(s) are behind a hub Windows may power down");
            else if (allowed > 0) parts.Add($"{allowed} hub/controller(s) may be turned off by Windows");
            if (ssOn) parts.Add("USB selective suspend is enabled");
            if (lpmOn) parts.Add("USB 3 link power management is on");
            SetSummary("Attention: " + string.Join("; ", parts) + ". Use \"Apply recommended\".", Warn);
        }
    }

    private void SetSummary(string text, Color back)
    {
        _lblSummary.Text = text;
        _lblSummary.Parent!.BackColor = back;
    }

    private async Task RunBusyAsync(Func<Task> work)
    {
        SetBusy(true);
        try { await work(); }
        catch (Exception ex) { Log("ERROR: " + ex.Message); }
        finally { SetBusy(false); }
    }

    private void SetBusy(bool busy)
    {
        UseWaitCursor = busy;
        foreach (Button b in _allButtons) b.Enabled = !busy;
        _cmbLpm.Enabled = !busy;
        _chkAll.Enabled = !busy;
    }

    private void Log(string message)
    {
        _log.AppendText($"[{DateTime.Now:HH:mm:ss}] {message}{Environment.NewLine}");
    }

    private void CopyReport()
    {
        var sb = new StringBuilder();
        sb.AppendLine("USB Power Checker report - " + DateTime.Now.ToString("yyyy-MM-dd HH:mm:ss"));
        sb.AppendLine("OS: " + Environment.OSVersion);
        sb.AppendLine("Power plan: " + (_ss?.PlanName ?? _lpm?.PlanName ?? "(unknown)"));
        if (_ss != null)
        {
            sb.AppendLine("USB selective suspend (plugged in): " + SelectiveSuspend.Describe(_ss.Ac));
            sb.AppendLine("USB selective suspend (battery):    " + SelectiveSuspend.Describe(_ss.Dc));
        }
        if (_lpm != null)
        {
            sb.AppendLine("USB 3 link power management (plugged in): " + Usb3LinkPm.Describe(_lpm.Ac));
            sb.AppendLine("USB 3 link power management (battery):    " + Usb3LinkPm.Describe(_lpm.Dc));
        }
        sb.AppendLine();
        sb.AppendLine("USB controllers and hubs (" + _hubs.Count + "):");
        foreach (UsbHub h in _hubs)
            sb.AppendLine($"  [{h.HubType}] {h.Label} | may turn off: {h.PowerOffText} | {h.DeviceId}");

        sb.AppendLine();
        sb.AppendLine("USB devices listed (" + _devices.Count + "):");
        foreach (TrainDevice d in _devices)
            sb.AppendLine($"  {d.Label} | {d.KindText} | USB {d.Vid}:{d.Pid} | COM: {(d.ComPorts.Length > 0 ? d.ComPorts : "-")} | via: {d.ChainText} | {d.DeviceId}");

        Clipboard.SetText(sb.ToString());
        Log("Report copied to clipboard.");
    }

    private static string? Prompt(IWin32Window owner, string title, string text, string defaultValue)
    {
        using var f = new Form
        {
            Text = title,
            FormBorderStyle = FormBorderStyle.FixedDialog,
            StartPosition = FormStartPosition.CenterParent,
            MaximizeBox = false,
            MinimizeBox = false,
            ShowInTaskbar = false,
            ClientSize = new Size(440, 130)
        };
        var lbl = new Label { Text = text, Left = 10, Top = 10, Width = 420, Height = 40, AutoSize = false };
        var tb = new TextBox { Left = 10, Top = 56, Width = 420, Text = defaultValue };
        var ok = new Button { Text = "OK", Left = 270, Top = 92, Width = 75, DialogResult = DialogResult.OK };
        var cancel = new Button { Text = "Cancel", Left = 355, Top = 92, Width = 75, DialogResult = DialogResult.Cancel };
        f.Controls.AddRange(new Control[] { lbl, tb, ok, cancel });
        f.AcceptButton = ok;
        f.CancelButton = cancel;
        return f.ShowDialog(owner) == DialogResult.OK ? tb.Text.Trim() : null;
    }
}
