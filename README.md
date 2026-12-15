# FileCopy

A desktop application for copying photos, videos, and other files from an
Android phone connected over USB.

## Requirements

- Python 3.10 or later with `tkinter` (included with the official Python
  distribution for Windows).
- Windows Portable Devices (WPD) support to use MTP.
- Android Platform Tools (`adb`) on `PATH` and USB debugging authorized to use
  ADB.
- Windows N may require the Media Feature Pack for WPD.

Install the MTP dependency from this folder:

```powershell
python -m pip install -r requirements.txt
```

The app accesses shared storage exposed by the phone, not private app data.
ADB starts at `/storage/emulated/0`; MTP displays the storage locations made
available by the device.

## Run

Open a terminal in this folder and run:

```powershell
python main.py
```

ADB is the default method. Choose MTP from **Method** to copy without enabling
USB debugging. Unlock the phone and select **File transfer** in its USB
notification/settings. Click **Refresh devices**, select the phone, browse its
folders, and add files or folders to the queue. Choose a local destination and
click **Start copy**. Existing destination paths are overwritten only after
confirmation.

MTP uses `winmtp` over the Windows WPD API. The library is in beta, and MTP
compatibility may vary by device manufacturer and Android version.

## Performance

With ADB, sibling selections are grouped into one `adb pull` operation, and
folders are copied recursively. MTP keeps a WPD session open and transfers
files sequentially while preserving directory structure and timestamps.
Transfer time depends on the phone, cable, USB mode, and file count and size.
For large batches of small files, compare both methods on your devices.

## Tests

```powershell
python -m unittest discover -v
```
