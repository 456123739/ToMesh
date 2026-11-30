"""Install a verified converted pack beside the game and preserve originals."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
import shutil

from .jsonio import ConversionError
from .trash import TrashError, trash_path

ORIGINALS_DIRNAME = 'ToMesh-originals'


def _unique(directory: Path, name: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    candidate = directory / name
    if not candidate.exists():
        return candidate
    stem, suffix = candidate.stem, candidate.suffix
    for index in range(2, 10000):
        candidate = directory / f'{stem}-{index}{suffix}'
        if not candidate.exists():
            return candidate
    raise OSError(f'无法为 {name} 分配唯一文件名')


def _inside(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def _trash_old_originals(originals_dir: Path, keep: Path | None, warnings: list[str]) -> list[str]:
    """Move every previously archived original to the recycle bin.

    Failures are reported but do not undo a successful install: the file stays
    in ToMesh-originals and remains recoverable.
    """
    removed = []
    if not originals_dir.is_dir():
        return removed
    for item in sorted(originals_dir.iterdir(), key=lambda p: p.name):
        if keep is not None and item.resolve() == keep.resolve():
            continue
        try:
            removed.append(trash_path(item))
        except Exception as exc:
            warnings.append(f'无法把旧原枪包移入回收站，已保留 {item.name}: {exc}')
    return removed


def install_converted_pack(source: Path, staged_zip: Path, install_dir: Path,
                           originals_dir: Path | None = None,
                           trash_original: bool = False,
                           trash_archived: bool = False) -> dict:
    """Move a verified output into the game folder and archive/trash source.

    Transaction order:
      1. move the already verified ZIP into ``install_dir``;
      2. archive or recycle the original source;
      3. if step 2 fails, move the installed ZIP back to its staging path and
         leave the source untouched.

    A failed recycle request falls back to a normal archive, never permanent
    deletion. With ``trash_archived`` every older backup in ToMesh-originals is
    also recycled after the current install succeeds.
    """
    source = Path(source).resolve()
    staged_zip = Path(staged_zip).resolve()
    install_dir = Path(install_dir).resolve()
    originals_dir = Path(originals_dir).resolve() if originals_dir else install_dir / ORIGINALS_DIRNAME
    if not source.exists():
        raise ConversionError(f'源枪包不存在: {source}')
    if not staged_zip.is_file() or staged_zip.stat().st_size == 0:
        raise ConversionError(f'转换产物不存在或为空: {staged_zip}')
    if not install_dir.is_dir():
        raise ConversionError(f'安装目录不存在: {install_dir}')
    if _inside(install_dir, source) or install_dir == source:
        raise ConversionError('安装目录不能位于源枪包内部')
    if _inside(originals_dir, source) or originals_dir == source:
        raise ConversionError('原枪包目录不能位于源枪包内部')
    if _inside(staged_zip, source):
        raise ConversionError('转换产物不能位于源枪包内部')

    stem = source.stem if source.is_file() else source.name
    output_name = f'{stem}-mesh.zip'
    output = _unique(install_dir, output_name)
    archive = None
    warnings = []
    trashed_old = []

    try:
        shutil.move(str(staged_zip), str(output))
    except Exception as exc:
        raise ConversionError(f'无法把转换产物放入 tacz 目录: {exc}') from exc

    # From this point on, any original-move failure rolls back the new ZIP.
    try:
        if trash_original:
            try:
                trash_path(source)
                action = 'trashed'
            except Exception as exc:
                warnings.append(f'回收站操作失败，已改为归档原枪包: {exc}')
                action = 'archived_fallback'
                originals_dir.mkdir(parents=True, exist_ok=True)
                stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
                suffix = source.suffix if source.is_file() else ''
                archive = _unique(originals_dir, f'{stem}-{stamp}{suffix}')
                shutil.move(str(source), str(archive))
        else:
            originals_dir.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
            suffix = source.suffix if source.is_file() else ''
            archive = _unique(originals_dir, f'{stem}-{stamp}{suffix}')
            shutil.move(str(source), str(archive))
            action = 'archived'
        if trash_archived:
            trashed_old = _trash_old_originals(originals_dir, archive, warnings)
    except Exception as exc:
        # Keep the verified ZIP available for inspection by moving it back to
        # the staging path instead of deleting it.
        try:
            if output.exists():
                staged_zip.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(output), str(staged_zip))
        except OSError:
            pass
        raise ConversionError(f'原枪包归档/回收失败，已撤销安装并保留源枪包: {exc}') from exc

    return {
        'installed_zip': str(output),
        'installed_name': output.name,
        'source': str(source),
        'original_action': action,
        'original_backup': str(archive) if archive else None,
        'originals_dir': str(originals_dir),
        'trashed_old_originals': trashed_old,
        'warnings': warnings,
    }
