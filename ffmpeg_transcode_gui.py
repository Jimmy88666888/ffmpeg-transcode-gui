# -*- coding: utf-8 -*-
"""FFmpeg 转码器 —— Windows 图形界面

把常用的 ffmpeg 转码命令做成界面：添加文件、选预设、调参数、点开始。

用法：
    双击「启动.bat」
    pythonw ffmpeg_transcode_gui.py
自检：
    python ffmpeg_transcode_gui.py --selftest
"""

import json
import os
import queue
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import ttk, filedialog, messagebox

APP_TITLE = "FFmpeg 转码器"
CONFIG_PATH = Path(__file__).with_name("ffmpeg_gui_config.json")
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

# ---------------------------------------------------------------- 参数表

PRESETS = [
    {"name": "MP4 · H.264（兼容最好）", "ext": "mp4", "mode": "video", "family": "h264", "aext": "aac"},
    {"name": "MP4 · H.265（体积更小）", "ext": "mp4", "mode": "video", "family": "hevc", "aext": "aac"},
    {"name": "WebM · VP9", "ext": "webm", "mode": "video", "family": "vp9", "aext": "opus"},
    {"name": "MKV · 流复制（不转码，最快）", "ext": "mkv", "mode": "remux", "family": None, "aext": "copy"},
    {"name": "音频 · MP3", "ext": "mp3", "mode": "audio", "family": None, "aext": "mp3"},
    {"name": "音频 · AAC（M4A）", "ext": "m4a", "mode": "audio", "family": None, "aext": "aac"},
    {"name": "GIF 动图（10fps，宽 480）", "ext": "gif", "mode": "gif", "family": "gif", "aext": None},
]
PRESET_MAP = {p["name"]: p for p in PRESETS}
HW_CHOICES = [("自动（软件编码）", "auto"), ("NVIDIA NVENC", "nvenc"), ("Intel QSV", "qsv"), ("AMD AMF", "amf")]
SCALES = ["保持原样", "1080p", "720p", "480p", "360p"]
FPS_CHOICES = ["保持原样", "24", "30", "60"]
AUDIO_CHOICES = ["复制原音频", "AAC 128k", "AAC 192k", "AAC 320k", "移除音频"]
VIDEO_EXTS = {".mp4", ".mkv", ".mov", ".avi", ".flv", ".wmv", ".webm", ".m4v", ".ts", ".m2ts", ".mpg", ".mpeg", ".3gp"}
AUDIO_EXTS = {".mp3", ".m4a", ".aac", ".flac", ".wav", ".ogg", ".opus", ".wma"}

# ---------------------------------------------------------------- 工具函数


def find_tool(name):
    """按环境变量 → PATH → 常见安装位置的顺序定位 ffmpeg / ffprobe。"""
    cands = []
    d = os.environ.get("FFMPEG_DIR")
    if d:
        cands += [os.path.join(d, name + ".exe"), os.path.join(d, name)]
    w = shutil.which(name)
    if w:
        cands.append(w)
    home = os.environ.get("USERPROFILE") or os.path.expanduser("~")
    cands += [
        os.path.join(home, "tools", "ffmpeg", "bin", name + ".exe"),
        os.path.join(home, "scoop", "apps", "ffmpeg", "current", "bin", name + ".exe"),
        "C:/ffmpeg/bin/" + name + ".exe",
        "C:/Program Files/ffmpeg/bin/" + name + ".exe",
    ]
    for c in cands:
        if c and os.path.isfile(c):
            return os.path.normpath(c)
    return None


def run_quiet(args, timeout=60):
    return subprocess.run(args, capture_output=True, text=True, timeout=timeout,
                          creationflags=CREATE_NO_WINDOW)


def probe_duration(ffprobe, path):
    try:
        r = run_quiet([ffprobe, "-v", "error", "-show_entries", "format=duration",
                       "-of", "default=nw=1:nk=1", path], timeout=30)
        return float((r.stdout or "").strip() or 0)
    except Exception:
        return 0.0


def probe_streams(ffprobe, path):
    """返回 (是否有视频流, 是否有音频流)；探测失败时按都有处理。"""
    try:
        r = run_quiet([ffprobe, "-v", "error", "-show_entries", "stream=codec_type",
                       "-of", "csv=p=0", path], timeout=30)
        t = (r.stdout or "").lower()
        return ("video" in t, "audio" in t)
    except Exception:
        return (True, True)


def available_encoders(ff):
    try:
        r = run_quiet([ff, "-hide_banner", "-encoders"], timeout=25)
        return set(re.findall(r"^\s*[VAS][A-Z.]{5}\s+(\S+)", r.stdout or "", re.M))
    except Exception:
        return set()


def parse_time(text):
    """'90'、'1:30'、'00:01:30.5' 都转成秒；空串返回 None。"""
    text = (text or "").strip()
    if not text:
        return None
    try:
        parts = text.split(":")
        if len(parts) == 3:
            return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
        if len(parts) == 2:
            return int(parts[0]) * 60 + float(parts[1])
        return float(parts[0])
    except ValueError:
        return None


def fmt_time(sec):
    return ("%.3f" % float(sec)).rstrip("0").rstrip(".")


def human_size(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return ("%.1f %s" % (n, unit)) if unit != "B" else ("%d B" % n)
        n /= 1024.0


def pick_vcodec(family, hw, encoders):
    if not family:
        return None
    soft = {"h264": "libx264", "hevc": "libx265", "vp9": "libvpx-vp9", "gif": "gif"}[family]
    if hw != "auto" and family in ("h264", "hevc"):
        hard = "%s_%s" % (family, hw)
        if hard in encoders:
            return hard
    return soft if soft in encoders else None


def quality_args(codec, q):
    if codec in ("libx264", "libx265"):
        return ["-crf", str(q), "-preset", "medium"]
    if codec == "libvpx-vp9":
        return ["-crf", str(q), "-b:v", "0"]
    if codec and codec.endswith("_nvenc"):
        return ["-rc", "vbr", "-cq", str(q), "-preset", "p5"]
    if codec and codec.endswith("_qsv"):
        return ["-global_quality", str(q)]
    if codec and codec.endswith("_amf"):
        return ["-rc", "cqp", "-qp_i", str(q), "-qp_p", str(q)]
    return []


def build_command(ff, job, o, encoders):
    """根据界面选项拼 ffmpeg 命令，返回 (参数列表, 输出路径)。"""
    preset = PRESET_MAP[o["preset"]]
    path = job["path"]
    args = [ff, "-hide_banner", "-y"]
    if o.get("trim_start") is not None:
        args += ["-ss", fmt_time(o["trim_start"])]
    args += ["-i", path]
    if o.get("trim_len"):
        args += ["-t", fmt_time(o["trim_len"])]

    if preset["mode"] == "remux":
        args += ["-map", "0", "-c", "copy"]
    elif preset["mode"] == "audio":
        args += ["-vn"]
        if preset["aext"] == "mp3":
            args += ["-c:a", "libmp3lame", "-q:a", "2"]
        else:
            args += ["-c:a", "aac", "-b:a", "192k"]
    elif preset["mode"] == "gif":
        args += ["-vf", "fps=10,scale=480:-2:flags=lanczos", "-an"]
    else:
        codec = pick_vcodec(preset["family"], o["hw"], encoders)
        if not codec:
            raise RuntimeError("没有可用的 %s 编码器（硬件编码不可用时请选「自动」）" % preset["family"])
        args += ["-map", "0:v:0", "-map", "0:a?"]
        args += ["-c:v", codec] + quality_args(codec, o["quality"])
        vf = []
        if o["scale"] != "保持原样":
            vf.append("scale=-2:%s" % o["scale"].rstrip("p"))
        if vf:
            args += ["-vf", ",".join(vf)]
        if o["fps"] != "保持原样":
            args += ["-r", o["fps"]]

        audio = o["audio"]
        if audio == "移除音频":
            args += ["-an"]
        elif audio == "复制原音频":
            args += ["-c:a", "copy"]
        else:
            br = {"AAC 128k": "128k", "AAC 192k": "192k", "AAC 320k": "320k"}[audio]
            if preset["aext"] == "opus":
                args += ["-c:a", "libopus", "-b:a", "160k"]
            else:
                args += ["-c:a", "aac", "-b:a", br]

    if preset["ext"] == "mp4":
        args += ["-movflags", "+faststart"]
    if o.get("extra"):
        try:
            args += shlex.split(o["extra"], posix=False)
        except ValueError:
            args += [o["extra"]]

    outdir = o.get("outdir") or os.path.dirname(path)
    stem = Path(path).stem
    suffix = o.get("suffix") or "_transcoded"
    out = os.path.join(outdir, "%s%s.%s" % (stem, suffix, preset["ext"]))
    n = 1
    while os.path.exists(out):
        out = os.path.join(outdir, "%s%s_%d.%s" % (stem, suffix, n, preset["ext"]))
        n += 1

    args += ["-progress", "pipe:1", "-nostats", "-loglevel", "warning", out]
    return args, out


# ---------------------------------------------------------------- 转码线程


class Transcoder(threading.Thread):
    def __init__(self, jobs, options, ff, ffprobe, encoders, outq):
        super().__init__(daemon=True)
        self.jobs = jobs
        self.options = options
        self.ff = ff
        self.ffprobe = ffprobe
        self.encoders = encoders
        self.outq = outq
        self.proc = None
        self.stopped = False
        self.success = 0
        self.failed = 0

    def cancel(self):
        self.stopped = True
        p = self.proc
        if p and p.poll() is None:
            try:
                p.terminate()
            except Exception:
                pass

    def _read_stderr(self, proc):
        try:
            for line in proc.stderr:
                line = line.rstrip()
                if line:
                    self.outq.put(("log", line))
        except Exception:
            pass

    def run(self):
        total = len(self.jobs)
        for idx, job in enumerate(self.jobs, 1):
            if self.stopped:
                self.outq.put(("log", "已取消，剩余任务跳过"))
                break
            self.outq.put(("job_start", idx, total, job))
            try:
                args, outpath = build_command(self.ff, job, self.options, self.encoders)
            except Exception as exc:
                self.failed += 1
                self.outq.put(("log", "跳过 %s：%s" % (os.path.basename(job["path"]), exc)))
                self.outq.put(("job_end", idx, False, str(exc)))
                continue

            self.outq.put(("log", "命令：" + " ".join('"%s"' % a if " " in a else a for a in args)))
            try:
                self.proc = subprocess.Popen(
                    args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    text=True, encoding="utf-8", errors="replace",
                    creationflags=CREATE_NO_WINDOW)
            except Exception as exc:
                self.failed += 1
                self.outq.put(("log", "无法启动 ffmpeg：%s" % exc))
                self.outq.put(("job_end", idx, False, str(exc)))
                continue

            threading.Thread(target=self._read_stderr, args=(self.proc,), daemon=True).start()
            dur = float(job.get("duration") or 0)
            try:
                for line in self.proc.stdout:
                    if self.stopped:
                        break
                    line = line.strip()
                    if line.startswith("out_time_us="):
                        try:
                            us = int(line.split("=", 1)[1])
                        except ValueError:
                            continue
                        pct = min(100.0, (us / 1e6 / dur * 100.0) if dur > 0 else 0.0)
                        self.outq.put(("progress", idx, pct))
                    elif line.startswith("speed="):
                        self.outq.put(("speed", line.split("=", 1)[1]))
            except Exception:
                pass
            self.proc.wait()
            if self.proc.returncode == 0 and os.path.exists(outpath) and os.path.getsize(outpath) > 0:
                self.success += 1
                self.outq.put(("job_end", idx, True, outpath))
            else:
                self.failed += 1
                self.outq.put(("job_end", idx, False, "ffmpeg 退出码 %s" % self.proc.returncode))

        self.outq.put(("done", self.success, self.failed, self.stopped))


# ---------------------------------------------------------------- 主界面


class App:
    def __init__(self, root):
        self.root = root
        self.ff = find_tool("ffmpeg")
        self.ffprobe = find_tool("ffprobe")
        self.encoders = available_encoders(self.ff) if self.ff else set()
        self.jobs = []
        self.queue = queue.Queue()
        self.worker = None
        self._build_vars()
        self._build_ui()
        self._load_config()
        root.protocol("WM_DELETE_WINDOW", self._on_close)
        root.after(120, self._drain)
        if not self.ff:
            messagebox.showwarning("找不到 ffmpeg",
                                   "没有找到 ffmpeg。\n请安装后把 ffmpeg 加入 PATH，"
                                   "或设置环境变量 FFMPEG_DIR 指向其 bin 目录。")

    # ---------- 变量 ----------
    def _build_vars(self):
        self.var_preset = tk.StringVar(value=PRESETS[0]["name"])
        self.var_hw = tk.StringVar(value=HW_CHOICES[0][0])
        self.var_quality = tk.IntVar(value=23)
        self.var_scale = tk.StringVar(value="保持原样")
        self.var_fps = tk.StringVar(value="保持原样")
        self.var_audio = tk.StringVar(value="AAC 192k")
        self.var_outdir = tk.StringVar(value="")
        self.var_suffix = tk.StringVar(value="_transcoded")
        self.var_start = tk.StringVar(value="")
        self.var_end = tk.StringVar(value="")
        self.var_extra = tk.StringVar(value="")

    # ---------- 界面 ----------
    def _build_ui(self):
        self.root.title(APP_TITLE)
        self.root.geometry("900x760")
        self.root.minsize(820, 680)
        try:
            ttk.Style().theme_use("clam")
        except Exception:
            pass

        # 文件列表
        top = ttk.LabelFrame(self.root, text="待转码文件", padding=8)
        top.pack(fill="both", expand=False, padx=10, pady=(10, 6))
        cols = ("name", "duration", "size")
        self.tree = ttk.Treeview(top, columns=cols, show="headings", height=5)
        for c, t, w in (("name", "文件", 520), ("duration", "时长", 90), ("size", "大小", 90)):
            self.tree.heading(c, text=t)
            self.tree.column(c, width=w, anchor="w" if c == "name" else "center")
        self.tree.pack(side="left", fill="both", expand=True, padx=(0, 8))
        btns = ttk.Frame(top)
        btns.pack(side="right", fill="y")
        ttk.Button(btns, text="添加文件", command=self.add_files).pack(fill="x", pady=2)
        ttk.Button(btns, text="添加文件夹", command=self.add_folder).pack(fill="x", pady=2)
        ttk.Button(btns, text="移除选中", command=self.remove_selected).pack(fill="x", pady=2)
        ttk.Button(btns, text="清空", command=self.clear_jobs).pack(fill="x", pady=2)

        # 参数
        opt = ttk.LabelFrame(self.root, text="转码参数", padding=8)
        opt.pack(fill="x", padx=10, pady=6)
        for i in range(4):
            opt.columnconfigure(i * 2 + 1, weight=1)

        ttk.Label(opt, text="输出预设").grid(row=0, column=0, sticky="w", padx=4, pady=3)
        cb = ttk.Combobox(opt, textvariable=self.var_preset, values=[p["name"] for p in PRESETS],
                          state="readonly")
        cb.grid(row=0, column=1, sticky="ew", padx=4, pady=3)
        cb.bind("<<ComboboxSelected>>", lambda e: self._sync_preset())

        ttk.Label(opt, text="视频编码器").grid(row=0, column=2, sticky="w", padx=4, pady=3)
        self.hw_box = ttk.Combobox(opt, textvariable=self.var_hw,
                                   values=[h[0] for h in HW_CHOICES], state="readonly")
        self.hw_box.grid(row=0, column=3, sticky="ew", padx=4, pady=3)

        ttk.Label(opt, text="质量 CRF").grid(row=1, column=0, sticky="w", padx=4, pady=3)
        qf = ttk.Frame(opt)
        qf.grid(row=1, column=1, sticky="ew", padx=4, pady=3)
        self.quality_scale = ttk.Scale(qf, from_=14, to=34, variable=self.var_quality,
                                       command=lambda v: self._sync_quality())
        self.quality_scale.pack(side="left", fill="x", expand=True)
        self.lbl_quality = ttk.Label(qf, width=4, text="23")
        self.lbl_quality.pack(side="left", padx=6)

        ttk.Label(opt, text="分辨率").grid(row=1, column=2, sticky="w", padx=4, pady=3)
        ttk.Combobox(opt, textvariable=self.var_scale, values=SCALES, state="readonly").grid(
            row=1, column=3, sticky="ew", padx=4, pady=3)

        ttk.Label(opt, text="帧率").grid(row=2, column=0, sticky="w", padx=4, pady=3)
        ttk.Combobox(opt, textvariable=self.var_fps, values=FPS_CHOICES, state="readonly").grid(
            row=2, column=1, sticky="ew", padx=4, pady=3)

        ttk.Label(opt, text="音频").grid(row=2, column=2, sticky="w", padx=4, pady=3)
        self.audio_box = ttk.Combobox(opt, textvariable=self.var_audio, values=AUDIO_CHOICES,
                                      state="readonly")
        self.audio_box.grid(row=2, column=3, sticky="ew", padx=4, pady=3)

        ttk.Label(opt, text="起始时间").grid(row=3, column=0, sticky="w", padx=4, pady=3)
        ttk.Entry(opt, textvariable=self.var_start).grid(row=3, column=1, sticky="ew", padx=4, pady=3)
        ttk.Label(opt, text="结束时间").grid(row=3, column=2, sticky="w", padx=4, pady=3)
        ttk.Entry(opt, textvariable=self.var_end).grid(row=3, column=3, sticky="ew", padx=4, pady=3)
        ttk.Label(opt, text="留空表示整段；支持 90 / 1:30 / 00:01:30",
                  foreground="#666").grid(row=4, column=0, columnspan=4, sticky="w", padx=4)

        out = ttk.LabelFrame(self.root, text="输出", padding=8)
        out.pack(fill="x", padx=10, pady=6)
        out.columnconfigure(1, weight=1)
        ttk.Label(out, text="输出目录").grid(row=0, column=0, sticky="w", padx=4, pady=3)
        ttk.Entry(out, textvariable=self.var_outdir).grid(row=0, column=1, sticky="ew", padx=4, pady=3)
        ttk.Button(out, text="选择…", command=self.choose_outdir).grid(row=0, column=2, padx=4)
        ttk.Label(out, text="文件名后缀").grid(row=1, column=0, sticky="w", padx=4, pady=3)
        ttk.Entry(out, textvariable=self.var_suffix, width=18).grid(row=1, column=1, sticky="w", padx=4, pady=3)
        ttk.Label(out, text="高级参数").grid(row=2, column=0, sticky="w", padx=4, pady=3)
        ttk.Entry(out, textvariable=self.var_extra).grid(row=2, column=1, sticky="ew", padx=4, pady=3)
        ttk.Label(out, text="按 ffmpeg 命令行写法追加，例如 -tune film",
                  foreground="#666").grid(row=3, column=0, columnspan=3, sticky="w", padx=4)

        # 操作区
        bar = ttk.Frame(self.root)
        bar.pack(fill="x", padx=10, pady=(4, 6))
        self.btn_start = ttk.Button(bar, text="开始转码", command=self.start)
        self.btn_start.pack(side="left")
        self.btn_cancel = ttk.Button(bar, text="取消", command=self.cancel, state="disabled")
        self.btn_cancel.pack(side="left", padx=6)
        self.progress = ttk.Progressbar(bar, mode="determinate", maximum=100)
        self.progress.pack(side="left", fill="x", expand=True, padx=10)
        self.lbl_status = ttk.Label(bar, text="就绪", width=26)
        self.lbl_status.pack(side="left")

        # 日志
        logf = ttk.LabelFrame(self.root, text="日志", padding=6)
        logf.pack(fill="both", expand=True, padx=10, pady=(0, 10))
        self.log = tk.Text(logf, height=10, wrap="none", font=("Consolas", 9))
        ys = ttk.Scrollbar(logf, orient="vertical", command=self.log.yview)
        self.log.configure(yscrollcommand=ys.set)
        self.log.pack(side="left", fill="both", expand=True)
        ys.pack(side="right", fill="y")

        self._sync_preset()
        self._sync_quality()

    def _sync_quality(self):
        self.lbl_quality.configure(text=str(int(float(self.var_quality.get()))))

    def _sync_preset(self):
        p = PRESET_MAP.get(self.var_preset.get(), PRESETS[0])
        is_video = p["mode"] == "video"
        self.hw_box.configure(state="readonly" if is_video else "disabled")
        self.audio_box.configure(state="readonly" if is_video else "disabled")

    # ---------- 文件队列 ----------
    def add_files(self):
        paths = filedialog.askopenfilenames(
            title="选择要转码的文件",
            filetypes=[("媒体文件", "*.mp4 *.mkv *.mov *.avi *.flv *.wmv *.webm *.m4v *.ts *.m2ts "
                                  "*.mpg *.mpeg *.3gp *.mp3 *.m4a *.aac *.flac *.wav *.ogg *.opus *.wma"),
                       ("所有文件", "*.*")])
        self._append(paths)

    def add_folder(self):
        d = filedialog.askdirectory(title="选择文件夹（只收媒体文件的顶层）")
        if not d:
            return
        paths = []
        for name in sorted(os.listdir(d)):
            ext = os.path.splitext(name)[1].lower()
            full = os.path.join(d, name)
            if os.path.isfile(full) and ext in (VIDEO_EXTS | AUDIO_EXTS):
                paths.append(full)
        self._append(paths)

    def _append(self, paths):
        added = 0
        for p in paths:
            if any(j["path"] == p for j in self.jobs):
                continue
            dur = probe_duration(self.ffprobe, p) if self.ffprobe else 0
            job = {"path": p, "duration": dur}
            self.jobs.append(job)
            self.tree.insert("", "end", iid=p, values=(
                os.path.basename(p),
                time.strftime("%H:%M:%S", time.gmtime(int(dur))) if dur else "-",
                human_size(os.path.getsize(p))))
            added += 1
        if added and not self.var_outdir.get().strip() and self.jobs:
            self.var_outdir.set(os.path.dirname(self.jobs[0]["path"]))
        self.log_line("已添加 %d 个文件，队列共 %d 个" % (added, len(self.jobs)))

    def remove_selected(self):
        for iid in self.tree.selection():
            self.tree.delete(iid)
            self.jobs = [j for j in self.jobs if j["path"] != iid]

    def clear_jobs(self):
        self.tree.delete(*self.tree.get_children())
        self.jobs = []

    def choose_outdir(self):
        d = filedialog.askdirectory(title="选择输出目录")
        if d:
            self.var_outdir.set(d)

    # ---------- 运行 ----------
    def collect_options(self):
        start = parse_time(self.var_start.get())
        end = parse_time(self.var_end.get())
        trim_len = (end - start) if (start is not None and end is not None and end > start) else None
        hw = dict(HW_CHOICES)[self.var_hw.get()]
        return {
            "preset": self.var_preset.get(),
            "hw": hw,
            "quality": int(float(self.var_quality.get())),
            "scale": self.var_scale.get(),
            "fps": self.var_fps.get(),
            "audio": self.var_audio.get(),
            "outdir": self.var_outdir.get().strip(),
            "suffix": self.var_suffix.get().strip() or "_transcoded",
            "trim_start": start,
            "trim_len": trim_len,
            "extra": self.var_extra.get().strip(),
        }

    def start(self):
        if self.worker and self.worker.is_alive():
            return
        if not self.jobs:
            messagebox.showinfo("没有任务", "请先添加要转码的文件。")
            return
        if not self.ff:
            messagebox.showerror("缺少 ffmpeg", "没有找到 ffmpeg，无法转码。")
            return
        outdir = self.var_outdir.get().strip()
        if outdir and not os.path.isdir(outdir):
            try:
                os.makedirs(outdir, exist_ok=True)
            except Exception as exc:
                messagebox.showerror("输出目录不可用", str(exc))
                return
        opts = self.collect_options()
        self.btn_start.configure(state="disabled")
        self.btn_cancel.configure(state="normal")
        self.progress.configure(value=0)
        self.log_line("=" * 70)
        self.worker = Transcoder(list(self.jobs), opts, self.ff, self.ffprobe, self.encoders, self.queue)
        self.worker.start()

    def cancel(self):
        if self.worker and self.worker.is_alive():
            self.worker.cancel()
            self.log_line("已请求取消，等待当前进程退出…")
            self.btn_cancel.configure(state="disabled")

    # ---------- 日志与队列 ----------
    def log_line(self, text):
        self.log.insert("end", "[%s] %s\n" % (time.strftime("%H:%M:%S"), text))
        self.log.see("end")

    def _drain(self):
        try:
            while True:
                msg = self.queue.get_nowait()
                kind = msg[0]
                if kind == "log":
                    self.log_line(msg[1])
                elif kind == "progress":
                    _, idx, pct = msg
                    self.progress.configure(value=pct)
                    self.lbl_status.configure(text="第 %d 个 %.1f%%" % (idx, pct))
                elif kind == "speed":
                    self.lbl_status.configure(text=self.lbl_status.cget("text").split(" ")[0] +
                                                   " " + self.lbl_status.cget("text").split(" ")[1] +
                                                   "  速度 " + msg[1])
                elif kind == "job_start":
                    _, idx, total, job = msg
                    self.log_line("开始 %d/%d：%s" % (idx, total, os.path.basename(job["path"])))
                elif kind == "job_end":
                    _, idx, ok, info = msg
                    self.log_line("完成 %d：%s" % (idx, "成功" if ok else "失败 - " + str(info)))
                elif kind == "done":
                    _, ok, fail, stopped = msg
                    self.progress.configure(value=100 if not stopped else self.progress["value"])
                    self.lbl_status.configure(text="完成 %d 成功 / %d 失败" % (ok, fail))
                    self.btn_start.configure(state="normal")
                    self.btn_cancel.configure(state="disabled")
                    self.log_line("全部结束：成功 %d，失败 %d%s" % (ok, fail, "（已取消）" if stopped else ""))
                    self._save_config()
        except queue.Empty:
            pass
        self.root.after(120, self._drain)

    # ---------- 配置 ----------
    def _load_config(self):
        try:
            cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception:
            return
        for key, var in (("preset", self.var_preset), ("hw", self.var_hw), ("scale", self.var_scale),
                         ("fps", self.var_fps), ("audio", self.var_audio), ("outdir", self.var_outdir),
                         ("suffix", self.var_suffix), ("extra", self.var_extra)):
            if key in cfg and cfg[key] is not None:
                var.set(cfg[key])
        if "quality" in cfg:
            try:
                self.var_quality.set(int(cfg["quality"]))
            except Exception:
                pass
        self._sync_preset()
        self._sync_quality()

    def _save_config(self):
        cfg = {
            "preset": self.var_preset.get(), "hw": self.var_hw.get(),
            "quality": int(float(self.var_quality.get())), "scale": self.var_scale.get(),
            "fps": self.var_fps.get(), "audio": self.var_audio.get(),
            "outdir": self.var_outdir.get(), "suffix": self.var_suffix.get(),
            "extra": self.var_extra.get(),
        }
        try:
            CONFIG_PATH.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    def _on_close(self):
        if self.worker and self.worker.is_alive():
            if not messagebox.askyesno("正在转码", "还有任务在跑，确定退出？"):
                return
            self.worker.cancel()
        self._save_config()
        self.root.destroy()


# ---------------------------------------------------------------- 自检


def selftest():
    print("== FFmpeg 转码器自检 ==")
    ff = find_tool("ffmpeg")
    fp = find_tool("ffprobe")
    print("ffmpeg : %s" % ff)
    print("ffprobe: %s" % fp)
    if not ff or not fp:
        print("SELFTEST FAIL: 找不到 ffmpeg/ffprobe")
        return 1

    r = run_quiet([ff, "-version"])
    print("版本   :", (r.stdout or "").splitlines()[0][:70])

    encs = available_encoders(ff)
    for need in ("libx264", "aac", "libmp3lame"):
        if need not in encs:
            print("SELFTEST FAIL: 缺少编码器 %s" % need)
            return 1
    print("编码器 : libx264=%s libx265=%s vp9=%s nvenc=%s"
          % ("libx264" in encs, "libx265" in encs, "libvpx-vp9" in encs, "h264_nvenc" in encs))

    tmp = tempfile.mkdtemp(prefix="ffmpeg_gui_test_")
    src = os.path.join(tmp, "src.mp4")
    print("\n[1] 生成 1 秒测试视频")
    gen = subprocess.run(
        [ff, "-hide_banner", "-y",
         "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25:duration=1",
         "-f", "lavfi", "-i", "sine=frequency=440:duration=1",
         "-c:v", "libx264", "-preset", "ultrafast", "-c:a", "aac", "-shortest", src],
        capture_output=True, text=True, creationflags=CREATE_NO_WINDOW)
    if gen.returncode != 0 or not os.path.exists(src):
        print("SELFTEST FAIL: 生成测试视频失败\n", (gen.stderr or "")[-400:])
        return 1
    print("     生成成功 %d 字节" % os.path.getsize(src))

    dur = probe_duration(fp, src)
    job = {"path": src, "duration": dur}
    opts = {"preset": PRESETS[0]["name"], "hw": "auto", "quality": 28, "scale": "480p",
            "fps": "保持原样", "audio": "AAC 128k", "outdir": tmp, "suffix": "_t",
            "trim_start": None, "trim_len": None, "extra": ""}

    print("\n[2] H.264 转码（480p / CRF 28）")
    args, out = build_command(ff, job, opts, encs)
    print("     命令:", " ".join(args[-8:]))
    p = subprocess.run(args, capture_output=True, text=True, creationflags=CREATE_NO_WINDOW)
    if p.returncode != 0 or not os.path.exists(out):
        print("SELFTEST FAIL: 转码失败\n", (p.stderr or "")[-400:])
        return 1
    odur = probe_duration(fp, out)
    print("     输出 %s（%d 字节，时长 %.2fs）" % (os.path.basename(out), os.path.getsize(out), odur))
    if odur <= 0:
        print("SELFTEST FAIL: 输出文件无法被 ffprobe 读取")
        return 1

    print("\n[3] 提取 MP3")
    o2 = dict(opts)
    o2["preset"] = "音频 · MP3"
    args2, out2 = build_command(ff, job, o2, encs)
    p2 = subprocess.run(args2, capture_output=True, text=True, creationflags=CREATE_NO_WINDOW)
    if p2.returncode != 0 or not os.path.exists(out2) or os.path.getsize(out2) == 0:
        print("SELFTEST FAIL: 音频提取失败\n", (p2.stderr or "")[-400:])
        return 1
    print("     输出 %s（%d 字节）" % (os.path.basename(out2), os.path.getsize(out2)))

    print("\n[4] 命令拼装校验")
    o3 = dict(opts)
    o3.update({"scale": "720p", "fps": "30", "audio": "移除音频"})
    a3, _ = build_command(ff, job, o3, encs)
    joined = " ".join(a3)
    checks = [("scale=-2:720" in joined, "缩放参数"),
              ("-r 30" in joined, "帧率参数"),
              ("-an" in joined, "静音参数"),
              ("-crf 28" in joined, "CRF 参数")]
    for ok, name in checks:
        print("     %s %s" % ("OK  " if ok else "FAIL", name))
    if not all(ok for ok, _ in checks):
        print("SELFTEST FAIL: 参数拼装不完整")
        return 1

    print("\nSELFTEST PASS")
    return 0


def main():
    if "--selftest" in sys.argv[1:]:
        sys.exit(selftest())
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()