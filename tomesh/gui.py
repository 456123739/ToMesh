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
import customtkinter as ctk
import webbrowser

from . import __version__ as VERSION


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
    'background': '#F3F6FB', 'surface': '#FFFFFF', 'text': '#0F172A',
    'muted': '#64748B', 'border': '#E2E8F0', 'accent': '#2563EB',
    'accent_active': '#1D4ED8', 'primary': '#16A34A',
    'primary_active': '#15803D', 'error': '#DC2626', 'warning': '#B45309',
    'success': '#15803D',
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
        self.batch_mode = True
        self.inventory: dict = {}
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
        self.batch_summary_var = tk.StringVar(value='正在扫描 tacz 目录…')
        self.summary_var = tk.StringVar(value='尚未审计。先选择枪包，再点击「1. 审计枪包」。')
        self.detail_var = tk.StringVar(value='点击一行查看完整判定原因；点击「选择」列或按空格切换。')
        self.strategy_var = tk.StringVar(value=next(iter(STRATEGIES)))
        self.strategy_help = tk.StringVar(value=STRATEGY_HELP['safe'])
        self.visual_var = tk.BooleanVar(value=False)
        self.install_var = tk.BooleanVar(value=True)
        self.trash_var = tk.BooleanVar(value=False)
        self.advanced_var = tk.BooleanVar(value=False)
        self.custom_mode = False
        self.install_hint = tk.StringVar(value='')
        self.status_var = tk.StringVar(value='准备就绪')
        self.result_var = tk.StringVar(value='转换成功后直接安装到 tacz；原枪包归档到 ToMesh-originals。')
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
        ctk.set_appearance_mode('light')
        self.root.title('ToMesh · 枪包转换')
        self.root.configure(fg_color=COLORS['background'])
        width = min(1180, self.root.winfo_screenwidth() - 40)
        self.compact_height = min(760, self.root.winfo_screenheight() - 10)
        self.full_height = min(900, self.root.winfo_screenheight() - 10)
        self.root.geometry(f'{width}x{self.compact_height}+20+20')
        self.root.minsize(960, 700)
        asset_dir = Path(__file__).resolve().parent / 'assets'
        icon_path = asset_dir / 'logo-icon.png'
        if icon_path.is_file():
            try:
                self._window_icon = tk.PhotoImage(file=str(icon_path))
                self.root.iconphoto(True, self._window_icon)
            except tk.TclError:
                self._window_icon = None
        default_font = font.nametofont('TkDefaultFont')
        default_font.configure(size=11)
        family = default_font.actual('family')
        self.ui_family = family
        style = ttk.Style(self.root)
        if 'clam' in style.theme_names():
            style.theme_use('clam')
        style.configure('Treeview', rowheight=32, background=COLORS['surface'],
                        fieldbackground=COLORS['surface'], borderwidth=0,
                        font=(family, 10))
        style.configure('Treeview.Heading', font=(family, 10, 'bold'),
                        background='#F1F5F9', foreground=COLORS['text'], padding=(6, 8))
        style.map('Treeview', background=[('selected', '#DBEAFE')],
                  foreground=[('selected', COLORS['text'])])
        style.configure('Vertical.TScrollbar', background='#CBD5E1', troughcolor=COLORS['surface'],
                        borderwidth=0, arrowsize=12)
        style.configure('Horizontal.TScrollbar', background='#CBD5E1', troughcolor=COLORS['surface'],
                        borderwidth=0, arrowsize=12)

    def _build_widgets(self):
        family = self.ui_family
        shell = ctk.CTkFrame(self.root, fg_color=COLORS['background'], corner_radius=0)
        shell.pack(fill='both', expand=True)
        shell.grid_columnconfigure(0, weight=1)
        shell.grid_rowconfigure(2, weight=1)
        self.shell = shell

        header = ctk.CTkFrame(shell, fg_color='transparent')
        header.grid(row=0, column=0, sticky='ew', padx=28, pady=(16, 8))
        title = ctk.CTkFrame(header, fg_color='transparent')
        title.pack(side='left', fill='x', expand=True)
        logo_path = Path(__file__).resolve().parent / 'assets' / 'logo-header.png'
        if logo_path.is_file():
            try:
                from PIL import Image
                self.logo_image = ctk.CTkImage(light_image=Image.open(logo_path), size=(281, 64))
                ctk.CTkLabel(title, image=self.logo_image, text='',
                             fg_color='transparent').pack(side='left')
            except Exception:
                self.logo_image = None
                ctk.CTkLabel(title, text='ToMesh', font=(family, 28, 'bold'),
                             text_color=COLORS['text']).pack(side='left')
        else:
            ctk.CTkLabel(title, text='ToMesh', font=(family, 28, 'bold'),
                         text_color=COLORS['text']).pack(side='left')
        ctk.CTkLabel(title, text='把枪包变成 mesh，直接进游戏',
                     font=(family, 12), text_color=COLORS['muted']).pack(
            side='left', padx=(18, 0), pady=(8, 0))
        ctk.CTkLabel(header, text=f'v{VERSION}', fg_color='#E2E8F0',
                     text_color=COLORS['muted'], corner_radius=10,
                     width=62, height=26, font=(family, 11, 'bold')).pack(side='right')

        stepper = ctk.CTkFrame(shell, fg_color='transparent')
        stepper.grid(row=1, column=0, sticky='ew', padx=28, pady=(0, 4))
        self.step_badges = []
        step_texts = ('1  扫描枪包', '2  转换并安装', '3  启动游戏')
        for index, text in enumerate(step_texts):
            badge = ctk.CTkLabel(stepper, text=text, font=(family, 12, 'bold'),
                                 fg_color='#E2E8F0', text_color=COLORS['muted'],
                                 corner_radius=10, height=34, width=132)
            badge.pack(side='left')
            self.step_badges.append(badge)
            if index < 2:
                ctk.CTkLabel(stepper, text='→', font=(family, 16),
                             text_color='#94A3B8').pack(side='left', padx=10)

        holder = ctk.CTkFrame(shell, fg_color='transparent', corner_radius=0,
                              height=max(360, self.compact_height - 310))
        holder.grid(row=2, column=0, sticky='nsew', padx=20, pady=(4, 0))
        holder.grid_propagate(False)
        holder.grid_columnconfigure(0, weight=1)
        holder.grid_rowconfigure(0, weight=1)
        self.content_holder = holder
        content = ctk.CTkScrollableFrame(
            holder, fg_color='transparent', corner_radius=0,
            scrollbar_button_color='#CBD5E1', scrollbar_button_hover_color='#94A3B8')
        content.grid(row=0, column=0, sticky='nsew')
        content.grid_columnconfigure(0, weight=1)
        self.content = content

        def make_card(row, step_title, pady=(8, 0)):
            frame = ctk.CTkFrame(content, fg_color=COLORS['surface'], corner_radius=16,
                                 border_width=1, border_color=COLORS['border'])
            frame.grid(row=row, column=0, sticky='ew', padx=0, pady=pady)
            frame.grid_columnconfigure(0, weight=1)
            head = ctk.CTkFrame(frame, fg_color='transparent')
            head.grid(row=0, column=0, sticky='ew', padx=18, pady=(14, 0))
            title_label = ctk.CTkLabel(head, text=step_title, font=(family, 14, 'bold'),
                                       text_color=COLORS['accent'])
            title_label.pack(side='left')
            body = ctk.CTkFrame(frame, fg_color='transparent')
            body.grid(row=1, column=0, sticky='ew', padx=18, pady=(6, 14))
            body.grid_columnconfigure(0, weight=1)
            return frame, head, title_label, body

        # STEP 1: scan the whole tacz directory by default.
        source_box, source_head, self.source_title, source_body = make_card(
            0, 'STEP 1 · 扫描枪包')
        self.source_box = source_box
        self.batch_row = ctk.CTkFrame(source_body, fg_color='transparent')
        self.batch_row.grid(row=0, column=0, sticky='ew')
        ctk.CTkLabel(self.batch_row, textvariable=self.batch_summary_var,
                     font=(family, 19, 'bold'), text_color=COLORS['text'],
                     anchor='w').pack(side='left')
        self.single_button = ctk.CTkButton(
            self.batch_row, text='只处理单个枪包…', command=self._enter_single_mode,
            fg_color='transparent', hover_color='#EFF6FF', text_color=COLORS['accent'],
            border_width=0, width=120, height=30, font=(family, 11))
        self.single_button.pack(side='right', padx=(10, 0))
        self.rescan_button = ctk.CTkButton(
            self.batch_row, text='重新扫描', command=self.refresh,
            fg_color='transparent', hover_color='#EFF6FF', text_color=COLORS['accent'],
            border_width=0, width=76, height=30, font=(family, 11))
        self.rescan_button.pack(side='right', padx=(10, 0))

        self.single_row = ctk.CTkFrame(source_body, fg_color='transparent')
        self.single_row.grid(row=0, column=0, sticky='ew')
        self.single_row.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(self.single_row, text='当前枪包', font=(family, 11),
                     text_color=COLORS['muted']).grid(row=0, column=0, sticky='w', padx=(0, 10))
        self.source_combo = ctk.CTkOptionMenu(
            self.single_row, variable=self.source_var, values=[''], command=self._source_selected,
            fg_color='#F1F5F9', button_color='#E2E8F0', button_hover_color='#CBD5E1',
            text_color=COLORS['text'], dropdown_fg_color=COLORS['surface'],
            dropdown_text_color=COLORS['text'], corner_radius=8, height=34,
            font=(family, 11), dropdown_font=(family, 11))
        self.source_combo.grid(row=0, column=1, sticky='ew', padx=(0, 10))
        self.source_menu = ctk.CTkButton(
            self.single_row, text='选择枪包 ▾', command=self._single_menu,
            fg_color='#F1F5F9', hover_color='#E2E8F0', text_color=COLORS['text'],
            corner_radius=8, width=108, height=34, font=(family, 11))
        self.source_menu.grid(row=0, column=2, sticky='e')
        self.batch_back_button = ctk.CTkButton(
            self.single_row, text='返回批量处理', command=lambda: self._set_batch_mode(True),
            fg_color='transparent', hover_color='#EFF6FF', text_color=COLORS['accent'],
            width=100, height=30, font=(family, 11))
        self.batch_back_button.grid(row=0, column=3, sticky='e', padx=(10, 0))
        self.single_row.grid_remove()
        ctk.CTkLabel(source_body, textvariable=self.source_info, font=(family, 11),
                     text_color=COLORS['muted'], anchor='w', justify='left',
                     wraplength=1040).grid(row=1, column=0, sticky='ew', pady=(8, 0))

        # STEP 2: one primary action.
        step2_box, step2_head, self.step2_title, step2_body = make_card(
            1, 'STEP 2 · 一键转换全部枪包', pady=(8, 0))
        self.step2_box = step2_box
        self.step2_hint = tk.StringVar(
            value='扫描 tacz 目录内的全部枪包，逐个转换、验证并自动安装。')
        self.trash_check = ctk.CTkCheckBox(
            step2_head, text='完成后把原枪包放入回收站', variable=self.trash_var,
            font=(family, 11), text_color=COLORS['muted'], fg_color=COLORS['accent'],
            hover_color=COLORS['accent_active'], checkbox_width=18, checkbox_height=18,
            corner_radius=5, border_width=2)
        self.trash_check.pack(side='right')
        ctk.CTkLabel(step2_body, textvariable=self.step2_hint, font=(family, 11),
                     text_color=COLORS['muted'], anchor='w', justify='left',
                     wraplength=1040).grid(row=0, column=0, sticky='ew')

        action_row = ctk.CTkFrame(step2_body, fg_color='transparent')
        action_row.grid(row=1, column=0, sticky='ew', pady=(10, 0))
        self.main_button = ctk.CTkButton(
            action_row, text='一键转换全部枪包', command=self.convert,
            fg_color=COLORS['primary'], hover_color=COLORS['primary_active'],
            text_color='white', corner_radius=10, height=44, width=240,
            font=(family, 14, 'bold'))
        self.main_button.pack(side='left')
        self.custom_button = ctk.CTkButton(
            action_row, text='只转换部分枪械…', command=self._start_custom,
            fg_color='transparent', hover_color='#EFF6FF', text_color=COLORS['accent'],
            width=120, height=32, font=(family, 11))
        self.custom_button.pack(side='left', padx=(10, 0))
        self.custom_exit_button = ctk.CTkButton(
            action_row, text='改为整包转换', command=self._exit_custom,
            fg_color='transparent', hover_color='#EFF6FF', text_color=COLORS['accent'],
            width=100, height=32, font=(family, 11))
        self.cancel_button = ctk.CTkButton(
            action_row, text='取消', command=self.cancel, fg_color='transparent',
            hover_color='#FEF2F2', text_color=COLORS['error'], width=54, height=32,
            font=(family, 11))
        self.advanced_toggle = ctk.CTkCheckBox(
            action_row, text='更多设置', variable=self.advanced_var,
            command=self._toggle_advanced, font=(family, 11),
            text_color=COLORS['muted'], fg_color=COLORS['accent'],
            hover_color=COLORS['accent_active'], checkbox_width=16, checkbox_height=16,
            corner_radius=4, border_width=2)
        self.advanced_toggle.pack(side='right')

        ctk.CTkLabel(step2_body, textvariable=self.install_hint, font=(family, 10),
                     text_color=COLORS['muted'], anchor='w', justify='left',
                     wraplength=1040).grid(row=2, column=0, sticky='ew', pady=(8, 0))
        self.progressbar = ctk.CTkProgressBar(
            step2_body, height=8, corner_radius=4, fg_color='#E2E8F0',
            progress_color=COLORS['accent'])
        self.progressbar.grid(row=3, column=0, sticky='ew', pady=(10, 0))
        self.progressbar.set(0)
        self.status_label = ctk.CTkLabel(
            step2_body, textvariable=self.status_var, font=(family, 12, 'bold'),
            text_color=COLORS['text'], anchor='w', justify='left')
        self.status_label.grid(row=4, column=0, sticky='ew', pady=(6, 0))

        self.advanced_frame = ctk.CTkFrame(step2_body, fg_color='#F8FAFC', corner_radius=10)
        self.advanced_frame.grid(row=5, column=0, sticky='ew', pady=(8, 0))
        self.advanced_frame.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(self.advanced_frame, text='转换策略', font=(family, 11),
                     text_color=COLORS['text']).grid(row=0, column=0, sticky='w', padx=(12, 8), pady=10)
        self.strategy_combo = ctk.CTkOptionMenu(
            self.advanced_frame, variable=self.strategy_var, values=list(STRATEGIES),
            command=self._strategy_changed, fg_color='white', button_color='#E2E8F0',
            button_hover_color='#CBD5E1', text_color=COLORS['text'], corner_radius=8,
            height=32, width=210, font=(family, 11), dropdown_font=(family, 11))
        self.strategy_combo.grid(row=0, column=1, sticky='w', pady=10)
        self.visual_check = ctk.CTkCheckBox(
            self.advanced_frame, text='生成离线视觉 A/B（较慢，仅辅助）', variable=self.visual_var,
            font=(family, 10), text_color=COLORS['muted'], fg_color=COLORS['accent'],
            hover_color=COLORS['accent_active'], checkbox_width=16, checkbox_height=16,
            corner_radius=4, border_width=2)
        self.visual_check.grid(row=0, column=2, sticky='e', padx=12, pady=10)
        ctk.CTkLabel(self.advanced_frame, textvariable=self.strategy_help, font=(family, 10),
                     text_color=COLORS['muted'], anchor='w', justify='left',
                     wraplength=980).grid(row=1, column=0, columnspan=3, sticky='ew',
                                          padx=12, pady=(0, 10))
        self.advanced_frame.grid_remove()

        # Optional gun table (only for partial conversion).
        guns_box = ctk.CTkFrame(content, fg_color=COLORS['surface'], corner_radius=16,
                                border_width=1, border_color=COLORS['border'])
        guns_box.grid(row=2, column=0, sticky='nsew', padx=0, pady=(8, 0))
        self.guns_box = guns_box
        guns_box.grid_columnconfigure(0, weight=1)
        guns_box.grid_rowconfigure(2, weight=1, minsize=200)
        ctk.CTkLabel(guns_box, text='枪械列表', font=(family, 14, 'bold'),
                     text_color=COLORS['accent']).grid(row=0, column=0, sticky='w', padx=18, pady=(12, 0))
        ctk.CTkLabel(guns_box, textvariable=self.summary_var, font=(family, 11),
                     text_color=COLORS['muted']).grid(row=1, column=0, sticky='w', padx=18, pady=(4, 6))
        columns = ('check', 'name', 'id', 'cubes', 'bones', 'vertices', 'verdict', 'reason')
        self.tree = ttk.Treeview(guns_box, columns=columns, show='headings',
                                 selectmode='browse', height=8)
        headings = ('选择', '枪械名称', '枪械 ID', 'Cube', '骨骼', 'Mesh 顶点', '判定', '原因 / 提醒')
        widths = (48, 190, 185, 58, 52, 90, 88, 260)
        for key, heading, width in zip(columns, headings, widths):
            self.tree.heading(key, text=heading)
            self.tree.column(key, width=width, minwidth=40, stretch=key in ('name', 'id', 'reason'),
                             anchor='center' if key in ('check', 'cubes', 'bones', 'vertices', 'verdict') else 'w')
        self.tree.grid(row=2, column=0, sticky='nsew', padx=(18, 0))
        scroll = ttk.Scrollbar(guns_box, orient='vertical', command=self.tree.yview)
        scroll.grid(row=2, column=1, sticky='ns', padx=(0, 10))
        horizontal = ttk.Scrollbar(guns_box, orient='horizontal', command=self.tree.xview)
        horizontal.grid(row=3, column=0, sticky='ew', padx=(18, 0))
        self.tree.configure(yscrollcommand=scroll.set, xscrollcommand=horizontal.set)
        self.tree.tag_configure('BLOCKED', foreground=COLORS['error'])
        self.tree.tag_configure('CAUTION', foreground=COLORS['warning'])
        self.tree.bind('<Button-1>', self._tree_click)
        self.tree.bind('<space>', self._tree_space)
        self.tree.bind('<<TreeviewSelect>>', self._show_gun_detail)
        controls = ctk.CTkFrame(guns_box, fg_color='transparent')
        controls.grid(row=4, column=0, sticky='ew', padx=18, pady=(8, 12))
        self.select_toggle_button = ctk.CTkButton(
            controls, text='全选支持', command=self._toggle_all_supported,
            fg_color='transparent', hover_color='#EFF6FF', text_color=COLORS['accent'],
            width=80, height=28, font=(family, 11))
        self.select_toggle_button.pack(side='left')
        ctk.CTkLabel(controls, text='点击行首或按空格切换选中；BLOCKED 不可转换。',
                     font=(family, 10), text_color=COLORS['muted']).pack(side='left', padx=10)
        self.detail_var = tk.StringVar(value='点击一行查看完整原因。')
        ctk.CTkLabel(guns_box, textvariable=self.detail_var, font=(family, 10),
                     text_color=COLORS['muted'], anchor='w', justify='left',
                     wraplength=980).grid(row=5, column=0, columnspan=2, sticky='ew',
                                          padx=18, pady=(0, 12))
        self.guns_box.grid_remove()

        # STEP 3: outcome.
        step3_box, step3_head, self.step3_title, step3_body = make_card(
            3, 'STEP 3 · 启动游戏', pady=(8, 0))
        self.step3_box = step3_box
        self.step3_hint = tk.StringVar(
            value='完成后成品会直接出现在 tacz 根目录，原枪包归档到 ToMesh-originals。')
        ctk.CTkLabel(step3_body, textvariable=self.step3_hint, font=(family, 16, 'bold'),
                     text_color=COLORS['text'], anchor='w', justify='left',
                     wraplength=1040).grid(row=0, column=0, sticky='ew')
        self.result_var = tk.StringVar(value='')
        self.result_var_label = ctk.CTkLabel(
            step3_body, textvariable=self.result_var, font=(family, 11),
            text_color=COLORS['muted'], anchor='w', justify='left', wraplength=1040)
        self.result_var_label.grid(row=1, column=0, sticky='ew', pady=(8, 0))
        self.result_var_label.grid_remove()
        self.result_meta = tk.StringVar(value='')
        self.result_meta_label = ctk.CTkLabel(
            step3_body, textvariable=self.result_meta, font=(family, 10),
            text_color=COLORS['muted'], anchor='w', justify='left', wraplength=1040)
        self.result_meta_label.grid(row=2, column=0, sticky='ew', pady=(4, 0))
        self.result_meta_label.grid_remove()
        ctk.CTkLabel(step3_body, text='完成后：启动 Minecraft；若游戏已在运行，请重启或重新加载资源包。',
                     font=(family, 10), text_color=COLORS['muted'], anchor='w').grid(
            row=3, column=0, sticky='ew', pady=(8, 0))
        self.result_actions = ctk.CTkFrame(step3_body, fg_color='transparent')
        self.result_actions.grid(row=4, column=0, sticky='w', pady=(8, 0))
        self.output_button = ctk.CTkButton(
            self.result_actions, text='打开结果文件夹', command=self._open_output,
            fg_color='transparent', hover_color='#EFF6FF', text_color=COLORS['accent'],
            width=116, height=30, font=(family, 11))
        self.output_button.pack(side='left')
        self.report_button = ctk.CTkButton(
            self.result_actions, text='查看报告', command=self._open_report,
            fg_color='transparent', hover_color='#EFF6FF', text_color=COLORS['accent'],
            width=84, height=30, font=(family, 11))
        self.report_button.pack(side='left', padx=(6, 0))
        self.result_actions.grid_remove()

        log_bar = ctk.CTkFrame(shell, fg_color='transparent')
        log_bar.grid(row=6, column=0, sticky='ew', padx=28, pady=(2, 8))
        self.log_var = tk.BooleanVar(value=False)
        self.log_toggle = ctk.CTkCheckBox(
            log_bar, text='显示运行日志', variable=self.log_var, command=self._toggle_log,
            font=(family, 10), text_color=COLORS['muted'], fg_color=COLORS['accent'],
            hover_color=COLORS['accent_active'], checkbox_width=15, checkbox_height=15,
            corner_radius=4, border_width=2)
        self.log_toggle.pack(side='left')
        self.log_box = ctk.CTkFrame(shell, fg_color=COLORS['surface'], corner_radius=12,
                                    border_width=1, border_color=COLORS['border'])
        self.log_box.grid(row=7, column=0, sticky='nsew', padx=28, pady=(6, 16))
        self.log_box.grid_columnconfigure(0, weight=1)
        self.log_box.grid_rowconfigure(0, weight=1)
        self.log_text = tk.Text(self.log_box, height=5, wrap='word', state='disabled',
                                relief='flat', borderwidth=0, highlightthickness=0,
                                background='#F8FAFC', foreground=COLORS['muted'],
                                font=(family, 10), padx=10, pady=8)
        self.log_text.grid(row=0, column=0, sticky='nsew', padx=(6, 0), pady=6)
        log_scroll = ttk.Scrollbar(self.log_box, orient='vertical', command=self.log_text.yview)
        log_scroll.grid(row=0, column=1, sticky='ns', padx=(0, 6), pady=6)
        self.log_text.configure(yscrollcommand=log_scroll.set)
        self.log_box.grid_remove()

        self._install_changed()
        self._update_controls()
        self._log('就绪：扫描到枪包后点击「一键转换全部枪包」。')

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

    def _install_changed(self):
        self.install_var.set(True)
        state = 'normal' if not self.busy and not self.closing else 'disabled'
        self.trash_check.configure(state=state)
        self.install_hint.set(f'安装目录：{self.base}   ·   原包归档：{self.base / "ToMesh-originals"}')

    def _toggle_advanced(self):
        if self.advanced_var.get():
            self.advanced_frame.grid()
            self.advanced_toggle.configure(text='收起更多设置')
        else:
            self.advanced_frame.grid_remove()
            self.advanced_toggle.configure(text='更多设置')
        if not self.custom_mode and not self.log_var.get():
            self._set_window_height(self.full_height if self.advanced_var.get() else self.compact_height)

    def _toggle_log(self):
        if self.log_var.get():
            self.log_box.grid()
            self.shell.grid_rowconfigure(7, weight=1, minsize=110)
            self._set_window_height(self.full_height)
        else:
            self.log_box.grid_remove()
            self.shell.grid_rowconfigure(7, weight=0, minsize=0)
            if not self.custom_mode and not self.advanced_var.get():
                self._set_window_height(self.compact_height)

    def _show_log(self):
        if not self.log_var.get():
            self.log_var.set(True)
            self._toggle_log()

    def _update_steps(self):
        if not hasattr(self, 'step_badges'):
            return
        result_ok = bool(self.result and self.result.get('ok'))
        if self.busy:
            active = 1 if self._task_name in ('inspecting', 'converting') else 0
            done = 0 if active == 1 else -1
        elif result_ok:
            active, done = 2, 1
        elif (self.candidates if self.batch_mode else self.source):
            active, done = 1, 0
        else:
            active, done = 0, -1
        for index, badge in enumerate(self.step_badges):
            if index == active:
                badge.configure(fg_color=COLORS['accent'], text_color='white')
            elif index <= done:
                badge.configure(fg_color='#DCFCE7', text_color='#15803D')
            else:
                badge.configure(fg_color='#E2E8F0', text_color=COLORS['muted'])
        if hasattr(self, 'step3_hint'):
            if result_ok:
                self.step3_hint.set('完成：成品已直接安装到 tacz，现在可以启动游戏。')
            else:
                self.step3_hint.set('完成后成品会直接出现在 tacz 根目录，原枪包归档到 ToMesh-originals。')

    def _set_window_height(self, height: int):
        self.root.update_idletasks()
        width = max(self.root.winfo_width(), 900)
        x, y = self.root.winfo_x(), self.root.winfo_y()
        self.root.geometry(f'{width}x{height}+{x}+{y}')

    def _start_custom(self):
        if self.busy or not self.source:
            return
        self.custom_mode = True
        self.source_box.grid_remove()
        self.step3_box.grid_remove()
        self.step2_title.configure(text='STEP 2 · 选择要转换的枪械')
        self.step2_hint.set('勾选需要转换的枪械；BLOCKED 枪械不可选择。')
        self._set_window_height(self.full_height)
        self.guns_box.grid()
        self.content.grid_rowconfigure(2, weight=3, minsize=300)
        self.content.grid_rowconfigure(3, weight=0, minsize=0)
        if not self.custom_exit_button.winfo_manager():
            self.custom_exit_button.pack(side='left', padx=(8, 0))
        if self.custom_button.winfo_manager():
            self.custom_button.pack_forget()
        self._update_controls()
        if not (self.inspection is not None and self.audited_strategy == self.strategy):
            self.audit()
        else:
            self._selection_summary()

    def _exit_custom(self):
        if self.busy:
            return
        self.custom_mode = False
        self.source_box.grid()
        self.step3_box.grid()
        if self.batch_mode:
            self.step2_title.configure(text='STEP 2 · 一键转换全部枪包')
            self.step2_hint.set('扫描 tacz 目录内的全部枪包，逐个转换、验证并自动安装。')
        else:
            self.step2_title.configure(text='STEP 2 · 一键转换并安装')
            self.step2_hint.set('转换此枪包全部可转换枪械，验证通过后自动安装到 tacz。')
        self._set_window_height(self.compact_height)
        self.guns_box.grid_remove()
        self.content.grid_rowconfigure(2, weight=0, minsize=0)
        self.content.grid_rowconfigure(3, weight=1)
        if self.custom_exit_button.winfo_manager():
            self.custom_exit_button.pack_forget()
        if not self.custom_button.winfo_manager():
            self.custom_button.pack(side='left', padx=(12, 0))
        self._update_controls()

    def _toggle_all_supported(self):
        supported = {iid for iid, gun in self.guns.items() if gun_is_supported(gun)}
        if supported and all(iid in self.checked for iid in supported):
            self._select_none()
        else:
            self._select_supported()

    def _update_controls(self):
        idle = not self.busy and not self.closing
        self.source_combo.configure(state='normal' if idle and not self.batch_mode else 'disabled')
        self.source_menu.configure(state='normal' if idle and not self.batch_mode else 'disabled')
        self.strategy_combo.configure(state='readonly' if idle else 'disabled')
        for widget in (self.visual_check, self.advanced_toggle):
            widget.configure(state='normal' if idle else 'disabled')
        self.trash_check.configure(state='normal' if idle else 'disabled')
        self.single_button.configure(state='normal' if idle else 'disabled')
        self.rescan_button.configure(state='normal' if idle else 'disabled')
        valid_audit = self.inspection is not None and self.audited_strategy == self.strategy
        if self.busy:
            self.main_button.configure(state='disabled')
        elif self.batch_mode:
            if not self.candidates:
                self.main_button.configure(
                    text=('已完成' if self.result and self.result.get('ok') else '没有待处理枪包'),
                    command=self.convert, state='disabled', fg_color='#E2E8F0',
                    text_color=COLORS['muted'])
            else:
                self.main_button.configure(text='一键转换全部枪包', command=self.convert,
                                           state='normal', fg_color=COLORS['primary'],
                                           text_color='white')
        elif not self.source:
            self.main_button.configure(text='先选择枪包', command=self.convert, state='disabled',
                                       fg_color='#E2E8F0', text_color=COLORS['muted'])
        elif not self.custom_mode:
            self.main_button.configure(text='一键转换并安装', command=self.convert, state='normal',
                                       fg_color=COLORS['primary'], text_color='white')
        elif not valid_audit:
            self.main_button.configure(text='准备枪械列表…', command=self.convert, state='disabled')
        elif not self.checked:
            self.main_button.configure(text='请选择枪械', command=self.convert, state='disabled')
        else:
            self.main_button.configure(text='转换所选', command=self.convert, state='normal',
                                       fg_color=COLORS['primary'], text_color='white')
        want_custom = idle and not self.batch_mode and self.source and not self.custom_mode
        self.custom_button.configure(state='normal' if want_custom else 'disabled')
        if want_custom and not self.custom_button.winfo_manager():
            self.custom_button.pack(side='left', padx=(12, 0))
        elif not want_custom and self.custom_button.winfo_manager():
            self.custom_button.pack_forget()
        self.custom_exit_button.configure(
            state='normal' if idle and self.custom_mode else 'disabled')
        self.select_toggle_button.configure(
            state='normal' if idle and valid_audit and self.custom_mode else 'disabled')
        self.log_toggle.configure(state='normal' if idle else 'disabled')
        if self.busy and not self.cancel_button.winfo_manager():
            self.cancel_button.pack(side='left', padx=(8, 0))
        elif not self.busy and self.cancel_button.winfo_manager():
            self.cancel_button.pack_forget()
        self.cancel_button.configure(state='normal' if self.busy and not self.cancel_event.is_set() else 'disabled')
        has_result = bool(self.result and not self.busy)
        if has_result:
            if not self.result_actions.winfo_manager():
                self.result_actions.grid()
        elif self.result_actions.winfo_manager():
            self.result_actions.grid_remove()
        self.output_button.configure(state='normal' if self.output_dir and not self.busy else 'disabled')
        has_report = self.result and self.result.get('report_html')
        self.report_button.configure(state='normal' if has_report and not self.busy else 'disabled')
        self._update_steps()

    def _start_task(self, name, work, handler):
        if self.busy or self.closing:
            return
        self.busy = True
        self.cancel_event = threading.Event()
        self._task_name, self._task_handler = name, handler
        self._record_phase(name)
        self.status_var.set({'scanning': '正在扫描枪包…', 'inspecting': '正在准备枪械列表…',
                             'converting': '正在转换、验证并安装…'}[name])
        self.status_label.configure(text_color=COLORS['text'])
        self.progressbar.set(0)
        self.progressbar.start()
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
                    self.progressbar.set(max(0.0, min(1.0, current / total)))
            else:
                self.busy = False
                self._flush_pending_log()
                self.progressbar.stop()
                self.progressbar.set(0)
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
                        self._log('取消请求发出后任务已结束；请查看日志确认最终安装/归档状态。')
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
            from .inventory import inspect_packs
            from .service import scan_candidates
            paths = scan_candidates(self.base)
            return {'paths': paths, 'inventory': inspect_packs(paths)}
        self._start_task('scanning', scan, self._scanned)

    def _scanned(self, values):
        if isinstance(values, dict):
            inventory = values.get('inventory') or {}
            values = values.get('paths') or []
        else:
            inventory = {}
        self.inventory = inventory
        paths = []
        for value in list(values) + self.initial_sources:
            path = Path(value).expanduser().resolve()
            if path.exists() and path not in paths:
                paths.append(path)
        previous = self.source
        self.candidates = paths
        self.source_combo.configure(values=[str(p) for p in paths])
        summary = f'已发现 {len(paths)} 个枪包，将全部转换' if paths else '没有发现待处理枪包'
        if inventory.get('cross_pack_refs'):
            summary += f' · {inventory["cross_pack_refs"]} 个跨包引用'
        self.batch_summary_var.set(summary)
        self._log(f'扫描完成：找到 {len(paths)} 个候选枪包。')
        if inventory:
            self._log(
                f'依赖检查：{inventory.get("packs", 0)} 个枪包 / '
                f'{inventory.get("guns", 0)} 把枪 / '
                f'{inventory.get("cross_pack_refs", 0)} 个跨包引用 / '
                f'{inventory.get("missing_refs", 0)} 个缺失引用。')
            for dep in (inventory.get('dependencies') or [])[:8]:
                self._log(f"依赖：{dep.get('from')} → {dep.get('to')}（{dep.get('refs')} 个资源）")
        self._record_phase('scanned')
        if not paths:
            self.source = None
            self.source_var.set('')
            self._invalidate_audit()
            self.source_info.set('未发现同目录 ZIP 或含 gunpack.meta.json 的文件夹，可手动选择。')
            self.status_var.set('没有找到枪包')
            if self.smoke_dir:
                self._finish_smoke(False, '未扫描到合成 ZIP 枪包。')
            self._update_controls()
            return
        if self.smoke_dir:
            zip_paths = [p for p in paths if p.suffix.lower() == '.zip' and p.is_file()]
            if not zip_paths:
                self._finish_smoke(False, '扫描结果中没有 ZIP。')
                return
            preferred = next((p for p in zip_paths if p.name == 'ToMeshDesktopSmoke.zip'), zip_paths[0])
            self.initial_sources = []
            self._set_source(preferred)
            self.status_var.set('枪包已就绪，点击「一键转换并安装」')
            self._smoke_before = _fingerprint(preferred)
            self._smoke_evidence['discovered_sources'] = [str(p) for p in paths]
            self._smoke_evidence['inventory'] = inventory
            self._smoke_evidence['scanned'] = self._snapshot()
            self.visual_var.set(False)
            self.install_var.set(True)
            self.trash_var.set(False)
            self._install_changed()
            self.root.after(250, self._smoke_start_custom)
            return
        if self.batch_mode:
            self.source = None
            self.source_var.set('')
            self._invalidate_audit()
            self.source_info.set(f'tacz 目录 · {self.base} · 将按顺序处理全部枪包')
            self.status_var.set(f'已发现 {len(paths)} 个枪包，点击「一键转换全部枪包」')
            self._update_controls()
            return
        preferred = previous
        if preferred not in paths:
            preferred = paths[0]
        self._set_source(preferred)
        self.status_var.set('枪包已就绪，点击「一键转换并安装」')

    def _set_source(self, path: Path):
        self.batch_mode = False
        self.source = path
        self.source_var.set(str(path))
        self.batch_row.grid_remove()
        self.single_row.grid()
        self.source_title.configure(text='STEP 1 · 选择枪包')
        self.step2_title.configure(text='STEP 2 · 一键转换并安装')
        self.step2_hint.set('转换此枪包全部可转换枪械，验证通过后自动安装到 tacz。')
        self._invalidate_audit()
        kind = 'ZIP' if path.is_file() else '文件夹'
        self.source_info.set(f'{kind} · {path}')
        self.status_var.set('枪包已就绪，点击「一键转换并安装」')
        self._update_controls()

    def _source_selected(self, value=None):
        if self.busy or not value:
            return
        for path in self.candidates:
            if str(path) == str(value):
                self._set_source(path)
                return

    def _enter_single_mode(self):
        if self.busy:
            return
        if not self.candidates:
            messagebox.showinfo('没有待处理枪包', '先扫描或选择枪包，再进入单包模式。', parent=self.root)
            return
        self._set_batch_mode(False)

    def _single_menu(self):
        if self.busy:
            return
        menu = tk.Menu(self.root, tearoff=False)
        menu.add_command(label='选择 ZIP 文件…', command=self._choose_zip)
        menu.add_command(label='选择枪包文件夹…', command=self._choose_folder)
        self._single_menu_widget = menu
        try:
            menu.tk_popup(self.source_menu.winfo_rootx(), self.source_menu.winfo_rooty() + 24)
        finally:
            menu.grab_release()

    def _set_batch_mode(self, enabled=True):
        if self.busy:
            return
        self.batch_mode = bool(enabled)
        if self.batch_mode:
            self.source = None
            self.source_var.set('')
            self.batch_row.grid()
            self.single_row.grid_remove()
            self.source_title.configure(text='STEP 1 · 扫描枪包')
            self.step2_title.configure(text='STEP 2 · 一键转换全部枪包')
            self.step2_hint.set('扫描 tacz 目录内的全部枪包，逐个转换、验证并自动安装。')
            self._invalidate_audit()
            self.source_info.set(f'tacz 目录 · {self.base} · 将按顺序处理全部枪包')
            self.batch_summary_var.set(
                f'已发现 {len(self.candidates)} 个枪包，将全部转换' if self.candidates else '没有发现待处理枪包')
            self.status_var.set(
                f'已发现 {len(self.candidates)} 个枪包，点击「一键转换全部枪包」' if self.candidates
                else '没有发现待处理枪包，请重新扫描')
        else:
            self.batch_row.grid_remove()
            self.single_row.grid()
            if self.source is None and self.candidates:
                self._set_source(self.candidates[0])
                return
        self._update_controls()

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
        self.summary_var.set('自定义选择：点击「自定义枪械…」审计后勾选。')
        self.detail_var.set('点击一行查看完整原因；点击选择列或按空格切换。')

    def _strategy_changed(self, _value=None):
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
            from .service import ProviderWorkspace, inspect_pack
            candidates = list(self.candidates)
            if source not in candidates:
                candidates.append(source)
            with ProviderWorkspace(candidates) as providers:
                roots = [root for src, root in providers if src != source]
                return inspect_pack(source, strategy=strategy, progress=progress, cancel=cancel,
                                    resource_roots=roots)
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
            if self.custom_mode:
                self.root.after(250, self._smoke_after_inspect)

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
        self.summary_var.set(f'{len(self.guns)} 把枪   ·   {counts["READY"] + counts["CAUTION"]} 可转换'
                             f'   ·   {counts["BLOCKED"]} 需处理   ·   已选 {len(self.checked)}')
        supported = {iid for iid, gun in self.guns.items() if gun_is_supported(gun)}
        if supported and all(iid in self.checked for iid in supported):
            self.select_toggle_button.configure(text='全不选')
        else:
            self.select_toggle_button.configure(text='全选支持')
        self._update_controls()

    def _toggle_gun(self, iid):
        if self.busy or iid not in self.guns:
            return
        gun = self.guns[iid]
        if not gun_is_supported(gun):
            self.detail_var.set(('不可选择：' + str(gun.get("reason") or gun.get("verdict", "UNKNOWN")))[:180])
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

    def _convert_batch(self):
        if self.busy:
            return
        if not self.candidates:
            messagebox.showinfo('没有待处理枪包', 'tacz 目录中没有发现 ZIP 或枪包文件夹。', parent=self.root)
            return
        if self.strategy == 'all' and not self.smoke_dir:
            if not messagebox.askyesno('确认激进策略', STRATEGY_HELP['all'] + '\n\n确认继续？',
                                       parent=self.root, default='no'):
                return
        trash = bool(self.trash_var.get())
        if trash and not self.smoke_dir:
            if not messagebox.askyesno(
                    '删除原枪包',
                    f'转换并验证成功后，{len(self.candidates)} 个原枪包以及 ToMesh-originals 中已有的全部原枪包\n'
                    '都会移入系统回收站。\n\n如果回收站不可用，会改为归档保留。确认继续？',
                    parent=self.root, default='no'):
                return
        self.result = None
        try:
            batch_root = make_output_directory(self.base, Path('全部枪包'))
        except Exception as exc:
            self._fail(str(exc), traceback.format_exc())
            return
        self.output_dir = batch_root
        sources = list(self.candidates)
        strategy = self.strategy
        visual = self.visual_var.get()
        self.result_var.set(f'批量工作目录：{batch_root}')
        self._log(f'批量转换 {len(sources)} 个枪包 → {batch_root}；安装到 {self.base}。')
        def work(progress, cancel):
            from .service import convert_batch
            return convert_batch(sources, batch_root, base_dir=self.base, strategy=strategy,
                                 visual=visual, progress=progress, cancel=cancel,
                                 trash_original=trash)
        self._start_task('converting', work, self._converted)

    def convert(self):
        if self.batch_mode:
            self._convert_batch()
            return
        if self.busy or not self.source:
            return
        if self.custom_mode:
            if not self.inspection or not self.checked or self.audited_strategy != self.strategy:
                return
            ids = self.selected_gun_ids()
        else:
            ids = None
        if self.strategy == 'all' and not self.smoke_dir:
            if not messagebox.askyesno('确认激进策略', STRATEGY_HELP['all'] + '\n\n确认继续？', parent=self.root, default='no'):
                return
        source, strategy = self.source, self.strategy
        visual = self.visual_var.get()
        install = True
        trash = bool(self.trash_var.get())
        if trash and not self.smoke_dir:
            if not messagebox.askyesno(
                    '删除原枪包',
                    '转换并验证成功后，当前原枪包以及 ToMesh-originals 中已有的全部原枪包\n'
                    '都会移入系统回收站。\n\n如果回收站不可用，会改为归档保留。确认继续？',
                    parent=self.root, default='no'):
                return
        self.result = None
        try:
            self.output_dir = make_output_directory(self.base, source)
        except Exception as exc:
            self._fail(str(exc), traceback.format_exc())
            return
        output_dir = self.output_dir
        self.result_var.set(f'工作目录：{output_dir}')
        action = '安装到 tacz，原枪包移入回收站' if trash else ('安装到 tacz，原枪包归档' if install else '仅生成独立输出')
        scope = f'{len(ids)} 把所选枪' if ids is not None else '整包全部可转换枪械'
        self._log(f'转换 {scope} → {output_dir}；{action}。')
        def convert(progress, cancel):
            from .service import ProviderWorkspace, convert_pack
            candidates = list(self.candidates)
            if source not in candidates:
                candidates.append(source)
            with ProviderWorkspace(candidates) as providers:
                roots = [root for src, root in providers if src != source]
                return convert_pack(source, output_dir, gun_ids=ids, strategy=strategy, visual=visual,
                                    progress=progress, cancel=cancel,
                                    audit_cache=((self.inspection or {}).get('audits') if self.custom_mode else None),
                                    audit_source=((self.inspection or {}).get('source') if self.custom_mode else None),
                                    audit_signature=((self.inspection or {}).get('source_signature') if self.custom_mode else None),
                                    install_to=(self.base if install else None),
                                    archive_dir=(self.base / 'ToMesh-originals' if install else None),
                                    trash_original=trash,
                                    trash_archived=trash,
                                    resource_roots=roots)
        self._start_task('converting', convert, self._converted)

    def _converted_batch(self, result):
        self.result = result
        self.output_dir = Path(result.get('output_dir') or self.output_dir or self.base)
        for warning in result.get('warnings') or []:
            if warning:
                self._log(f'警告：{warning}')
        self._record_phase('converted' if result.get('ok') else 'conversion_failed')
        total = int(result.get('total_packs') or len(result.get('packs') or []))
        processed = int(result.get('processed_packs') or 0)
        failed = int(result.get('failed_packs') or 0)
        converted = int(result.get('converted_guns') or 0)
        if result.get('ok'):
            self.status_var.set(f'批量完成：{total} 个枪包，共 {converted} 把枪，已安装到 tacz。')
            self.status_label.configure(text_color=COLORS['success'])
            self.step3_hint.set('批量转换完成：成品已全部安装到 tacz，现在可以启动游戏。')
        else:
            self.status_var.set(f'批量完成：{processed}/{total} 个枪包，成功 {processed - failed}，失败 {failed}。')
            self.status_label.configure(text_color=COLORS['warning'])
            self.step3_hint.set('批量转换完成但存在失败枪包；成功的成品已安装，失败项见报告。')
        self.result_var.set(f'批量输出：{self.output_dir}   ·   报告：{result.get("report_html") or "见输出目录"}')
        self.result_var_label.grid()
        failed_rows = [p for p in (result.get('packs') or []) if not p.get('ok')]
        if failed_rows:
            names = '、'.join(str(p.get('pack_name')) for p in failed_rows[:4])
            self.result_meta_label.grid()
            self.result_meta.set(f'失败 {failed} 个：{names}' + ('…' if failed > 4 else '')
                                 + '   ·   成功项已安装到 tacz，失败项原包保留。')
        else:
            self.result_meta_label.grid()
            self.result_meta.set(f'共 {total} 个枪包，全部成功；原包已归档到 ToMesh-originals。')
        failed_sources = {Path(p['source']).resolve() for p in failed_rows if p.get('source')}
        self.candidates = [p for p in self.candidates if p.resolve() in failed_sources and p.exists()]
        self.batch_summary_var.set(
            f'批量完成：{total - failed}/{total} 成功' if total else '没有待处理枪包')
        self.source_info.set(f'批量完成：成功 {total - failed}/{total}，输出 {self.output_dir}')
        self._update_controls()
        self._log(self.status_var.get(), force=True)
        self._persist_log()
        # Batch completion is reported inline. Do not block the user with an
        # extra "OK" dialog after a successful or partially successful run.

    def _converted(self, result):
        if not isinstance(result, dict):
            raise ValueError('服务返回的转换结果格式不正确。')
        if result.get('batch'):
            self._converted_batch(result)
            return
        self.result = result
        for warning in result.get('warnings') or []:
            self._log(f'警告：{warning}')
        self._record_phase('converted' if result.get('ok') else 'conversion_failed')
        if result.get('ok') and self.custom_mode:
            self._exit_custom()
        if result.get('ok'):
            self.progressbar.set(1)
            installation = result.get('installation') or {}
            if installation:
                action = {'archived': '原枪包已归档到 ToMesh-originals',
                          'trashed': '原枪包已移入回收站',
                          'archived_fallback': '回收站不可用，原枪包已改为归档'}.get(
                              installation.get('original_action'), '原枪包已处理')
                self.status_var.set(f'完成：已转换 {result.get("converted_guns", 0)} 把枪并安装到 tacz。{action}。')
                self.status_label.configure(text_color=COLORS['success'])
                installed = installation.get('installed_zip', '')
                self.result_var.set(f'已安装：{installed}   ·   现在可直接启动游戏测试。')
                self.result_var_label.grid()
                original = installation.get('original_backup')
                self.result_meta_label.grid()
                self.result_meta.set(
                    (f'原枪包：{original}' if original else '原枪包：已移入系统回收站')
                    + '   ·   报告与日志在 ToMesh-output 工作目录。')
                self.source_info.set(f'已安装：{installed}   ·   {action}')
                self.candidates = [p for p in self.candidates if p != self.source]
                self.source_combo.configure(values=[str(p) for p in self.candidates])
                self.source = None
                self.source_var.set('（本次已完成，选择新枪包可继续）')
                self._update_controls()
            else:
                self.status_var.set(f'完成：已转换 {result.get("converted_guns", 0)} 把枪。')
                self.result_var.set(f'输出：{result.get("output_zip") or self.output_dir}   ·   请查看报告。')
            self._log(self.status_var.get(), force=True)
        else:
            self.status_var.set('转换或验证未通过；请查看日志与 HTML 报告。')
            self.status_label.configure(text_color=COLORS['error'])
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
            self._log('请求取消；不强杀写文件线程。若已进入安装阶段，会等待安装安全完成并在日志中说明。')
            self._update_controls()

    def _cancelled(self, message):
        self._record_phase('cancelled')
        self.status_var.set('已取消。请查看输出目录报告和日志，确认是否已完成安装或源包仍保留。')
        self.status_label.configure(text_color=COLORS['warning'])
        self._log(message, force=True)
        self._flush_pending_log()
        self._persist_log()
        if self.smoke_dir:
            self._finish_smoke(False, '冒烟测试被取消。')

    def _fail(self, message, trace=''):
        self._record_phase('error')
        self.status_var.set('操作失败；请查看运行日志。')
        self.status_label.configure(text_color=COLORS['error'])
        self._show_log()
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
        target = None
        if self.result and self.result.get('batch') and self.output_dir:
            target = self.output_dir
        elif self.result and self.result.get('installation'):
            target = Path(self.result['installation']['installed_zip']).parent
        elif self.output_dir:
            target = self.output_dir
        if not target:
            return
        try:
            if sys.platform == 'win32':
                os.startfile(str(target))
            elif sys.platform == 'darwin':
                subprocess.Popen(['open', str(target)])
            else:
                subprocess.Popen(['xdg-open', str(target)])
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
            'inventory': self.inventory,
            'strategy': self.strategy, 'visual': self.visual_var.get(),
            'install': self.install_var.get(), 'trash_original': self.trash_var.get(),
            'summary': self.summary_var.get(), 'status': self.status_var.get(),
            'selected_gun_ids': self.selected_gun_ids(),
            'tree_rows': [{'iid': iid, 'values': list(self.tree.item(iid, 'values')), 'checked': iid in self.checked}
                          for iid in self.tree.get_children()],
            'buttons': {name: str(widget.cget('state')) for name, widget in
                        [('main', self.main_button), ('cancel', self.cancel_button),
                         ('open_output', self.output_button), ('open_report', self.report_button)]},
            'checkboxes': {'trash': str(self.trash_check.cget('state')),
                           'advanced': str(self.advanced_toggle.cget('state'))},
            'log_visible': self.log_var.get(), 'steps': [str(x.cget('fg_color')) for x in self.step_badges],
            'widget_sizes': {'tree': [self.tree.winfo_width(), self.tree.winfo_height()],
                             'log': [self.log_text.winfo_width(), self.log_text.winfo_height()]},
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

    def _smoke_start_custom(self):
        try:
            self._smoke_evidence['initial_screenshot'] = self._capture('gui-initial.png')
            self.custom_button.invoke()
        except Exception as exc:
            self._finish_smoke(False, str(exc))

    def _smoke_start_default_convert(self):
        try:
            if self.custom_mode or not self.main_button.winfo_manager():
                raise AssertionError('默认整包转换入口不可用。')
            self._smoke_evidence['whole_pack_default'] = True
            self.main_button.invoke()
        except Exception as exc:
            self._finish_smoke(False, str(exc))

    def _smoke_after_inspect(self):
        try:
            # Exercise actual selection widgets, not a shadow model.
            self.select_toggle_button.invoke()
            if self.checked or str(self.main_button.cget('state')) != 'disabled':
                raise AssertionError('全不选后转换按钮未禁用。')
            self.select_toggle_button.invoke()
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
            self._exit_custom()
            self.root.after(300, self._smoke_start_default_convert)
        except Exception as exc:
            self._finish_smoke(False, str(exc))

    def _smoke_after_convert(self):
        try:
            result = self.result or {}
            if not result.get('ok') or int(result.get('converted_guns', 0)) < 1:
                raise AssertionError('服务转换或验证失败。')
            for key in ('report_html', 'report_json'):
                if not result.get(key):
                    raise AssertionError(f'服务没有返回 {key}')
                path = Path(result[key]).resolve()
                if not path.is_file() or path.stat().st_size == 0:
                    raise AssertionError(f'缺失报告：{path}')
                if not self.output_dir or self.output_dir.resolve() not in path.parents:
                    raise AssertionError(f'报告不在本次隔离工作目录中：{path}')
            installation = result.get('installation') or {}
            if not installation:
                raise AssertionError('冒烟测试未验证安装到 tacz 的行为。')
            installed = Path(installation['installed_zip']).resolve()
            if not installed.is_file() or installed.parent != self.base.resolve():
                raise AssertionError(f'安装包不在 tacz 根目录：{installed}')
            if Path(installation['source']).exists():
                raise AssertionError('原枪包仍留在 tacz 根目录，未被归档。')
            backup = installation.get('original_backup')
            if backup:
                backup_hashes = set(_fingerprint(Path(backup)).values())
                if backup_hashes != set(self._smoke_before.values()):
                    raise AssertionError('归档后的原枪包内容与转换前不一致。')
                self._smoke_evidence['source_archived'] = True
                self._smoke_evidence['source_sha256'] = self._smoke_before
                self._smoke_evidence['original_backup'] = backup
            else:
                self._smoke_evidence['source_trashed'] = True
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
        root = ctk.CTk()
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
