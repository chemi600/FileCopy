from __future__ import annotations

import posixpath
import shutil
import subprocess
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Callable, Iterable


STORAGE_ROOT = "/storage/emulated/0"


class AdbError(RuntimeError):
    pass


class TransferCancelled(RuntimeError):
    pass


@dataclass(frozen=True)
class Device:
    serial: str
    state: str
    details: str
    display_name: str | None = None

    @property
    def label(self) -> str:
        if self.display_name:
            return f"{self.display_name} [{self.serial[-8:]}] ({self.state})"
        return f"{self.serial} ({self.state})"


@dataclass(frozen=True)
class RemoteEntry:
    name: str
    is_directory: bool
    modified_at: float | None = None


@dataclass(frozen=True)
class TransferGroup:
    remote_parent: str
    sources: tuple[str, ...]
    local_parent: Path


def plan_transfer_groups(
    remote_paths: Iterable[str], storage_root: str, destination: Path
) -> list[TransferGroup]:
    root = posixpath.normpath(storage_root)
    normalized_paths = sorted(
        {posixpath.normpath(path) for path in remote_paths},
        key=lambda path: (path.count("/"), path),
    )
    selected: list[str] = []
    for path in normalized_paths:
        if path == root or posixpath.commonpath((root, path)) != root:
            raise AdbError(f"Path is outside the allowed storage area: {path}")
        if not any(path.startswith(parent.rstrip("/") + "/") for parent in selected):
            selected.append(path)

    grouped: dict[str, list[str]] = {}
    for path in selected:
        grouped.setdefault(posixpath.dirname(path), []).append(path)

    groups = []
    for remote_parent, sources in sorted(grouped.items()):
        relative_parent = posixpath.relpath(remote_parent, root)
        local_parent = destination
        if relative_parent != ".":
            local_parent = destination.joinpath(*PurePosixPath(relative_parent).parts)
        groups.append(
            TransferGroup(
                remote_parent=remote_parent,
                sources=tuple(sorted(sources)),
                local_parent=local_parent,
            )
        )
    return groups


class AdbClient:
    def __init__(self, adb_path: str | None = None):
        self.adb_path = adb_path or shutil.which("adb") or "adb"

    def _run(
        self, *args: str, serial: str | None = None, timeout: float = 20
    ) -> subprocess.CompletedProcess[str]:
        command = [self.adb_path]
        if serial:
            command.extend(("-s", serial))
        command.extend(args)
        try:
            result = subprocess.run(
                command,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                check=False,
            )
        except FileNotFoundError as error:
            raise AdbError(
                "ADB was not found. Install Android Platform Tools and add it to PATH."
            ) from error
        except subprocess.TimeoutExpired as error:
            raise AdbError("ADB took too long to respond.") from error
        if result.returncode:
            detail = (result.stderr or result.stdout).strip()
            raise AdbError(detail or f"ADB exited with code {result.returncode}.")
        return result

    def list_devices(self) -> list[Device]:
        result = self._run("devices", "-l")
        devices = []
        for line in result.stdout.splitlines()[1:]:
            fields = line.split()
            if len(fields) >= 2:
                devices.append(
                    Device(
                        serial=fields[0],
                        state=fields[1],
                        details=" ".join(fields[2:]),
                    )
                )
        return devices

    @staticmethod
    def _shell_quote(value: str) -> str:
        return "'" + value.replace("'", "'\\''") + "'"

    def list_directory(self, serial: str, remote_path: str) -> list[RemoteEntry]:
        path = posixpath.normpath(remote_path)
        command = f"ls -1Ap -- {self._shell_quote(path)}"
        result = self._run("shell", command, serial=serial)
        entries = []
        for line in result.stdout.splitlines():
            name = line.rstrip("\r")
            if not name or name in (".", "..", "./", "../"):
                continue
            is_directory = name.endswith("/")
            if is_directory:
                name = name[:-1]
            if name:
                entries.append(RemoteEntry(name=name, is_directory=is_directory))
        return sorted(entries, key=lambda entry: (not entry.is_directory, entry.name.casefold()))

    def copy_paths(
        self,
        serial: str,
        remote_paths: Iterable[str],
        destination: Path,
        storage_root: str = STORAGE_ROOT,
        cancel_event: threading.Event | None = None,
        on_progress: Callable[[int, int, str, str | None], None] | None = None,
    ) -> list[str]:
        groups = plan_transfer_groups(remote_paths, storage_root, destination)
        failures = []
        for index, group in enumerate(groups, start=1):
            if cancel_event and cancel_event.is_set():
                raise TransferCancelled("Copy cancelled.")
            group.local_parent.mkdir(parents=True, exist_ok=True)
            command = [
                self.adb_path,
                "-s",
                serial,
                "pull",
                "-a",
                *group.sources,
                str(group.local_parent),
            ]
            failure = self._run_pull(command, cancel_event)
            if failure:
                failures.append(f"{group.remote_parent}: {failure}")
            if on_progress:
                on_progress(index, len(groups), group.remote_parent, failure)
        return failures

    @staticmethod
    def _run_pull(
        command: list[str], cancel_event: threading.Event | None
    ) -> str | None:
        try:
            with tempfile.TemporaryFile() as output:
                process = subprocess.Popen(command, stdout=output, stderr=subprocess.STDOUT)
                while process.poll() is None:
                    if cancel_event and cancel_event.wait(0.1):
                        process.terminate()
                        try:
                            process.wait(timeout=3)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.wait()
                        raise TransferCancelled("Copy cancelled.")
                    if not cancel_event:
                        time.sleep(0.1)
                output.seek(0, 2)
                output.seek(max(0, output.tell() - 8192))
                detail = output.read().decode("utf-8", errors="replace").strip()
                if process.returncode:
                    return detail or f"ADB exited with code {process.returncode}."
                return None
        except FileNotFoundError as error:
            raise AdbError(
                "ADB was not found. Install Android Platform Tools and add it to PATH."
            ) from error
