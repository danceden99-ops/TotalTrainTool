USB_Power_Checker
=================
Checks and changes the Windows 11 USB power saving settings that can make a DCS52 (or other
train interface) USB connection drop out.

Build:  install the .NET 8 SDK, then run build.bat  ->  dist\USB_Power_Checker.exe (single file, run as administrator)

What it shows / changes
- Every USB host controller (xHCI), root hub and generic USB hub: "Allow the computer to turn off this device to save power"
- Power plan > USB settings > USB selective suspend setting (plugged in and battery)
- Power plan > USB settings > USB 3 Link Power Management (hidden in Windows, still changeable here)
- Train equipment (DCS52, NCE USB interface, LocoBuffer-USB/NG, Lenz LI-USB, EVOX, TCS/LCC, ...) with its
  COM port and the chain of hubs it is plugged into.

How train equipment is recognised
1. USB IDs you saved in train_devices.txt (next to the exe)
2. A short built-in list of USB IDs known for certain
3. Keywords in the device name / manufacturer (DCS52, EVOX, NCE, LocoBuffer, LT-50, LCC, Lenz, Bachmann ...)
4. Any USB-serial (COM port) device, shown as "Possible"
Tick "Show all USB devices", select your DCS52, and use "Remember selected as train equipment" to save its ID.

train_devices.txt format (one per line, # = comment):
    0403:6001 = My DCS52
