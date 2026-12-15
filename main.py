from __future__ import annotations

import queue
import threading
import tkinter as tk
from pathlib import Path, PurePosixPath
from tkinter import filedialog, messagebox, ttk
from typing import Callable, TypeVar

from adb_client import (
    STORAGE_ROOT,
    AdbClient,
    Device,
    RemoteEntry,
    TransferCancelled,
)
from mtp_client import MtpClient

T = TypeVar("T")


class FileCopyApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("FileCopy - Copy from Android")
        self.root.geometry("1020x720")
        self.root.minsize(800, 580)

        self.adb = AdbClient()
        self.mtp = MtpClient()
        self.active_backend = "ADB"
        self.devices: dict[str, Device] = {}
        self.current_path = STORAGE_ROOT
        self.entries: dict[str, RemoteEntry] = {}
        self.queued_paths: list[tuple[str, bool, float | None]] = []
        self.queued_device_serial: str | None = None
        self.events: queue.Queue[tuple] = queue.Queue()
        self.busy = False
        self.transfer_active = False
        self.cancel_event: threading.Event | None = None

        self._build_ui()
        self.root.protocol("WM_DELETE_WINDOW", self._close)
        self.root.after(100, self._poll_events)
        self.refresh_devices()

    def _build_ui(self) -> None:
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(1, weight=1)

        connection = ttk.Frame(self.root, padding=(12, 12, 12, 6))
        connection.grid(row=0, column=0, sticky="ew")
        connection.columnconfigure(1, weight=1)
        connection.columnconfigure(3, weight=2)
        ttk.Label(connection, text="Method:").grid(row=0, column=0, padx=(0, 8))
        self.backend_var = tk.StringVar(value="ADB")
        self.backend_combo = ttk.Combobox(
            connection,
            textvariable=self.backend_var,
            values=("ADB", "MTP"),
            state="readonly",
        )
        self.backend_combo.grid(row=0, column=1, sticky="ew", padx=(0, 12))
        self.backend_combo.bind("<<ComboboxSelected>>", self._backend_selected)
        ttk.Label(connection, text="Dispositivo Android:").grid(
            row=0, column=2, padx=(0, 8)
        )
        self.device_var = tk.StringVar()
        self.device_combo = ttk.Combobox(
            connection, textvariable=self.device_var, state="readonly"
        )
        self.device_combo.grid(row=0, column=3, sticky="ew")
        self.device_combo.bind("<<ComboboxSelected>>", self._device_selected)
        self.refresh_button = ttk.Button(
            connection, text="Refresh devices", command=self.refresh_devices
        )
        self.refresh_button.grid(row=0, column=4, padx=(8, 0))

        browser = ttk.LabelFrame(self.root, text="Phone contents", padding=10)
        browser.grid(row=1, column=0, sticky="nsew", padx=12, pady=6)
        browser.columnconfigure(0, weight=1)
        browser.rowconfigure(1, weight=1)
        navigation = ttk.Frame(browser)
        navigation.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        self.up_button = ttk.Button(navigation, text="Up", command=self._go_up)
        self.up_button.pack(side="left")
        self.path_var = tk.StringVar(value=STORAGE_ROOT)
        ttk.Label(navigation, textvariable=self.path_var).pack(
            side="left", padx=10, fill="x", expand=True
        )
        self.reload_button = ttk.Button(
            navigation, text="Refresh folder", command=self._load_current_directory
        )
        self.reload_button.pack(side="right")

        columns = ("kind",)
        self.file_table = ttk.Treeview(
            browser, columns=columns, show="tree headings", selectmode="extended"
        )
        self.file_table.heading("#0", text="Nombre")
        self.file_table.heading("kind", text="Tipo")
        self.file_table.column("#0", width=650, stretch=True)
        self.file_table.column("kind", width=120, stretch=False, anchor="w")
        self.file_table.grid(row=1, column=0, sticky="nsew")
        self.file_table.bind("<Double-1>", self._open_selected_directory)
        scrollbar = ttk.Scrollbar(browser, orient="vertical", command=self.file_table.yview)
        scrollbar.grid(row=1, column=1, sticky="ns")
        self.file_table.configure(yscrollcommand=scrollbar.set)
        self.add_button = ttk.Button(
            browser, text="Add selection to copy", command=self._add_selection
        )
        self.add_button.grid(row=2, column=0, sticky="e", pady=(8, 0))

        queue_frame = ttk.LabelFrame(self.root, text="Selected items", padding=10)
        queue_frame.grid(row=2, column=0, sticky="ew", padx=12, pady=6)
        queue_frame.columnconfigure(0, weight=1)
        self.queue_list = tk.Listbox(queue_frame, height=5, selectmode="extended")
        self.queue_list.grid(row=0, column=0, sticky="ew")
        queue_scrollbar = ttk.Scrollbar(
            queue_frame, orient="vertical", command=self.queue_list.yview
        )
        queue_scrollbar.grid(row=0, column=1, sticky="ns")
        self.queue_list.configure(yscrollcommand=queue_scrollbar.set)
        self.remove_button = ttk.Button(
            queue_frame, text="Remove selected", command=self._remove_queued
        )
        self.remove_button.grid(row=0, column=2, padx=(8, 0), sticky="n")

        destination_frame = ttk.Frame(self.root, padding=(12, 6, 12, 4))
        destination_frame.grid(row=3, column=0, sticky="ew")
        destination_frame.columnconfigure(1, weight=1)
        ttk.Label(destination_frame, text="Save to:").grid(
            row=0, column=0, padx=(0, 8)
        )
        self.destination_var = tk.StringVar()
        self.destination_entry = ttk.Entry(
            destination_frame, textvariable=self.destination_var
        )
        self.destination_entry.grid(row=0, column=1, sticky="ew")
        self.destination_button = ttk.Button(
            destination_frame, text="Browse...", command=self._choose_destination
        )
        self.destination_button.grid(row=0, column=2, padx=(8, 0))

        controls = ttk.Frame(self.root, padding=(12, 4, 12, 12))
        controls.grid(row=4, column=0, sticky="ew")
        controls.columnconfigure(1, weight=1)
        self.start_button = ttk.Button(
            controls, text="Start copy", command=self._start_transfer
        )
        self.start_button.grid(row=0, column=0, padx=(0, 8))
        self.cancel_button = ttk.Button(
            controls, text="Cancel", command=self._cancel_transfer, state="disabled"
        )
        self.cancel_button.grid(row=0, column=1, sticky="w")
        self.progress = ttk.Progressbar(controls, mode="indeterminate", length=220)
        self.progress.grid(row=0, column=2, sticky="e")
        self.status_var = tk.StringVar(
            value="Connect your phone via USB and authorize ADB."
        )
        ttk.Label(self.root, textvariable=self.status_var, anchor="w", padding=(12, 4)).grid(
            row=5, column=0, sticky="ew"
        )

    def _submit(
        self,
        task: Callable[[], T],
        on_success: Callable[[T], None],
        on_error: Callable[[Exception], None] | None = None,
        transfer: bool = False,
    ) -> None:
        if self.busy:
            return
        self.busy = True
        self.transfer_active = transfer
        self._set_controls()
        if transfer:
            self.progress.configure(mode="indeterminate", value=0)
            self.progress.start(12)
            self.cancel_event = threading.Event()

        def run() -> None:
            try:
                result = task()
                self.events.put(("done", result, on_success, on_error, None))
            except Exception as error:
                self.events.put(("done", None, on_success, on_error, error))

        threading.Thread(target=run, daemon=True).start()

    def _poll_events(self) -> None:
        try:
            while True:
                event = self.events.get_nowait()
                if event[0] == "progress":
                    _, current, total, path, failure = event
                    suffix = " (error)" if failure else ""
                    if total:
                        status = f"Copying group {current} of {total}: {path}"
                    else:
                        status = f"Processed {current} files; current: {path}"
                    self.status_var.set(status + suffix)
                    continue
                _, result, on_success, on_error, error = event
                self.busy = False
                self.transfer_active = False
                self.progress.stop()
                self.cancel_button.configure(state="disabled")
                self._set_controls()
                if error is not None:
                    if on_error:
                        on_error(error)
                    else:
                        self._show_error(error)
                else:
                    on_success(result)
        except queue.Empty:
            pass
        self.root.after(100, self._poll_events)

    def _set_controls(self) -> None:
        for control in (
            self.backend_combo,
            self.refresh_button,
            self.device_combo,
            self.up_button,
            self.reload_button,
            self.file_table,
            self.add_button,
            self.remove_button,
            self.destination_entry,
            self.destination_button,
            self.start_button,
        ):
            control.state(["disabled"] if self.busy else ["!disabled"])
        if self.transfer_active:
            self.cancel_button.configure(state="normal")
        elif not self.busy:
            self.cancel_button.configure(state="disabled")

    def refresh_devices(self) -> None:
        self.status_var.set("Searching for devices...")
        backend = self.active_backend
        client = self.adb if backend == "ADB" else self.mtp

        def completed(devices: list[Device]) -> None:
            self.devices = {device.label: device for device in devices}
            values = list(self.devices)
            self.device_combo.configure(values=values)
            if not values:
                self.device_var.set("")
                if self.active_backend == "ADB":
                    message = "No devices found. Check the cable and USB debugging."
                else:
                    message = (
                        "No MTP devices found. Unlock your phone and select "
                        "'File transfer' in the USB options."
                    )
                self.status_var.set(message)
                self._clear_entries()
                return
            selected = next(
                (
                    label
                    for label, device in self.devices.items()
                    if device.state in ("device", "MTP")
                ),
                values[0],
            )
            self.device_var.set(selected)
            self._select_device(self.devices[selected])

        self._submit(
            client.list_devices,
            completed,
            on_error=lambda error: self._show_error(error),
        )

    def _backend_selected(self, _event=None) -> None:
        selected = self.backend_var.get()
        if selected == self.active_backend:
            return
        if self.queued_paths and not messagebox.askyesno(
            "Change method",
            "Changing the method will clear the current selection. Continue?",
        ):
            self.backend_var.set(self.active_backend)
            return
        if self.queued_paths:
            self.queued_paths.clear()
            self.queue_list.delete(0, "end")
            self.queued_device_serial = None
        self.active_backend = selected
        self.devices.clear()
        self.device_combo.configure(values=())
        self.device_var.set("")
        self._clear_entries()
        self.current_path = STORAGE_ROOT if selected == "ADB" else ""
        self.path_var.set(self.current_path or "Device root")
        self.refresh_devices()

    def _device_selected(self, _event=None) -> None:
        device = self.devices.get(self.device_var.get())
        if device:
            self._select_device(device)

    def _select_device(self, device: Device) -> None:
        if device.state not in ("device", "MTP"):
            if self.active_backend == "ADB" and device.state == "unauthorized":
                message = "Authorize USB debugging using the prompt on your phone."
            else:
                message = (
                    f"Device state: {device.state}. Check that it is unlocked and available."
                )
            self.status_var.set(message)
            self._clear_entries()
            return
        self._load_directory(STORAGE_ROOT if self.active_backend == "ADB" else "")

    def _load_current_directory(self) -> None:
        self._load_directory(self.current_path)

    def _load_directory(self, path: str) -> None:
        device = self.devices.get(self.device_var.get())
        if not device or device.state not in ("device", "MTP"):
            self.status_var.set("Select an available device.")
            return
        self.status_var.set("Loading folder contents...")
        client = self.adb if self.active_backend == "ADB" else self.mtp

        def completed(entries: list[RemoteEntry]) -> None:
            self.current_path = path
            self.path_var.set(path or "Device root")
            self.entries.clear()
            self.file_table.delete(*self.file_table.get_children())
            for index, entry in enumerate(entries):
                item_id = str(index)
                self.entries[item_id] = entry
                self.file_table.insert(
                    "",
                    "end",
                    iid=item_id,
                    text=entry.name,
                    values=("Folder" if entry.is_directory else "File",),
                )
            self.status_var.set(f"{len(entries)} items in folder.")

        self._submit(
            lambda: client.list_directory(device.serial, path),
            completed,
            on_error=lambda error: self._show_error(error),
        )

    def _clear_entries(self) -> None:
        self.entries.clear()
        self.file_table.delete(*self.file_table.get_children())

    def _go_up(self) -> None:
        if self.active_backend == "MTP":
            if not self.current_path:
                return
            parent = str(PurePosixPath(self.current_path).parent)
            self._load_directory("" if parent == "." else parent)
            return
        if self.current_path == STORAGE_ROOT:
            return
        parent = str(PurePosixPath(self.current_path).parent)
        if parent != STORAGE_ROOT and not parent.startswith(STORAGE_ROOT + "/"):
            parent = STORAGE_ROOT
        self._load_directory(parent)

    def _open_selected_directory(self, event) -> None:
        item_id = self.file_table.identify_row(event.y)
        entry = self.entries.get(item_id)
        if entry and entry.is_directory:
            self._load_directory(self._join_remote(self.current_path, entry.name))

    def _join_remote(self, parent: str, name: str) -> str:
        return f"{parent.rstrip('/')}/{name}" if parent else name

    def _add_selection(self) -> None:
        selected = self.file_table.selection()
        if not selected:
            self.status_var.set("Select one or more files or folders.")
            return
        device = self.devices.get(self.device_var.get())
        if not device:
            self.status_var.set("Select an available device.")
            return
        if self.queued_paths and self.queued_device_serial != device.serial:
            messagebox.showwarning(
                "Different device",
                "The queued selection belongs to another device. Remove those items "
                "before adding files from this phone.",
            )
            return
        self.queued_device_serial = device.serial
        for item_id in selected:
            entry = self.entries[item_id]
            remote_path = self._join_remote(self.current_path, entry.name)
            queued = (remote_path, entry.is_directory, entry.modified_at)
            if not any(path == remote_path for path, _, _ in self.queued_paths):
                self.queued_paths.append(queued)
                self.queue_list.insert("end", remote_path)
        self.status_var.set(f"{len(self.queued_paths)} items queued for copying.")

    def _remove_queued(self) -> None:
        for index in reversed(self.queue_list.curselection()):
            self.queue_list.delete(index)
            del self.queued_paths[index]
        if not self.queued_paths:
            self.queued_device_serial = None

    def _choose_destination(self) -> None:
        selected = filedialog.askdirectory(title="Choose a destination folder")
        if selected:
            self.destination_var.set(selected)

    def _start_transfer(self) -> None:
        device = self.devices.get(self.device_var.get())
        destination_text = self.destination_var.get().strip()
        if not device or device.state not in ("device", "MTP"):
            messagebox.showwarning("No device", "Select an available device.")
            return
        if not self.queued_paths:
            messagebox.showwarning("Nothing selected", "Add files or folders to the copy queue.")
            return
        if self.queued_device_serial != device.serial:
            messagebox.showwarning(
                "Different device",
                "The queued selection belongs to another device. Clear the queue and "
                "select the files again.",
            )
            return
        if not destination_text:
            messagebox.showwarning("No destination", "Choose a destination folder.")
            return
        destination = Path(destination_text).expanduser()
        selections = tuple(self.queued_paths)
        backend = self.active_backend
        existing = []
        for remote_path, _, _ in selections:
            relative_path = remote_path
            if backend == "ADB":
                relative_path = remote_path.removeprefix(STORAGE_ROOT).lstrip("/")
            existing.append(
                destination.joinpath(*PurePosixPath(relative_path).parts)
            )
        existing = [path for path in existing if path.exists()]
        if existing and not messagebox.askyesno(
            "Files already exist",
            "Some destination paths already exist. Merge folders and overwrite "
            "files with matching names?",
        ):
            return

        self.status_var.set("Preparing copy...")

        def do_copy() -> list[str]:
            progress = lambda current, total, path, failure: self.events.put(
                ("progress", current, total, path, failure)
            )
            if backend == "ADB":
                return self.adb.copy_paths(
                    device.serial,
                    [path for path, _, _ in selections],
                    destination,
                    cancel_event=self.cancel_event,
                    on_progress=progress,
                )
            return self.mtp.copy_paths(
                device.serial,
                selections,
                destination,
                cancel_event=self.cancel_event,
                on_progress=progress,
            )

        def completed(failures: list[str]) -> None:
            self.cancel_event = None
            if failures:
                self.status_var.set(
                    f"Copy finished with {len(failures)} item(s) failed."
                )
                messagebox.showerror(
                    "Copy incomplete",
                    "Some items could not be copied:\n\n"
                    + "\n\n".join(failures[:3]),
                )
            else:
                self.progress.configure(mode="determinate", value=100, maximum=100)
                self.status_var.set("Copy complete.")

        def failed(error: Exception) -> None:
            self.cancel_event = None
            self.status_var.set(
                "Copy cancelled."
                if isinstance(error, TransferCancelled)
                else "Copy failed."
            )
            if not isinstance(error, TransferCancelled):
                self._show_error(error)

        self._submit(do_copy, completed, on_error=failed, transfer=True)

    def _cancel_transfer(self) -> None:
        if self.cancel_event:
            self.cancel_event.set()
            self.cancel_button.configure(state="disabled")
            self.status_var.set("Cancelling copy...")

    def _show_error(self, error: Exception) -> None:
        self.status_var.set(f"Error: {error}")
        messagebox.showerror("Error", str(error))

    def _close(self) -> None:
        if self.transfer_active:
            if not messagebox.askyesno(
                "Copy in progress", "Cancel the copy and close the application?"
            ):
                return
            self._cancel_transfer()
            self.root.after(200, self._close_when_idle)
            return
        self.root.destroy()

    def _close_when_idle(self) -> None:
        if self.transfer_active:
            self.root.after(200, self._close_when_idle)
        else:
            self.root.destroy()


def main() -> None:
    root = tk.Tk()
    FileCopyApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
