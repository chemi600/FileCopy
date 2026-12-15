from __future__ import annotations

import os
import posixpath
import threading
from pathlib import Path, PurePosixPath
from typing import Callable, Iterable

from adb_client import Device, RemoteEntry, TransferCancelled


class MtpError(RuntimeError):
    pass


class MtpClient:
    def __init__(self, library=None):
        self._library_override = library

    def _library(self):
        if self._library_override is not None:
            return self._library_override
        if os.name != "nt":
            raise MtpError("MTP/WPD is only available on Windows.")
        try:
            import winmtp
        except ImportError as error:
            raise MtpError(
                "The MTP dependency is not installed. Run "
                "'python -m pip install -r requirements.txt'."
            ) from error
        return winmtp

    def list_devices(self) -> list[Device]:
        library = self._library()
        if not library.is_available():
            raise MtpError(
                "Windows Portable Devices (WPD) is unavailable. "
                "On Windows N, install the Media Feature Pack."
            )
        return [
            Device(
                serial=device.device_id,
                state="MTP",
                details=device.device_id,
                display_name=device.name,
            )
            for device in library.list_devices()
        ]

    def _connect(self, serial: str, library=None):
        library = library or self._library()
        if not library.is_available():
            raise MtpError("Windows Portable Devices (WPD) is unavailable.")
        return library.connect(serial)

    def list_directory(self, serial: str, remote_path: str) -> list[RemoteEntry]:
        device = self._connect(serial)
        with device.session(read_only=True) as session:
            items = session.listdir(remote_path.strip("/"))
        if not items and not remote_path.strip("/") and device.is_locked():
            raise MtpError(
                "The phone is not exposing its storage. Unlock it and select "
                "'File transfer' in the USB mode settings."
            )
        return sorted(
            (
                RemoteEntry(
                    name=item.name,
                    is_directory=item.is_dir,
                    modified_at=item.mtime,
                )
                for item in items
            ),
            key=lambda entry: (not entry.is_directory, entry.name.casefold()),
        )

    @staticmethod
    def _normalize_selections(
        selections: Iterable[tuple[str, bool, float | None]],
    ) -> list[tuple[str, bool, float | None]]:
        normalized = []
        seen = set()
        for path, is_directory, modified_at in selections:
            path = path.replace("\\", "/").strip("/")
            segments = [part for part in path.split("/") if part and part != "."]
            if not segments or any(part == ".." for part in segments):
                raise MtpError(f"Invalid MTP path: {path!r}")
            path = "/".join(segments)
            if path not in seen:
                normalized.append((path, is_directory, modified_at))
                seen.add(path)

        normalized.sort(key=lambda selection: (selection[0].count("/"), selection[0]))
        selected: list[tuple[str, bool, float | None]] = []
        for selection in normalized:
            path = selection[0]
            if not any(
                is_directory and path.startswith(parent.rstrip("/") + "/")
                for parent, is_directory, _ in selected
            ):
                selected.append(selection)
        return selected

    @staticmethod
    def _local_path(destination: Path, remote_path: str) -> Path:
        return destination.joinpath(*PurePosixPath(remote_path).parts)

    @staticmethod
    def _join_remote(parent: str, name: str) -> str:
        return f"{parent.rstrip('/')}/{name}" if parent else name

    def copy_paths(
        self,
        serial: str,
        selections: Iterable[tuple[str, bool, float | None]],
        destination: Path,
        cancel_event: threading.Event | None = None,
        on_progress: Callable[[int, int, str, str | None], None] | None = None,
    ) -> list[str]:
        library = self._library()
        items = self._normalize_selections(selections)
        device = self._connect(serial, library)
        failures = []
        transferred = 0

        def check_cancelled() -> bool:
            return bool(cancel_event and cancel_event.is_set())

        def download(
            session,
            remote_path: str,
            local_path: Path,
            modified_at: float | None,
        ) -> None:
            nonlocal transferred
            if check_cancelled():
                raise TransferCancelled("Copy cancelled.")
            local_path.parent.mkdir(parents=True, exist_ok=True)
            failure = None
            try:
                session.download(
                    remote_path,
                    local_path,
                    overwrite=True,
                    cancel_check=check_cancelled,
                )
                if modified_at:
                    os.utime(local_path, (modified_at, modified_at))
            except library.MTPCancelledError as error:
                raise TransferCancelled("Copy cancelled.") from error
            except (
                library.MTPDeviceNotFoundError,
                library.MTPDeviceLockedError,
                library.MTPTimeoutError,
                library.WPDNotAvailableError,
            ) as error:
                raise MtpError(str(error)) from error
            except library.MTPError as error:
                failure = f"{remote_path}: {error}"
                failures.append(failure)
            transferred += 1
            if on_progress:
                on_progress(transferred, 0, remote_path, failure)

        with device.session(read_only=True) as session:
            for remote_path, is_directory, modified_at in items:
                if check_cancelled():
                    raise TransferCancelled("Copy cancelled.")
                local_path = self._local_path(destination, remote_path)
                if not is_directory:
                    download(session, remote_path, local_path, modified_at)
                    continue

                local_path.mkdir(parents=True, exist_ok=True)
                stack = [(remote_path, local_path)]
                while stack:
                    if check_cancelled():
                        raise TransferCancelled("Copy cancelled.")
                    remote_directory, local_directory = stack.pop()
                    for item in session.listdir(remote_directory):
                        child_remote = self._join_remote(remote_directory, item.name)
                        child_local = local_directory / item.name
                        if item.is_dir:
                            child_local.mkdir(parents=True, exist_ok=True)
                            stack.append((child_remote, child_local))
                        else:
                            download(
                                session,
                                child_remote,
                                child_local,
                                item.mtime,
                            )
        return failures
