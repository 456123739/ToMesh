"""Native Tk desktop UI. Conversion code is imported only inside workers.

The UI never edits or activates a source pack. A smoke run drives these same
widgets and service callbacks inside a real Tk mainloop, not a headless facade.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import subprocess
import sys
import threading
import time
import traceback
import tkinter as tk
from tkinter import filedialog, font, messagebox, ttk
import webbrowser


STRATEGIES = {
    'safe（推荐）': 'safe',
    'minimal（先做最小转换）': 'minimal',
    'all（包含功能骨骼）': 'all',
}
STRATEGY_HELP = {
    'safe': '推荐：转换安全骨骼，保留手部与功能骨骼。仍需在游戏内核对效果。',
    'minimal': '最小转换：先转换一个安全骨骼，适合逐步排查；其余保持原状。',
    'all': '谨慎：包含功能骨骼，可能影响瞄具、弹匣等运行时表现。手部仍受保护。',
}
SUPPORTED_VERDICTS = frozenset({'READY', 'CAUTION'})
COLORS = {
    'background': '#F5F7FA', 'surface': '#FFFFFF', 'text': '#182230',
    'muted': '#536174', 'border': '#D6DEE8', 'accent': '#1967D2',
    'accent_active': '#1452AA', 'error': '#A82525', 'warning': '#8A5500',
    'success': '#17633C',
}


def application_root(entry_script: str | Path | None = None) -> Path:
    """Never depend on cwd or PyInstaller's temporary extraction directory."""
    if getattr(sys, 'frozen', False):
        return Path(sys.executable).resolve().parent
    return Path(entry_script or sys.argv[0]).resolve().parent


def gun_is_supported(gun: dict) -> bool:
    return bool(gun.get('id')) and str(gun.get('verdict', '')).upper() in SUPPORTED_VERDICTS


def make_output_directory(base: Path, source: Path) -> Path:
    """Reserve a fresh, nested directory; never reuse an existing output."""
    base, source = base.resolve(), source.resolve()
    container = base / 'ToMesh-output'
    if container.is_symlink():
        raise ValueError('为保护源文件，ToMesh-output 不能是符号链接。')
    stem = source.stem if source.is_file() else source.name
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', stem).strip(' .')[:80] or 'pack'
    stamp = datetime.now().strftime('%Y%m%d-%H%M%S-%f')
    candidate = container / f'{stem}-{stamp}'
    # A directory pack containing this location must not receive its own output.
    if source.is_dir() and (candidate == source or source in candidate.parents):
        raise ValueError('输出不能写入源枪包内部，请将程序放在枪包的同级目录。')
    container.mkdir(parents=True, exist_ok=True)
    for index in range(1000):
        dest = candidate if index == 0 else candidate.with_name(f'{candidate.name}-{index}')
        try:
            dest.mkdir(exist_ok=False)
            return dest
        except FileExistsError:
            continue
    raise OSError('无法分配新的输出目录。')


def _fingerprint(path: Path) -> dict[str, str]:
    files = [path] if path.is_file() else sorted(p for p in path.rglob('*') if p.is_file())
    hashes = {}
    for item in files:
        digest = hashlib.sha256()
        with item.open('rb') as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b''):
                digest.update(block)
        hashes[item.name if path.is_file() else item.relative_to(path).as_posix()] = digest.hexdigest()
    return hashes


def _write_json(path: Path, value) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str) + '\n', encoding='utf-8')


class ToMeshApp:
    def __init__(self, root: tk.Tk, base: Path, sources: list[Path] | None = None,
                 smoke_root: Path | None = None):
        self.root = root
        self.base = base.resolve()
        self.initial_sources = [p.expanduser().resolve() for p in (sources or [])]
        self.smoke_root = smoke_root.resolve() if smoke_root else None
        self.smoke_dir = self.smoke_root / 'smoke-output' if self.smoke_root else None
        self.exit_code = 0
        self.events: queue.Queue = queue.Queue()
        self.cancel_event = threading.Event()
        self.worker: threading.Thread | None = None
        self.busy = False
        self.closing = False
        self._finishing_smoke = False
        self._task_name = ''
        self._task_handler = None
        self.candidates: list[Path] = []
        self.source: Path | None = None
        self.inspection: dict | None = None
        self.result: dict | None = None
        self.output_dir: Path | None = None
        self.audited_strategy: str | None = None
        self.guns: dict[str, dict] = {}
        self.checked: set[str] = set()
        self.logs: list[str] = []
        self._last_gui_log_at = 0.0
        self._last_gui_log_message = ''
        self._gui_log_pending = None
        self._gui_log_flush_scheduled = False
        self.max_log_lines = 2000
        self.phase = 'starting'
        self.history: list[dict] = []
        self.heartbeats = 0
        self.busy_heartbeats = 0
        self._last_heartbeat = time.monotonic()
        self.max_heartbeat_gap = 0.0
        self._smoke_before: dict = {}
        self._smoke_evidence: dict = {}
        self._smoke_started = time.monotonic()

        self.source_var = tk.StringVar()
        self.source_info = tk.StringVar(value='正在扫描程序同目录…')
        self.summary_var = tk.StringVar(value='尚未审计。先选择枪包，再点击「1. 审计枪包」。')
        self.detail_var = tk.StringVar(value='点击一行查看完整判定原因；点击「选择」列或按空格切换。')
        self.strategy_var = tk.StringVar(value=next(iter(STRATEGIES)))
        self.strategy_help = tk.StringVar(value=STRATEGY_HELP['safe'])
        self.visual_var = tk.BooleanVar(value=False)
        self.status_var = tk.StringVar(value='准备就绪')
        self.result_var = tk.StringVar(value='输出为独立副本；不会覆盖源包，也不会自动替换或激活。')
        self._configure_window()
        self._build_widgets()
        root.protocol('WM_DELETE_WINDOW', self._close)
        root.report_callback_exception = self._callback_error
        root.after(60, self._drain_events)
        root.after(100, self._heartbeat)
        root.after(200, self.refresh)
        if self.smoke_dir:
            self.smoke_dir.mkdir(parents=True, exist_ok=True)
            root.after(180000, self._smoke_timeout)

    @property
    def strategy(self) -> str:
        return STRATEGIES[self.strategy_var.get()]

    def _configure_window(self):
        self.root.title('ToMesh · 枪包转换')
        self.root.configure(background=COLORS['background'])
        width = min(1120, self.root.winfo_screenwidth() - 40)
        height = min(820, self.root.winfo_screenheight() - 70)
        self.root.geometry(f'{width}x{height}+20+20')
        self.root.minsize(820, 600)
        default_font = font.nametofont('TkDefaultFont')
        default_font.configure(size=10)
        family = default_font.actual('family')
        style = ttk.Style(self.root)
        # Clam supplies predictable light colors; keep platform-native fonts.
        if 'clam' in style.theme_names():
            style.theme_use('clam')
        style.configure('.', font=default_font, foreground=COLORS['text'], background=COLORS['background'])
        style.configure('TFrame', background=COLORS['background'])
        style.configure('TLabel', background=COLORS['background'])
        style.configure('Title.TLabel', font=(family, 22, 'bold'))
        style.configure('Muted.TLabel', foreground=COLORS['muted'])
        style.configure('TLabelframe', background=COLORS['background'], bordercolor=COLORS['border'])
        style.configure('TLabelframe.Label', font=(family, 10, 'bold'))
        style.configure('TButton', padding=(12, 7))
        style.configure('Accent.TButton', foreground='white', background=COLORS['accent'])
        style.map('Accent.TButton', background=[('disabled', '#D6DEE8'), ('active', COLORS['accent_active'])],
                  foreground=[('disabled', COLORS['muted']), ('!disabled', 'white')])
        style.configure('Treeview', rowheight=29, fieldbackground=COLORS['surface'], background=COLORS['surface'])
        style.configure('Treeview.Heading', font=(family, 10, 'bold'), padding=(6, 7))
        style.map('Treeview', background=[('selected', '#DFECFF')], foreground=[('selected', COLORS['text'])])
        style.configure('TCombobox', fieldbackground=COLORS['surface'])

    def _build_widgets(self):
        shell = ttk.Frame(self.root, padding=(20, 14))
        shell.pack(fill='both', expand=True)
        shell.columnconfigure(0, weight=1)
        shell.rowconfigure(3, weight=3)
        shell.rowconfigure(6, weight=1)
        title = ttk.Frame(shell)
        title.grid(row=0, column=0, sticky='ew', pady=(0, 10))
        ttk.Label(title, text='ToMesh', style='Title.TLabel').pack(side='left')
        ttk.Label(title, text='TaCZ 枪包 → TML Mesh   ·   先审计，再转换', style='Muted.TLabel').pack(side='left', padx=18)

        source_box = ttk.LabelFrame(shell, text='枪包来源', padding=10)
        source_box.grid(row=1, column=0, sticky='ew')
        source_box.columnconfigure(0, weight=1)
        ttk.Label(source_box, text=f'扫描目录：{self.base}', style='Muted.TLabel', wraplength=1000).grid(
            row=0, column=0, columnspan=4, sticky='w', pady=(0, 6))
        self.source_combo = ttk.Combobox(source_box, textvariable=self.source_var, state='readonly')
        self.source_combo.grid(row=1, column=0, sticky='ew', padx=(0, 8))
        self.source_combo.bind('<<ComboboxSelected>>', self._source_selected)
        self.refresh_button = ttk.Button(source_box, text='刷新', command=self.refresh)
        self.refresh_button.grid(row=1, column=1, padx=(0, 6))
        self.zip_button = ttk.Button(source_box, text='选 ZIP…', command=self._choose_zip)
        self.zip_button.grid(row=1, column=2, padx=(0, 6))
        self.folder_button = ttk.Button(source_box, text='选文件夹…', command=self._choose_folder)
        self.folder_button.grid(row=1, column=3)
        ttk.Label(source_box, textvariable=self.source_info, wraplength=1000, style='Muted.TLabel').grid(
            row=2, column=0, columnspan=4, sticky='w', pady=(6, 0))

        options = ttk.Frame(shell)
        options.grid(row=2, column=0, sticky='ew', pady=10)
        options.columnconfigure(1, weight=1)
        ttk.Label(options, text='转换策略').grid(row=0, column=0, sticky='w', padx=(0, 8))
        self.strategy_combo = ttk.Combobox(options, textvariable=self.strategy_var, values=list(STRATEGIES),
                                           state='readonly', width=27)
        self.strategy_combo.grid(row=0, column=1, sticky='w')
        self.strategy_combo.bind('<<ComboboxSelected>>', self._strategy_changed)
        self.visual_check = ttk.Checkbutton(options, text='生成离线视觉 A/B（较慢）', variable=self.visual_var)
        self.visual_check.grid(row=0, column=2, sticky='e')
        ttk.Label(options, textvariable=self.strategy_help, style='Muted.TLabel', wraplength=1000).grid(
            row=1, column=0, columnspan=3, sticky='w', pady=(5, 0))

        guns_box = ttk.LabelFrame(shell, text='审计与逐枪选择', padding=10)
        guns_box.grid(row=3, column=0, sticky='nsew')
        guns_box.columnconfigure(0, weight=1)
        guns_box.rowconfigure(1, weight=1)
        ttk.Label(guns_box, textvariable=self.summary_var).grid(row=0, column=0, sticky='w', pady=(0, 7))
        columns = ('check', 'name', 'id', 'cubes', 'bones', 'vertices', 'verdict', 'reason')
        self.tree = ttk.Treeview(guns_box, columns=columns, show='headings', selectmode='browse', height=6)
        headings = ('选择', '枪械名称', '枪械 ID', 'Cube', '骨骼', 'Mesh 顶点', '判定', '原因 / 提醒')
        widths = (48, 145, 160, 58, 52, 86, 88, 240)
        for key, heading, width in zip(columns, headings, widths):
            self.tree.heading(key, text=heading)
            self.tree.column(key, width=width, minwidth=40, stretch=key in ('name', 'id', 'reason'),
                             anchor='center' if key in ('check', 'cubes', 'bones', 'vertices', 'verdict') else 'w')
        self.tree.grid(row=1, column=0, sticky='nsew')
        scroll = ttk.Scrollbar(guns_box, orient='vertical', command=self.tree.yview)
        scroll.grid(row=1, column=1, sticky='ns')
        horizontal = ttk.Scrollbar(guns_box, orient='horizontal', command=self.tree.xview)
        horizontal.grid(row=2, column=0, sticky='ew')
        self.tree.configure(yscrollcommand=scroll.set, xscrollcommand=horizontal.set)
        self.tree.tag_configure('BLOCKED', foreground=COLORS['error'])
        self.tree.tag_configure('CAUTION', foreground=COLORS['warning'])
        self.tree.bind('<Button-1>', self._tree_click)
        self.tree.bind('<space>', self._tree_space)
        self.tree.bind('<<TreeviewSelect>>', self._show_gun_detail)
        controls = ttk.Frame(guns_box)
        controls.grid(row=3, column=0, sticky='ew', pady=(6, 0))
        self.supported_button = ttk.Button(controls, text='选择支持枪械', command=self._select_supported)
        self.supported_button.pack(side='left')
        self.clear_button = ttk.Button(controls, text='全不选', command=self._select_none)
        self.clear_button.pack(side='left', padx=6)
        ttk.Label(controls, text='BLOCKED 不参与转换；其他枪可继续。', style='Muted.TLabel').pack(side='left', padx=8)
        ttk.Label(guns_box, textvariable=self.detail_var, style='Muted.TLabel', wraplength=1000).grid(
            row=4, column=0, columnspan=2, sticky='w', pady=(6, 0))

        actions = ttk.Frame(shell)
        actions.grid(row=4, column=0, sticky='ew', pady=10)
        self.audit_button = ttk.Button(actions, text='1. 审计枪包', command=self.audit)
        self.audit_button.pack(side='left')
        self.convert_button = ttk.Button(actions, text='2. 一键转换所选', style='Accent.TButton', command=self.convert)
        self.convert_button.pack(side='left', padx=8)
        self.cancel_button = ttk.Button(actions, text='取消', command=self.cancel)
        self.cancel_button.pack(side='left')
        self.report_button = ttk.Button(actions, text='打开 HTML 报告', command=self._open_report)
        self.report_button.pack(side='right')
        self.output_button = ttk.Button(actions, text='打开输出文件夹', command=self._open_output)
        self.output_button.pack(side='right', padx=8)

        progress_box = ttk.Frame(shell)
        progress_box.grid(row=5, column=0, sticky='ew')
        progress_box.columnconfigure(0, weight=1)
        self.progressbar = ttk.Progressbar(progress_box, mode='determinate', maximum=100)
        self.progressbar.grid(row=0, column=0, sticky='ew')
        ttk.Label(progress_box, textvariable=self.status_var).grid(row=1, column=0, sticky='w', pady=(4, 0))
        ttk.Label(progress_box, textvariable=self.result_var, style='Muted.TLabel', wraplength=1000).grid(
            row=2, column=0, sticky='w', pady=(3, 6))

        log_box = ttk.LabelFrame(shell, text='运行日志', padding=6)
        log_box.grid(row=6, column=0, sticky='nsew')
        self.log_text = tk.Text(log_box, height=3, wrap='word', state='disabled', relief='flat',
                                background=COLORS['surface'], foreground=COLORS['muted'],
                                font=font.nametofont('TkDefaultFont'))
        self.log_text.pack(side='left', fill='both', expand=True)
        log_scroll = ttk.Scrollbar(log_box, orient='vertical', command=self.log_text.yview)
        log_scroll.pack(side='right', fill='y')
        self.log_text.configure(yscrollcommand=log_scroll.set)
        self._update_controls()

    def _record_phase(self, phase: str):
        self.phase = phase
        self.history.append({'phase': phase, 'at': datetime.now().isoformat(timespec='milliseconds'),
                             'heartbeat': self.heartbeats})

    def _append_log_widget(self, text):
        self._last_gui_log_at = time.monotonic()
        self.log_text.configure(state='normal')
        self.log_text.insert('end', text + '\n')
        # Bound the Tk text widget too; deleting old lines is much cheaper than
        # letting a 2000-gun run accumulate an unbounded widget.
        line_count = int(self.log_text.index('end-1c').split('.')[0])
        if line_count > self.max_log_lines:
            self.log_text.delete('1.0', f'{line_count - self.max_log_lines}.0')
        self.log_text.see('end')
        self.log_text.configure(state='disabled')

    def _flush_pending_log(self):
        self._gui_log_flush_scheduled = False
        pending = self._gui_log_pending
        self._gui_log_pending = None
        if pending:
            text, raw = pending
            if raw != self._last_gui_log_message:
                self._last_gui_log_message = raw
                self._append_log_widget(text)

    def _schedule_log_flush(self):
        if not self._gui_log_flush_scheduled and self.root.winfo_exists():
            self._gui_log_flush_scheduled = True
            self.root.after(125, self._flush_pending_log)

    def _log(self, message, *, force=False):
        raw = str(message)
        text = f'[{datetime.now():%H:%M:%S}] {raw}'
        # Keep the complete bounded in-memory/file log even when the visible
        # widget is throttled. Deduplicate by raw message, not timestamp.
        if not force and raw == self._last_gui_log_message:
            return
        self.logs.append(text)
        if len(self.logs) > self.max_log_lines:
            del self.logs[:-self.max_log_lines]
        now = time.monotonic()
        if force:
            self._gui_log_pending = None
            self._gui_log_flush_scheduled = False
            self._last_gui_log_message = raw
            self._append_log_widget(text)
            return
        if now - self._last_gui_log_at < 0.125:
            self._gui_log_pending = (text, raw)
            self._schedule_log_flush()
            return
        self._last_gui_log_message = raw
        self._append_log_widget(text)

    def _update_controls(self):
        idle = not self.busy and not self.closing
        self.source_combo.configure(state='readonly' if idle else 'disabled')
        self.strategy_combo.configure(state='readonly' if idle else 'disabled')
        for widget in (self.refresh_button, self.zip_button, self.folder_button, self.visual_check):
            widget.configure(state='normal' if idle else 'disabled')
        self.audit_button.configure(state='normal' if idle and self.source else 'disabled')
        valid_audit = self.inspection is not None and self.audited_strategy == self.strategy
        self.convert_button.configure(state='normal' if idle and valid_audit and self.checked else 'disabled')
        for widget in (self.supported_button, self.clear_button):
            widget.configure(state='normal' if idle and valid_audit else 'disabled')
        self.cancel_button.configure(state='normal' if self.busy and not self.cancel_event.is_set() else 'disabled')
        self.output_button.configure(state='normal' if self.output_dir and not self.busy else 'disabled')
        has_report = self.result and self.result.get('report_html')
        self.report_button.configure(state='normal' if has_report and not self.busy else 'disabled')

    def _start_task(self, name, work, handler):
        if self.busy or self.closing:
            return
        self.busy = True
        self.cancel_event = threading.Event()
        self._task_name, self._task_handler = name, handler
        self._record_phase(name)
        self.status_var.set({'scanning': '正在扫描枪包…', 'inspecting': '正在逐枪审计…',
                             'converting': '正在转换并验证…'}[name])
        self.progressbar.configure(mode='indeterminate')
        self.progressbar.start(12)
        self._update_controls()
        event = self.cancel_event

        def progress(message: str, current: int = 0, total: int = 0):
            self.events.put(('progress', (str(message), current, total)))

        def run():
            try:
                result = work(progress, event)
                self.events.put(('done', result))
            except Exception as exc:
                self.events.put(('error', (str(exc), traceback.format_exc())))

        self.worker = threading.Thread(target=run, name=f'tomesh-{name}', daemon=True)
        self.worker.start()

    def _drain_events(self):
        # Bound work per tick so a verbose service cannot starve the Tk loop.
        for _ in range(100):
            try:
                kind, payload = self.events.get_nowait()
            except queue.Empty:
                break
            if kind == 'progress':
                text, current, total = payload
                self.status_var.set(text if not self.cancel_event.is_set() else '正在取消，等待当前安全步骤完成…')
                self._log(text)
                if isinstance(total, (int, float)) and total > 0:
                    self.progressbar.stop()
                    self.progressbar.configure(mode='determinate', maximum=total, value=max(0, min(current, total)))
            else:
                self.busy = False
                self._flush_pending_log()
                self.progressbar.stop()
                self.progressbar.configure(mode='determinate', maximum=100, value=0)
                if self.closing:
                    self._persist_log()
                    self.root.destroy()
                    return
                if kind == 'error':
                    message, trace = payload
                    if self.cancel_event.is_set():
                        self._cancelled(message)
                    else:
                        self._fail(message, trace)
                elif self.cancel_event.is_set():
                    # Preserve access to reports if cancellation raced with completion.
                    if self._task_name == 'converting' and isinstance(payload, dict):
                        self.result = payload
                        self._log('取消请求发出后任务已结束；若产物已写出，请查看报告，不会自动激活。')
                    self._cancelled('任务已停止。')
                else:
                    try:
                        self._task_handler(payload)
                    except Exception as exc:
                        self._fail(str(exc), traceback.format_exc())
                self._update_controls()
        if self.root.winfo_exists():
            self.root.after(60, self._drain_events)

    def _heartbeat(self):
        now = time.monotonic()
        self.max_heartbeat_gap = max(self.max_heartbeat_gap, now - self._last_heartbeat)
        self._last_heartbeat = now
        self.heartbeats += 1
        if self.busy:
            self.busy_heartbeats += 1
        self.root.after(100, self._heartbeat)

    def refresh(self):
        if self.busy:
            return
        def scan(_progress, _cancel):
            from .service import scan_candidates
            return scan_candidates(self.base)
        self._start_task('scanning', scan, self._scanned)

    def _scanned(self, values):
        paths = []
        for value in list(values) + self.initial_sources:
            path = Path(value).expanduser().resolve()
            if path.exists() and path not in paths:
                paths.append(path)
        previous = self.source
        self.candidates = paths
        self.source_combo.configure(values=[str(p) for p in paths])
        self._log(f'扫描完成：找到 {len(paths)} 个候选枪包。')
        self._record_phase('scanned')
        if not paths:
            self.source = None
            self.source_var.set('')
            self._invalidate_audit()
            self.source_info.set('未发现同目录 ZIP 或含 gunpack.meta.json 的文件夹，可手动选择。')
            self.status_var.set('没有找到枪包')
            if self.smoke_dir:
                self._finish_smoke(False, '未扫描到合成 ZIP 枪包。')
            return
        if self.smoke_dir:
            zip_paths = [p for p in paths if p.suffix.lower() == '.zip' and p.is_file()]
            if not zip_paths:
                self._finish_smoke(False, '扫描结果中没有 ZIP。')
                return
            preferred = next((p for p in zip_paths if p.name == 'ToMeshDesktopSmoke.zip'), zip_paths[0])
        else:
            preferred = self.initial_sources[0] if self.initial_sources else previous
            if preferred not in paths:
                preferred = paths[0]
        self.initial_sources = []
        self._set_source(preferred)
        self.status_var.set('请选择策略并审计枪包')
        if self.smoke_dir:
            self._smoke_before = _fingerprint(preferred)
            self._smoke_evidence['discovered_sources'] = [str(p) for p in paths]
            self._smoke_evidence['scanned'] = self._snapshot()
            self.visual_var.set(False)
            self.root.after(250, self.audit_button.invoke)

    def _set_source(self, path: Path):
        self.source = path
        self.source_var.set(str(path))
        self._invalidate_audit()
        kind = 'ZIP' if path.is_file() else '文件夹'
        self.source_info.set(f'{kind} · {path}')
        self._update_controls()

    def _source_selected(self, _event=None):
        if not self.busy and self.source_combo.current() >= 0:
            self._set_source(self.candidates[self.source_combo.current()])

    def _choose_zip(self):
        selected = filedialog.askopenfilename(parent=self.root, title='选择 TaCZ 枪包 ZIP', initialdir=self.base,
                                              filetypes=[('ZIP 枪包', '*.zip'), ('所有文件', '*.*')])
        if selected:
            self._add_source(Path(selected))

    def _choose_folder(self):
        selected = filedialog.askdirectory(parent=self.root, title='选择含 gunpack.meta.json 的枪包目录', initialdir=self.base)
        if selected:
            path = Path(selected)
            if not (path / 'gunpack.meta.json').is_file():
                messagebox.showerror('不是枪包目录', '请选择根目录含 gunpack.meta.json 的文件夹。', parent=self.root)
                return
            self._add_source(path)

    def _add_source(self, path):
        path = path.resolve()
        if path not in self.candidates:
            self.candidates.append(path)
            self.source_combo.configure(values=[str(p) for p in self.candidates])
        self._set_source(path)

    def _invalidate_audit(self):
        self.inspection = None
        self.audited_strategy = None
        self.guns.clear()
        self.checked.clear()
        self.tree.delete(*self.tree.get_children())
        self.summary_var.set('尚未审计。先选择枪包，再点击「1. 审计枪包」。')
        self.detail_var.set('点击一行查看完整原因；点击选择列或按空格切换。')

    def _strategy_changed(self, _event=None):
        self.strategy_help.set(STRATEGY_HELP[self.strategy])
        self._invalidate_audit()
        self.status_var.set('策略已变更，请重新审计。')
        self._update_controls()

    def audit(self):
        if self.busy or not self.source:
            return
        source, strategy = self.source, self.strategy
        self._invalidate_audit()
        self._log(f'审计：{source} · 策略 {strategy}')
        def inspect(progress, cancel):
            from .service import inspect_pack
            return inspect_pack(source, strategy=strategy, progress=progress, cancel=cancel)
        self.audited_strategy = strategy
        self._start_task('inspecting', inspect, self._inspected)

    def _inspected(self, result):
        if not isinstance(result, dict) or not isinstance(result.get('guns'), list):
            raise ValueError('服务返回的审计结果格式不正确。')
        self.inspection = result
        namespace = result.get('namespace') or '未知'
        self.source_info.set(f'命名空间：{namespace}   ·   来源：{self.source}')
        for index, gun in enumerate(result['guns']):
            iid = f'gun-{index}'
            self.guns[iid] = gun
            if gun_is_supported(gun):
                self.checked.add(iid)
            self.tree.insert('', 'end', iid=iid, values=self._gun_values(iid),
                             tags=(str(gun.get('verdict', 'UNKNOWN')).upper(),))
        for warning in result.get('warnings') or []:
            self._log(f'警告：{warning}')
        self._selection_summary()
        self._record_phase('inspected')
        self.status_var.set('审计完成；支持枪械已默认勾选。')
        self._log(self.summary_var.get())
        if self.smoke_dir:
            self._smoke_evidence['inspection'] = result
            self._smoke_evidence['inspected'] = self._snapshot()
            if not self.checked:
                self._finish_smoke(False, '审计没有可转换枪械。')
                return
            self.root.after(300, self._smoke_after_inspect)

    def _gun_values(self, iid):
        gun = self.guns[iid]
        verdict = str(gun.get('verdict', 'UNKNOWN')).upper()
        mark = '☑' if iid in self.checked else ('☐' if gun_is_supported(gun) else '—')
        reason = gun.get('reason') or ''
        if isinstance(reason, list):
            reason = '；'.join(map(str, reason))
        return (mark, gun.get('name') or gun.get('id') or '未知', gun.get('id', ''),
                gun.get('cubes', '—'), gun.get('bones', '—'), gun.get('mesh_vertices', '—'), verdict, str(reason))

    def _selection_summary(self):
        counts = Counter(str(g.get('verdict', 'UNKNOWN')).upper() for g in self.guns.values())
        self.summary_var.set(f'枪械 {len(self.guns)}   |   READY {counts["READY"]}   |   CAUTION {counts["CAUTION"]}'
                             f'   |   BLOCKED {counts["BLOCKED"]}   |   已选择 {len(self.checked)}')
        self._update_controls()

    def _toggle_gun(self, iid):
        if self.busy or iid not in self.guns:
            return
        gun = self.guns[iid]
        if not gun_is_supported(gun):
            self.detail_var.set(f'不可选择：{gun.get("reason") or gun.get("verdict", "UNKNOWN")}')
            return
        if iid in self.checked:
            self.checked.remove(iid)
        else:
            self.checked.add(iid)
        self.tree.item(iid, values=self._gun_values(iid))
        self._selection_summary()

    def _tree_click(self, event):
        iid = self.tree.identify_row(event.y)
        if iid and self.tree.identify_column(event.x) == '#1':
            self._toggle_gun(iid)

    def _tree_space(self, _event):
        self._toggle_gun(self.tree.focus())
        return 'break'

    def _show_gun_detail(self, _event=None):
        rows = self.tree.selection()
        if rows and rows[0] in self.guns:
            gun = self.guns[rows[0]]
            self.detail_var.set(f'{gun.get("display_id", gun.get("id", ""))} · '
                                f'{gun.get("verdict", "UNKNOWN")} · {gun.get("reason") or "审计未报告阻断原因"}')

    def _select_supported(self):
        if self.busy:
            return
        self.checked = {iid for iid, gun in self.guns.items() if gun_is_supported(gun)}
        for iid in self.guns:
            self.tree.item(iid, values=self._gun_values(iid))
        self._selection_summary()

    def _select_none(self):
        if self.busy:
            return
        self.checked.clear()
        for iid in self.guns:
            self.tree.item(iid, values=self._gun_values(iid))
        self._selection_summary()

    def selected_gun_ids(self) -> list[str]:
        return list(dict.fromkeys(str(gun['id']) for iid, gun in self.guns.items() if iid in self.checked))

    def convert(self):
        if self.busy or not self.source or not self.inspection or not self.checked:
            return
        if self.audited_strategy != self.strategy:
            return
        if self.strategy == 'all' and not self.smoke_dir:
            if not messagebox.askyesno('确认激进策略', STRATEGY_HELP['all'] + '\n\n确认继续？', parent=self.root, default='no'):
                return
        source, strategy, ids = self.source, self.strategy, self.selected_gun_ids()
        visual = self.visual_var.get()
        self.result = None
        try:
            self.output_dir = make_output_directory(self.base, source)
        except Exception as exc:
            self._fail(str(exc), traceback.format_exc())
            return
        output_dir = self.output_dir
        self.result_var.set(f'独立输出目录：{output_dir}')
        self._log(f'转换 {len(ids)} 把枪 → {output_dir}；源包保持不变。')
        def convert(progress, cancel):
            from .service import convert_pack
            return convert_pack(source, output_dir, gun_ids=ids, strategy=strategy, visual=visual,
                                progress=progress, cancel=cancel,
                                audit_cache=(self.inspection or {}).get('audits'),
                                audit_source=(self.inspection or {}).get('source'),
                                audit_signature=(self.inspection or {}).get('source_signature'))
        self._start_task('converting', convert, self._converted)

    def _converted(self, result):
        if not isinstance(result, dict):
            raise ValueError('服务返回的转换结果格式不正确。')
        self.result = result
        for warning in result.get('warnings') or []:
            self._log(f'警告：{warning}')
        self._record_phase('converted' if result.get('ok') else 'conversion_failed')
        if result.get('ok'):
            self.progressbar.configure(value=100)
            self.status_var.set(f'完成：已转换 {result.get("converted_guns", 0)} 把枪。源包未替换，产物未激活。')
            self.result_var.set(f'输出：{result.get("output_zip") or self.output_dir}   ·   请查看报告后手动测试。')
            self._log(self.status_var.get(), force=True)
        else:
            self.status_var.set('转换或验证未通过；请查看日志与 HTML 报告。')
            self._log(self.status_var.get(), force=True)
            if not self.smoke_dir:
                messagebox.showerror('转换未通过', self.status_var.get(), parent=self.root)
        self._persist_log()
        if self.smoke_dir:
            self._smoke_evidence['conversion'] = result
            self.root.after(500, self._smoke_after_convert)

    def cancel(self):
        if self.busy:
            self.cancel_event.set()
            self.status_var.set('正在取消，等待当前安全步骤完成…')
            self._log('请求取消；不强杀写文件线程，源包不会被修改。')
            self._update_controls()

    def _cancelled(self, message):
        self._record_phase('cancelled')
        self.status_var.set('已取消。已有部分报告可在输出文件夹查看；源包未替换。')
        self._log(message, force=True)
        self._flush_pending_log()
        self._persist_log()
        if self.smoke_dir:
            self._finish_smoke(False, '冒烟测试被取消。')

    def _fail(self, message, trace=''):
        self._record_phase('error')
        self.status_var.set('操作失败；请查看运行日志。')
        self._log(message, force=True)
        if trace:
            self._log(trace, force=True)
        self._flush_pending_log()
        self._persist_log()
        if self.smoke_dir:
            self._finish_smoke(False, message)
        else:
            messagebox.showerror('ToMesh 操作失败', message[:1800], parent=self.root)

    def _callback_error(self, exc_type, exc, tb):
        self._fail(str(exc), ''.join(traceback.format_exception(exc_type, exc, tb)))

    def _persist_log(self):
        directory = self.smoke_dir or self.output_dir
        self._flush_pending_log()
        if directory:
            try:
                directory.mkdir(parents=True, exist_ok=True)
                (directory / 'gui.log').write_text('\n'.join(self.logs) + '\n', encoding='utf-8')
            except OSError:
                pass  # A read-only destination must not cause recursive UI errors.

    def _open_output(self):
        if not self.output_dir:
            return
        try:
            if sys.platform == 'win32':
                os.startfile(str(self.output_dir))
            elif sys.platform == 'darwin':
                subprocess.Popen(['open', str(self.output_dir)])
            else:
                subprocess.Popen(['xdg-open', str(self.output_dir)])
        except OSError as exc:
            messagebox.showerror('无法打开文件夹', str(exc), parent=self.root)

    def _open_report(self):
        report = self.result.get('report_html') if self.result else None
        if report:
            path = Path(report).resolve()
            if not path.is_file():
                messagebox.showerror('报告不存在', str(path), parent=self.root)
                return
            try:
                if not webbrowser.open(path.as_uri()):
                    raise OSError('未找到默认浏览器，请从输出文件夹打开报告。')
            except OSError as exc:
                messagebox.showerror('无法打开报告', str(exc), parent=self.root)

    def _close(self):
        if self.smoke_dir and not self._finishing_smoke:
            self.cancel_event.set()
            self._finish_smoke(False, '测试窗口被关闭。')
        elif self.busy:
            if messagebox.askyesno('任务仍在运行', '取消任务并等待安全退出？', parent=self.root, default='no'):
                self.closing = True
                self.cancel()
        else:
            self._persist_log()
            self.root.destroy()

    def _snapshot(self) -> dict:
        self.root.update_idletasks()
        return {
            'phase': self.phase, 'title': self.root.title(), 'window_state': self.root.state(),
            'window_mapped': bool(self.root.winfo_ismapped()), 'window_viewable': bool(self.root.winfo_viewable()),
            'window_id': self.root.winfo_id(), 'geometry': self.root.winfo_geometry(),
            'tk_patchlevel': str(self.root.tk.call('info', 'patchlevel')),
            'scan_root': str(self.base), 'source': str(self.source) if self.source else None,
            'strategy': self.strategy, 'visual': self.visual_var.get(),
            'summary': self.summary_var.get(), 'status': self.status_var.get(),
            'selected_gun_ids': self.selected_gun_ids(),
            'tree_rows': [{'iid': iid, 'values': list(self.tree.item(iid, 'values')), 'checked': iid in self.checked}
                          for iid in self.tree.get_children()],
            'buttons': {name: str(widget.cget('state')) for name, widget in
                        [('audit', self.audit_button), ('convert', self.convert_button),
                         ('cancel', self.cancel_button), ('open_output', self.output_button),
                         ('open_report', self.report_button)]},
            'heartbeat_count': self.heartbeats, 'busy_heartbeat_count': self.busy_heartbeats,
            'max_heartbeat_gap_seconds': round(self.max_heartbeat_gap, 3),
        }

    def _capture(self, filename: str):
        # Pillow grabs the actual screen rectangle occupied by this mapped Tk
        # window. Never replace a failed capture with a fabricated image.
        from PIL import ImageGrab, ImageStat
        if not self.root.winfo_viewable():
            raise RuntimeError('Tk 窗口不可见，拒绝把后端测试当作 GUI 验证。')
        self.root.update_idletasks()
        x, y = self.root.winfo_rootx(), self.root.winfo_rooty()
        bbox = (x, y, x + self.root.winfo_width(), y + self.root.winfo_height())
        image = ImageGrab.grab(bbox=bbox)
        if image.width < 700 or image.height < 450:
            raise RuntimeError(f'窗口截图尺寸异常：{image.size}')
        if max(ImageStat.Stat(image.convert('RGB')).var) < 5:
            raise RuntimeError('屏幕截图近乎纯色，可能没有可交互桌面。')
        image.save(self.smoke_dir / filename)
        return {'file': filename, 'size': list(image.size), 'bbox': list(bbox), 'backend': 'Pillow.ImageGrab'}

    def _smoke_after_inspect(self):
        try:
            # Exercise actual selection widgets, not a shadow model.
            self.clear_button.invoke()
            if self.checked or str(self.convert_button.cget('state')) != 'disabled':
                raise AssertionError('全不选后转换按钮未禁用。')
            self.supported_button.invoke()
            expected = {iid for iid, gun in self.guns.items() if gun_is_supported(gun)}
            if self.checked != expected or not expected:
                raise AssertionError('支持枪械默认选择不正确。')
            for iid, gun in self.guns.items():
                if not gun_is_supported(gun):
                    self._toggle_gun(iid)
                    if iid in self.checked:
                        raise AssertionError('BLOCKED 枪械被勾选。')
            self._smoke_evidence['audit_screenshot'] = self._capture('gui-audited.png')
            self._smoke_evidence['selection_checked'] = True
            self.convert_button.invoke()
        except Exception as exc:
            self._finish_smoke(False, str(exc))

    def _smoke_after_convert(self):
        try:
            result = self.result or {}
            if not result.get('ok') or int(result.get('converted_guns', 0)) < 1:
                raise AssertionError('服务转换或验证失败。')
            for key in ('output_zip', 'report_html', 'report_json'):
                if not result.get(key):
                    raise AssertionError(f'服务没有返回 {key}')
                path = Path(result[key]).resolve()
                if not path.is_file() or path.stat().st_size == 0:
                    raise AssertionError(f'缺失产物：{path}')
                if not self.output_dir or self.output_dir.resolve() not in path.parents:
                    raise AssertionError(f'产物不在本次隔离输出目录中：{path}')
            if _fingerprint(self.source) != self._smoke_before:
                raise AssertionError('源枪包内容发生改变。')
            self._smoke_evidence['source_unchanged'] = True
            self._smoke_evidence['source_sha256'] = self._smoke_before
            self._finish_smoke(True)
        except Exception as exc:
            self._finish_smoke(False, str(exc))

    def _smoke_timeout(self):
        if not self._finishing_smoke:
            self.cancel_event.set()
            self._finish_smoke(False, '真实 GUI 冒烟测试超时（180 秒）。')

    def _finish_smoke(self, ok: bool, error: str = ''):
        if self._finishing_smoke:
            return
        self._finishing_smoke = True
        self._update_controls()
        evidence = dict(self._smoke_evidence)
        evidence.update({'ok': ok, 'error': error, 'mode': 'real-tk-mainloop',
                         'platform': sys.platform, 'frozen': bool(getattr(sys, 'frozen', False)),
                         'executable': sys.executable, 'environment_path': os.environ.get('PATH', ''),
                         'elapsed_seconds': round(time.monotonic() - self._smoke_started, 3),
                         'history': self.history, 'final_gui': self._snapshot(),
                         'inspection': self.inspection, 'conversion': self.result})
        try:
            evidence['final_screenshot'] = self._capture('gui-final.png')
        except Exception as exc:
            evidence['ok'] = False
            evidence['screenshot_error'] = str(exc)
        if not evidence['final_gui']['window_viewable'] or self.heartbeats < 2:
            evidence['ok'] = False
            evidence['error'] = evidence['error'] or '未证实真实可见窗口和 Tk 消息循环。'
        self.exit_code = 0 if evidence['ok'] else 1
        self._persist_log()
        _write_json(self.smoke_dir / 'smoke-result.json', evidence)
        self.root.after(150, self.root.destroy)


def main(argv: list[str] | None = None, *, entry_script: str | Path | None = None) -> int:
    parser = argparse.ArgumentParser(description='ToMesh 原生桌面枪包转换器')
    parser.add_argument('sources', nargs='*', type=Path, help='可把 ZIP 或枪包文件夹拖放到程序图标上启动')
    parser.add_argument('--smoke-test', metavar='ROOT', type=Path, help='在真实 Tk 窗口中自动扫描、审计、转换并截屏')
    args = parser.parse_args(argv)
    smoke_root = args.smoke_test.expanduser().resolve() if args.smoke_test else None
    base = smoke_root or application_root(entry_script)
    root = None
    try:
        if sys.platform == 'win32':
            try:
                import ctypes
                ctypes.windll.shcore.SetProcessDpiAwareness(1)
            except (AttributeError, OSError):
                pass
        root = tk.Tk()
        app = ToMeshApp(root, base, args.sources, smoke_root)
        root.mainloop()
        return app.exit_code
    except Exception as exc:
        if smoke_root:
            out = smoke_root / 'smoke-output'
            out.mkdir(parents=True, exist_ok=True)
            _write_json(out / 'smoke-result.json', {'ok': False, 'error': str(exc),
                        'traceback': traceback.format_exc(), 'mode': 'real-tk-startup-failed',
                        'platform': sys.platform, 'frozen': bool(getattr(sys, 'frozen', False))})
        elif root:
            messagebox.showerror('ToMesh 启动失败', str(exc), parent=root)
        if sys.stderr is not None:
            traceback.print_exc()
        return 1


if __name__ == '__main__':
    raise SystemExit(main(entry_script=Path(__file__).resolve().parents[1] / 'ToMeshDesktop.py'))
