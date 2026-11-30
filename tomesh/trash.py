"""Cross-platform "move to recycle bin" helpers.

The Windows path uses the shell's SHFileOperation with FOF_ALLOWUNDO, which
places the item in the normal Recycle Bin. Linux uses `gio trash` when
available and otherwise follows the XDG Trash specification. macOS uses
Finder through AppleScript. No third-party package is required.
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from urllib.parse import quote


class TrashError(RuntimeError):
    pass


def _check_removed(path: Path):
    if path.exists():
        raise TrashError(f'无法移入回收站，文件仍存在: {path}')
    return str(path)


def _windows_trash(path: Path):
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [
            ('hwnd', wintypes.HWND),
            ('wFunc', wintypes.UINT),
            ('pFrom', wintypes.LPCWSTR),
            ('pTo', wintypes.LPCWSTR),
            ('fFlags', wintypes.USHORT),
            ('fAnyOperationsAborted', wintypes.BOOL),
            ('hNameMappings', ctypes.c_void_p),
            ('lpszProgressTitle', wintypes.LPCWSTR),
        ]

    # FO_DELETE; allow undo, suppress prompts/errors. Paths require a double
    # NUL terminator for SHFileOperationW.
    op = SHFILEOPSTRUCTW()
    op.hwnd = None
    op.wFunc = 3
    op.pFrom = str(path) + '\0'
    op.pTo = None
    op.fFlags = 0x40 | 0x10 | 0x4 | 0x400  # ALLOWUNDO | NOCONFIRMATION | SILENT | NOERRORUI
    op.fAnyOperationsAborted = False
    op.hNameMappings = None
    op.lpszProgressTitle = None
    shell = ctypes.WinDLL('shell32', use_last_error=True)
    shell.SHFileOperationW.argtypes = [ctypes.POINTER(SHFILEOPSTRUCTW)]
    shell.SHFileOperationW.restype = ctypes.c_int
    result = shell.SHFileOperationW(ctypes.byref(op))
    if result != 0 or op.fAnyOperationsAborted:
        raise TrashError(f'Windows 回收站操作失败 (code={result}, aborted={bool(op.fAnyOperationsAborted)})')
    return _check_removed(path)


def _linux_trash(path: Path):
    # Prefer the desktop trash implementation: it handles mount points and
    # .trash directories correctly. In headless CI, fall back to XDG Trash.
    gio = shutil.which('gio')
    if gio:
        try:
            subprocess.run([gio, 'trash', '--', str(path)], check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return _check_removed(path)
        except (OSError, subprocess.CalledProcessError):
            pass  # fall back to a local XDG trash below

    data_home = Path(os.environ.get('XDG_DATA_HOME') or (Path.home() / '.local' / 'share'))
    trash = data_home / 'Trash'
    files = trash / 'files'
    info = trash / 'info'
    files.mkdir(parents=True, exist_ok=True)
    info.mkdir(parents=True, exist_ok=True)
    stem = path.name
    candidate = files / stem
    counter = 1
    while candidate.exists():
        candidate = files / f'{stem}.{counter}'
        counter += 1
    info_path = info / (candidate.name + '.trashinfo')
    try:
        shutil.move(str(path), str(candidate))
        info_path.write_text(
            '[Trash Info]\n'
            f'Path={quote(str(path))}\n'
            f'DeletionDate={time.strftime("%Y-%m-%dT%H:%M:%S")}\n',
            encoding='utf-8')
    except Exception:
        # Do not lose the original if metadata writing fails.
        if candidate.exists() and not path.exists():
            shutil.move(str(candidate), str(path))
        info_path.unlink(missing_ok=True)
        raise
    return _check_removed(path)


def _mac_trash(path: Path):
    script = 'tell application "Finder" to delete POSIX file ' + repr(str(path))
    try:
        subprocess.run(['osascript', '-e', script], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise TrashError(f'macOS 回收站操作失败: {exc}') from exc
    return _check_removed(path)


def trash_path(path: Path):
    """Move a file or directory to the platform recycle bin.

    Raises TrashError on failure; callers must fall back to a safe archive,
    never delete permanently.
    """
    target = Path(path).resolve()
    if not target.exists():
        raise TrashError(f'要删除的路径不存在: {target}')
    if target.is_symlink():
        raise TrashError(f'拒绝把符号链接移入回收站: {target}')
    if sys.platform == 'win32':
        return _windows_trash(target)
    if sys.platform == 'darwin':
        return _mac_trash(target)
    return _linux_trash(target)
