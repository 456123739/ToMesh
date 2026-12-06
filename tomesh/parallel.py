"""Bounded parallel geometry conversion for bulk gun packs.

Workers read one source geometry and write one compact JSON file to a staging
folder. They never return a large mesh document through IPC, which keeps the
parent process and the pickle queues bounded for 1000+ guns. Four workers is
an intentional default: it matches the supported 4-core target and avoids
turning a 16GB desktop into a process-spawn storm.
"""
from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from concurrent.futures.process import BrokenProcessPool
import multiprocessing
import sys
import os
from pathlib import Path
from typing import Callable

from .geometry import ConversionError
from .jsonio import dumps, loads
from .model import convert_geometry, parse_geometry


def effective_workers(requested: int | None = None, *, task_count: int = 1) -> int:
    """Return a safe CPU worker count, capped for predictable memory use."""
    if requested is None or requested <= 0:
        requested = min(4, os.cpu_count() or 1)
    # ``spawn`` cannot import ``<stdin>``/``-c`` as a main module. Real CLI,
    # GUI and frozen entrypoints have a file, so only interactive callers are
    # forced serial before they emit child tracebacks.
    main_file = getattr(sys.modules.get('__main__'), '__file__', None)
    if not getattr(sys, 'frozen', False) and (not main_file or str(main_file).startswith('<')):
        requested = 1
    return max(1, min(int(requested), 4, max(1, int(task_count))))


def _abort_executor(executor):
    """Best-effort bounded abort for cancellation/startup failure."""
    if executor is None:
        return
    processes = list(getattr(executor, '_processes', {}).values())
    for process in processes:
        try:
            process.terminate()
        except Exception:
            pass
    try:
        executor.shutdown(wait=False, cancel_futures=True)
    except Exception:
        pass
    for process in processes:
        try:
            process.join(timeout=0.5)
        except Exception:
            pass



def _audit_one_fast(task: dict) -> dict:
    """Spawn-safe compact audit; only small metadata crosses IPC."""
    from .audit import audit_gun, blocked_audit
    from .model import DisplayRef, Pack, validate_conversion_ref
    ref_data = task['ref']
    ref = DisplayRef(
        kind=ref_data['kind'], index_id=ref_data['index_id'],
        display_id=ref_data['display_id'],
        display_path=Path(ref_data['display_path']),
        display=ref_data['display'], model_id=ref_data.get('model_id'),
        texture_id=ref_data.get('texture_id'), animation_id=ref_data.get('animation_id'),
        data_id=ref_data.get('data_id'),
        index_path=Path(ref_data['index_path']) if ref_data.get('index_path') else None,
    )
    pack = Pack(root=Path(task['root']), namespace=task['namespace'],
               resource_roots=task.get('resource_roots') or [])
    pack.geometry_cache_limit = 2
    try:
        validate_conversion_ref(ref)
        audit = audit_gun(pack, ref, strategy=task.get('strategy', 'safe'),
                          only_bones=task.get('only_bones'),
                          skip_bones=task.get('skip_bones'),
                          convert_special=bool(task.get('convert_special', False)),
                          fast=True, detail=False, content_hash=False)
    except Exception as exc:
        audit = blocked_audit(ref, exc, strategy=task.get('strategy', 'safe'),
                              convert_special=bool(task.get('convert_special', False)))
    return {'index': int(task['index']), 'audit': audit}


def audit_to_results(tasks: list[dict], *, workers: int | None = None,
                     progress: Callable | None = None, cancel=None) -> list[dict]:
    """Run compact audits in parallel while returning source order."""
    if not tasks:
        return []
    count = effective_workers(workers, task_count=len(tasks))
    total = len(tasks)
    output = [None] * total

    def report(message, completed):
        if progress:
            progress(message, completed, total)

    def consume(task, result, completed):
        output[result['index']] = result['audit']
        report(message=f"审计 {task['ref']['index_id']}（{completed}/{total}）", completed=completed)

    if count == 1 or total < 8:
        for completed, task in enumerate(tasks, 1):
            if cancel is not None and cancel.is_set():
                raise ConversionError('已取消')
            result = _audit_one_fast(task)
            consume(task, result, completed)
        return output

    pending = {}
    next_index = 0
    completed = 0
    executor = None
    try:
        # Explicit spawn avoids forking a Tk background thread and is required
        # by frozen Windows apps. Workers only receive paths/metadata.
        context = multiprocessing.get_context('spawn')
        executor = ProcessPoolExecutor(max_workers=count, mp_context=context)
        def submit_more():
            nonlocal next_index
            while next_index < total and len(pending) < count * 2:
                task = tasks[next_index]
                pending[executor.submit(_audit_one_fast, task)] = task
                next_index += 1
        submit_more()
        while pending:
            if cancel is not None and cancel.is_set():
                for future in pending:
                    future.cancel()
                _abort_executor(executor)
                executor = None
                raise ConversionError('已取消')
            done, _ = wait(tuple(pending), timeout=0.5, return_when=FIRST_COMPLETED)
            if not done:
                continue
            for future in done:
                task = pending.pop(future)
                completed += 1
                try:
                    result = future.result()
                except Exception:
                    # A broken child/startup must activate the outer serial
                    # fallback; malformed input is already serialized as a
                    # complete blocked_audit by _audit_one_fast itself.
                    raise
                consume(task, result, completed)
                submit_more()
    except ConversionError:
        raise
    except Exception as exc:
        _abort_executor(executor)
        executor = None
        if cancel is not None and cancel.is_set():
            raise ConversionError('已取消') from exc
        # Parent-process fallback returns complete audit records and keeps GUI
        # usable even when a frozen child cannot import the application.
        for index, task in enumerate(tasks):
            if output[index] is None:
                result = _audit_one_fast(task)
                output[index] = result['audit']
                report(f"[串行回退] 审计 {task['ref']['index_id']}（{index + 1}/{total}）", index + 1)
        return output
    finally:
        if executor is not None:
            executor.shutdown(wait=True, cancel_futures=True)
    return output


def _convert_one_to_stage(task: dict) -> dict:
    """Spawn-safe worker: parse, convert, compact-write, return small stats."""
    source = Path(task['source_geo'])
    try:
        info = parse_geometry(loads(source.read_bytes()), str(source))
        new_doc, stats = convert_geometry(
            info,
            strategy=task.get('strategy', 'safe'),
            only_bones=task.get('only_bones'),
            skip_bones=task.get('skip_bones'),
            convert_special=bool(task.get('convert_special', False)),
            reverse_winding=bool(task.get('reverse_winding', True)),
        )
        if stats.get('converted', 0) == 0:
            raise ConversionError(f"{task['display_id']}: 转换后 0 个 mesh")
        # Quality-preserving fast path: compare every generated bone against
        # the TaCZ-faithful source bake before staging. Standard mode therefore
        # avoids a second expensive geometry comparison after ZIP extraction,
        # while still rejecting any actual position/UV/signed-normal error.
        from .verify import compare_bone
        out_by_name = {bone['name']: bone for bone in new_doc['minecraft:geometry'][0]['bones']}
        geometry_checks = []
        for name in stats.get('converted_bones', []):
            source_bone = info['by_name'][name]
            target_bone = out_by_name[name]
            normal_sign = 1 if task.get('reverse_winding', True) else None
            comparison = compare_bone(
                info, source_bone, target_bone['poly_mesh'],
                source_bone.get('poly_mesh'), normal_sign=normal_sign)
            geometry_checks.append({
                'bone': name, 'ok': bool(comparison.get('ok')),
                'max_position_error_blocks': comparison.get('max_position_error_blocks'),
                'max_uv_error': comparison.get('max_uv_error'),
                'min_normal_signed_dot': comparison.get('min_normal_signed_dot'),
                'ref_faces': comparison.get('ref_faces'), 'out_faces': comparison.get('out_faces'),
            })
            if not comparison.get('ok'):
                raise ConversionError(
                    f"{task['display_id']}/{name}: geometry quality check failed "
                    f"pos={comparison.get('max_position_error_blocks')} "
                    f"uv={comparison.get('max_uv_error')} "
                    f"dot={comparison.get('min_normal_signed_dot')}")
        stage = Path(task['stage_geo'])
        stage.parent.mkdir(parents=True, exist_ok=True)
        stage.write_bytes(dumps(new_doc, pretty=False))
        source_bones = {
            bone['name']: {key: bone.get(key) for key in ('parent', 'pivot', 'rotation', 'mirror')}
            | {'has_cubes': bool(bone.get('cubes')), 'has_mesh': bone.get('poly_mesh') is not None}
            for bone in info['bones']
        }
        return {'key': task['key'], 'stage_geo': str(stage), 'stats': stats,
                'source_bones': source_bones, 'geometry_checks': geometry_checks,
                'normal_sign': 1 if task.get('reverse_winding', True) else None}
    except Exception as exc:
        return {'key': task['key'], 'error': str(exc), 'type': type(exc).__name__}


def convert_to_staging(tasks: list[dict], *, workers: int | None = None,
                       progress: Callable | None = None, cancel=None) -> dict[str, dict]:
    """Convert tasks into staged compact JSON files with bounded in-flight work.

    ``progress(message, completed, total)`` is called only by the parent. A
    rolling window of ``workers*2`` futures limits queued task metadata and
    allows cancellation to stop pending work without killing active workers.
    """
    if not tasks:
        return {}
    count = effective_workers(workers, task_count=len(tasks))
    total = len(tasks)
    results: dict[str, dict] = {}

    def report(message, completed):
        if progress:
            progress(message, completed, total)

    # A process pool is worthwhile for large batches; for tiny packs, avoid
    # startup cost and keep debugging deterministic.
    if count == 1 or total < 8:
        for index, task in enumerate(tasks, 1):
            if cancel is not None and cancel.is_set():
                raise ConversionError('已取消')
            result = _convert_one_to_stage(task)
            if 'error' in result:
                report(f"跳过 {task['display_id']}（{result['error']}）", index)
                continue
            results[result['key']] = result
            report(f"转换 {task['display_id']}（{index}/{total}）", index)
        return results

    pending = {}
    next_index = 0
    completed = 0
    executor = None
    try:
        context = multiprocessing.get_context('spawn')
        executor = ProcessPoolExecutor(max_workers=count, mp_context=context)
        def submit_more():
            nonlocal next_index
            while next_index < total and len(pending) < count * 2:
                task = tasks[next_index]
                future = executor.submit(_convert_one_to_stage, task)
                pending[future] = task
                next_index += 1

        submit_more()
        while pending:
            if cancel is not None and cancel.is_set():
                for future in pending:
                    future.cancel()
                _abort_executor(executor)
                executor = None
                raise ConversionError('已取消')
            done, _ = wait(tuple(pending), timeout=0.5, return_when=FIRST_COMPLETED)
            if not done:
                continue
            for future in done:
                task = pending.pop(future)
                completed += 1
                try:
                    result = future.result()
                except Exception as exc:  # defensive: worker normally serializes errors
                    result = {'key': task['key'], 'error': str(exc), 'type': type(exc).__name__}
                if 'error' in result:
                    report(f"跳过 {task['display_id']}（{result['error']}）", completed)
                else:
                    results[result['key']] = result
                    report(f"转换 {task['display_id']}（{completed}/{total}）", completed)
                submit_more()
    except ConversionError:
        raise
    except Exception as exc:
        _abort_executor(executor)
        executor = None
        # PyInstaller/Windows process startup can fail in restricted desktop
        # environments. Never fail the whole conversion: retry sequentially in
        # the parent, preserving correctness and the same staging paths.
        if cancel is not None and cancel.is_set():
            raise ConversionError('已取消') from exc
        results.clear()
        for index, original_task in enumerate(tasks, 1):
            if cancel is not None and cancel.is_set():
                raise ConversionError('已取消')
            # Never reuse a stage path that an active/half-dead child may still
            # be writing. A late child can finish harmlessly in the old path;
            # the fallback result and ZIP use this fresh path instead.
            task = dict(original_task)
            task['stage_geo'] = str(Path(original_task['stage_geo']).with_suffix('.fallback.json'))
            result = _convert_one_to_stage(task)
            if 'error' not in result:
                results[result['key']] = result
            report(f"[串行回退] 转换 {task['display_id']}（{index}/{total}）", index)
        return results
    finally:
        if executor is not None:
            executor.shutdown(wait=True, cancel_futures=True)
    return results
