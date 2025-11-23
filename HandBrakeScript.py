#!/usr/bin/env python3
"""
HandBrakeScript.py

Simple script API to HandBrakeCLI to convert videos. Because HandBrake may not
apply robust HDR->SDR tone-mapping on all builds, this script offers two modes:

1) Direct HandBrake mode: run HandBrakeCLI to transcode input -> output.
2) FFmpeg tonemap + HandBrake mode: run ffmpeg tone-mapping first, then hand
   the result to HandBrake for encoding (useful if HandBrake lacks tonemap filters).

The script detects HandBrakeCLI and ffmpeg on PATH. If HandBrakeCLI is missing
you can still use ffmpeg-only mode by passing --use-ffmpeg-tonemap and
--skip-handbrake.

This is a small, conservative wrapper — it doesn't attempt to invent
HandBrake-only HDR->SDR flags that might not exist on every build. Instead
it provides a reproducible workflow.
"""
from pathlib import Path
import argparse
import shutil
import subprocess
import sys
import tempfile
import threading
import queue
import os
import time
import re
try:
    import tkinter as tk
    from tkinter import ttk, filedialog, scrolledtext
except Exception:
    tk = None


def check_exe(names):
    """Return path to first executable found from names or None."""
    for n in names:
        p = shutil.which(n)
        if p:
            return p
    return None


def ffmpeg_tonemap(src: Path, dst: Path, crf: int = 18, codec: str = "libx264", logger=None, stop_event=None, progress_callback=None):
    """Run ffmpeg tone-mapping filter to convert HDR -> SDR into dst file.

    This uses zscale + tonemap + zscale + format=yuv420p like the other script.
    Requires ffmpeg with zscale/tonemap filters.
    """
    filt = (
        "zscale=transfer=smpte2084:t=linear,"
        "tonemap=tonemap=reinhard:desat=0,"
        "zscale=transfer=bt709,format=yuv420p"
    )
    # Probe duration if we can so we can report percent progress
    duration = None
    try:
        ffprobe = shutil.which("ffprobe") or shutil.which("ffprobe.exe")
        if ffprobe:
            p = subprocess.run([ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "default=noprint_wrappers=1:nokey=1", str(src)], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            if p.returncode == 0:
                try:
                    duration = float(p.stdout.strip())
                except Exception:
                    duration = None
    except Exception:
        duration = None

    # Use -progress pipe:1 to get periodic progress info
    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "error",
        "-i",
        str(src),
        "-vf",
        filt,
        "-c:v",
        codec,
        "-crf",
        str(crf),
        "-c:a",
        "copy",
        "-progress",
        "pipe:1",
        "-nostats",
        str(dst),
    ]

    # Do not log ffmpeg command or its verbose output to the GUI logger;
    # the GUI only shows per-file start/skip/done messages. Progress is
    # reported via progress_callback.

    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    out_buf = ""
    try:
        while True:
            if stop_event and stop_event.is_set():
                proc.terminate()
                raise RuntimeError("ffmpeg tonemap cancelled")
            line = proc.stdout.readline()
            if line == "":
                if proc.poll() is not None:
                    break
                time.sleep(0.05)
                continue
            line = line.strip()
            out_buf += line + "\n"
            # ffmpeg -progress outputs key=value pairs, look for out_time_ms or out_time
            if line.startswith("out_time_ms=") and duration:
                try:
                    out_ms = float(line.split("=", 1)[1])
                    pct = (out_ms / 1000.0) / duration * 100.0
                    if progress_callback:
                        progress_callback(min(100.0, max(0.0, pct)))
                except Exception:
                    pass
            elif line.startswith("out_time=") and duration:
                try:
                    # out_time format HH:MM:SS.micro
                    t = line.split("=", 1)[1]
                    h, m, s = t.split(":")
                    sec = float(h) * 3600.0 + float(m) * 60.0 + float(s)
                    pct = sec / duration * 100.0
                    if progress_callback:
                        progress_callback(min(100.0, max(0.0, pct)))
                except Exception:
                    pass

        rc = proc.wait()
        if rc != 0:
            stderr = proc.stderr.read() if proc.stderr else ""
            raise RuntimeError(f"ffmpeg tonemap failed with exit code {rc}: {stderr}")
    finally:
        try:
            if proc.stdout:
                proc.stdout.close()
        except Exception:
            pass


def choose_ffmpeg_codec(ffmpeg_path: str, prefer_gpu: bool, encoder: str):
    """Return an ffmpeg codec name. If prefer_gpu True, try to pick a hardware encoder supported by ffmpeg.

    encoder is 'x264' or 'x265' (HandBrake-style); maps to h264/hevc encoders.
    """
    if not ffmpeg_path:
        return "libx264" if encoder == "x264" else "libx265"
    try:
        p = subprocess.run([ffmpeg_path, "-hide_banner", "-encoders"], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        out = (p.stdout or "") + (p.stderr or "")
        # Prefer NVENC, then QSV, then AMF
        if prefer_gpu:
            if encoder == "x264":
                if "h264_nvenc" in out:
                    return "h264_nvenc"
                if "h264_qsv" in out:
                    return "h264_qsv"
                if "h264_amf" in out:
                    return "h264_amf"
            else:
                # x265 -> hevc
                if "hevc_nvenc" in out:
                    return "hevc_nvenc"
                if "hevc_qsv" in out:
                    return "hevc_qsv"
                if "hevc_amf" in out:
                    return "hevc_amf"
    except Exception:
        pass
    return "libx264" if encoder == "x264" else "libx265"


def handbrake_encode(handbrake_cli: str, src: Path, dst: Path, encoder: str = "x264", quality: float = 0.0, preset: str = None, logger=None, progress_callback=None, stop_event=None):
    """Run HandBrakeCLI to encode src -> dst.

    encoder: "x264" or "x265" (HandBrake names). quality: HandBrake -q value.
    """
    cmd = [handbrake_cli, "-i", str(src), "-o", str(dst), "-e", encoder, "-q", str(quality), "-a", "1", "-E", "copy"]
    if preset:
        # HandBrakeCLI supports --preset-import-file and -Z for named presets; keep optional minimal.
        cmd += ["-Z", preset]

    # Do not forward HandBrakeCLI stdout to the GUI logger; only use it
    # to extract progress percentages. The GUI logs per-file start/skip/done.
    # Run and parse output for progress percentages
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        while True:
            if stop_event and stop_event.is_set():
                proc.terminate()
                raise RuntimeError("HandBrakeCLI cancelled")
            line = proc.stdout.readline()
            if line == "":
                if proc.poll() is not None:
                    break
                time.sleep(0.05)
                continue
            line = line.strip()
            # attempt to find a percent value in the output
            m = re.search(r"(\d{1,3}(?:\.\d+)?)\s?%", line)
            if m and progress_callback:
                try:
                    pct = float(m.group(1))
                    progress_callback(min(100.0, max(0.0, pct)))
                except Exception:
                    pass
            # do not emit each HandBrakeCLI output line to logger
        rc = proc.wait()
        if rc != 0:
            raise RuntimeError(f"HandBrakeCLI failed with exit code {rc}")
    finally:
        try:
            if proc.stdout:
                proc.stdout.close()
        except Exception:
            pass


def convert_with_handbrake(path: Path, outdir: Path = None, use_ffmpeg_tonemap: bool = False, skip_handbrake: bool = False, encoder: str = "x264", quality: float = 0.0, overwrite: bool = False, logger=None, stop_event: threading.Event = None, progress_callback=None, prefer_gpu: bool = False):
    hb = check_exe(["HandBrakeCLI", "HandBrakeCLI.exe", "handbrake-cli"]) if not skip_handbrake else None
    # Always probe for ffmpeg since we may need it for tonemapping or fallback
    ff = check_exe(["ffmpeg", "ffmpeg.exe"])

    if not path.exists():
        raise FileNotFoundError(path)

    outdir = outdir or path.parent
    outdir.mkdir(parents=True, exist_ok=True)

    tmp_dir = None
    temp_input = path

    try:
        # Choose ffmpeg codec (GPU vs CPU) for any ffmpeg encoding steps
        codec_choice = choose_ffmpeg_codec(ff, prefer_gpu, encoder)

        if use_ffmpeg_tonemap:
            if not ff:
                raise RuntimeError("ffmpeg not found on PATH; required for --use-ffmpeg-tonemap")
            tmp_dir = Path(tempfile.mkdtemp(prefix="hb_tonemap_"))
            temp_output = tmp_dir / (path.stem + "_tonemapped.mp4")
            ffmpeg_tonemap(path, temp_output, crf=18, codec=codec_choice, logger=logger, stop_event=stop_event, progress_callback=progress_callback)
            temp_input = temp_output

        out_file = outdir / (path.stem + "_HB.mp4")
        if out_file.exists() and not overwrite:
            if logger:
                logger(f"Skipping existing output {out_file} (use --overwrite to replace)")
            else:
                print(f"Skipping existing output {out_file} (use --overwrite to replace)")
            return out_file

        if stop_event and stop_event.is_set():
            if logger:
                logger("Conversion cancelled before starting HandBrake/ffmpeg")
            return None

        if hb and not skip_handbrake:
            handbrake_encode(hb, temp_input, out_file, encoder=encoder, quality=quality, logger=logger, progress_callback=progress_callback, stop_event=stop_event)
        elif not hb and not skip_handbrake:
            if logger:
                logger("HandBrakeCLI not found; falling back to ffmpeg-only (already tonemapped if requested)")
            else:
                print("HandBrakeCLI not found; falling back to ffmpeg-only (already tonemapped if requested)")
            if not ff:
                raise RuntimeError("ffmpeg not found on PATH; install ffmpeg or pass --skip-handbrake with a pre-tonemapped file")
            if temp_input == path:
                # No tonemap done; do a direct ffmpeg copy/encode.
                ffmpeg_tonemap(path, out_file, crf=18, codec=codec_choice, logger=logger, stop_event=stop_event, progress_callback=progress_callback)
            else:
                # temp_input already created by ffmpeg_tonemap; move to out_file
                if not temp_input.exists():
                    raise FileNotFoundError(f"Expected intermediate file not found: {temp_input}")
                shutil.move(str(temp_input), str(out_file))
        else:
            # skip_handbrake true: just ensure tonemap step happened or copy
            if temp_input != path:
                if not temp_input.exists():
                    raise FileNotFoundError(f"Expected intermediate file not found: {temp_input}")
                shutil.move(str(temp_input), str(out_file))
            else:
                # direct copy/re-encode with ffmpeg
                ffmpeg_tonemap(path, out_file, crf=18, codec=codec_choice, logger=logger, stop_event=stop_event, progress_callback=progress_callback)

        if logger:
            logger(f"Output written: {out_file}")
        else:
            print("Output written:", out_file)
        return out_file
    finally:
        if tmp_dir:
            try:
                # remove temporary dir
                import shutil as _sh

                _sh.rmtree(tmp_dir)
            except Exception:
                pass


def find_videos_in_dir(directory: Path):
    exts = {".mov", ".mp4", ".m4v", ".mkv"}
    for p in directory.iterdir():
        if p.is_file() and p.suffix.lower() in exts:
            yield p


def _make_queue_logger(q: "queue.Queue[str]"):
    def _log(msg: str):
        try:
            q.put_nowait(str(msg))
        except Exception:
            pass

    return _log


def launch_gui():
    if tk is None:
        print("Tkinter not available in this Python environment; GUI cannot be launched.")
        return

    class App(tk.Tk):
        def __init__(self):
            super().__init__()
            self.title("HDR->SDR Video Converter")
            self.geometry("800x520")

            frm = ttk.Frame(self, padding=10)
            frm.pack(fill=tk.BOTH, expand=True)

            # Input folder
            inp_lbl = ttk.Label(frm, text="Input folder:")
            inp_lbl.grid(row=0, column=0, sticky=tk.W)
            self.input_var = tk.StringVar(value=str(Path.cwd() / "input"))
            inp_entry = ttk.Entry(frm, textvariable=self.input_var, width=60)
            inp_entry.grid(row=0, column=1, sticky=tk.W)
            inp_btn = ttk.Button(frm, text="Browse...", command=self.browse_input)
            inp_btn.grid(row=0, column=2, sticky=tk.W)
            inp_open = ttk.Button(frm, text="Open", command=self.open_input)
            inp_open.grid(row=0, column=3, sticky=tk.W)

            # Output folder
            out_lbl = ttk.Label(frm, text="Output folder:")
            out_lbl.grid(row=1, column=0, sticky=tk.W)
            self.output_var = tk.StringVar(value=str(Path.cwd() / "output"))
            out_entry = ttk.Entry(frm, textvariable=self.output_var, width=60)
            out_entry.grid(row=1, column=1, sticky=tk.W)
            out_btn = ttk.Button(frm, text="Browse...", command=self.browse_output)
            out_btn.grid(row=1, column=2, sticky=tk.W)
            out_open = ttk.Button(frm, text="Open", command=self.open_output)
            out_open.grid(row=1, column=3, sticky=tk.W)

            # Options
            self.use_tonemap = tk.BooleanVar(value=True)
            tk.Checkbutton(frm, text="Use ffmpeg tonemap", variable=self.use_tonemap).grid(row=2, column=1, sticky=tk.W)
            self.skip_handbrake = tk.BooleanVar(value=False)
            tk.Checkbutton(frm, text="Skip HandBrake (ffmpeg-only)", variable=self.skip_handbrake).grid(row=2, column=2, sticky=tk.W)
            # Overwrite existing outputs
            self.overwrite_var = tk.BooleanVar(value=False)
            tk.Checkbutton(frm, text="Overwrite outputs", variable=self.overwrite_var).grid(row=2, column=3, sticky=tk.W)
            # Prefer GPU encoding when available
            self.prefer_gpu_var = tk.BooleanVar(value=False)
            tk.Checkbutton(frm, text="Prefer GPU", variable=self.prefer_gpu_var).grid(row=2, column=4, sticky=tk.W)

            # Encoder and quality
            enc_lbl = ttk.Label(frm, text="Encoder:")
            enc_lbl.grid(row=3, column=0, sticky=tk.W)
            self.encoder_var = tk.StringVar(value="x264")
            enc_combo = ttk.Combobox(frm, textvariable=self.encoder_var, values=("x264", "x265"), width=8)
            enc_combo.grid(row=3, column=1, sticky=tk.W)
            qual_lbl = ttk.Label(frm, text="Quality (-q):")
            qual_lbl.grid(row=3, column=1, sticky=tk.E)
            self.quality_var = tk.StringVar(value="0.0")
            qual_entry = ttk.Entry(frm, textvariable=self.quality_var, width=6)
            qual_entry.grid(row=3, column=2, sticky=tk.W)

            # Buttons
            btn_frame = ttk.Frame(frm)
            btn_frame.grid(row=4, column=0, columnspan=4, pady=(8, 8), sticky=tk.W)
            self.start_btn = ttk.Button(btn_frame, text="Start", command=self.start)
            self.start_btn.pack(side=tk.LEFT)
            self.stop_btn = ttk.Button(btn_frame, text="Stop", command=self.stop, state=tk.DISABLED)
            self.stop_btn.pack(side=tk.LEFT, padx=(8, 0))

            # Log
            log_lbl = ttk.Label(frm, text="Log:")
            log_lbl.grid(row=5, column=0, sticky=tk.W)
            self.logbox = scrolledtext.ScrolledText(frm, state=tk.DISABLED, height=18)
            self.logbox.grid(row=6, column=0, columnspan=4, sticky=tk.NSEW)
            frm.rowconfigure(6, weight=1)
            frm.columnconfigure(1, weight=1)

            # Status + Progress bar at bottom
            self.status_var = tk.StringVar(value="Idle")
            bottom_frame = ttk.Frame(self)
            bottom_frame.pack(fill=tk.X, side=tk.BOTTOM)
            status_lbl = ttk.Label(bottom_frame, textvariable=self.status_var, relief=tk.SUNKEN, anchor=tk.W)
            status_lbl.pack(fill=tk.X, side=tk.LEFT, expand=True)
            self.progress_var = tk.DoubleVar(value=0.0)
            self.progressbar = ttk.Progressbar(bottom_frame, orient=tk.HORIZONTAL, mode='determinate', maximum=100.0, variable=self.progress_var, length=220)
            self.progressbar.pack(side=tk.RIGHT, padx=6, pady=4)

            # Internal
            self._queue = queue.Queue()
            self._thread = None
            self._stop_event = threading.Event()
            self.after(200, self._poll_queue)

        def browse_input(self):
            d = filedialog.askdirectory(initialdir=self.input_var.get() or str(Path.cwd()))
            if d:
                self.input_var.set(d)

        def browse_output(self):
            d = filedialog.askdirectory(initialdir=self.output_var.get() or str(Path.cwd()))
            if d:
                self.output_var.set(d)

        def open_input(self):
            p = self.input_var.get()
            if not p:
                return
            try:
                os.startfile(p)
            except Exception:
                try:
                    subprocess.Popen(["explorer", p])
                except Exception:
                    self._queue.put(f"Unable to open folder: {p}")

        def open_output(self):
            p = self.output_var.get()
            if not p:
                return
            try:
                os.startfile(p)
            except Exception:
                try:
                    subprocess.Popen(["explorer", p])
                except Exception:
                    self._queue.put(f"Unable to open folder: {p}")

        def _log(self, msg: str):
            self._queue.put(str(msg))

        def _poll_queue(self):
            try:
                while True:
                    msg = self._queue.get_nowait()
                    # special progress messages: "__PROG__:value"
                    if isinstance(msg, str) and msg.startswith("__PROG__:"):
                        try:
                            val = float(msg.split(":", 1)[1])
                            self.progress_var.set(val)
                        except Exception:
                            pass
                    else:
                        self.logbox.configure(state=tk.NORMAL)
                        self.logbox.insert(tk.END, str(msg) + "\n")
                        self.logbox.see(tk.END)
                        self.logbox.configure(state=tk.DISABLED)
            except Exception:
                pass
            self.after(200, self._poll_queue)

        def start(self):
            inp = Path(self.input_var.get())
            out = Path(self.output_var.get())
            if not inp.exists() or not inp.is_dir():
                self._log(f"Input folder not found: {inp}")
                return
            out.mkdir(parents=True, exist_ok=True)

            self.start_btn.config(state=tk.DISABLED)
            self.stop_btn.config(state=tk.NORMAL)
            self.status_var.set("Running")
            self._stop_event.clear()

            def worker():
                logger = _make_queue_logger(self._queue)
                try:
                    inputs = list(find_videos_in_dir(inp))
                    if not inputs:
                        logger("No supported video files found in the input folder.")
                        return
                    total = len(inputs)
                    for idx, f in enumerate(inputs):
                        if self._stop_event.is_set():
                            logger("Processing cancelled by user.")
                            break
                        logger(f"Starting conversion: {f}")
                        try:
                            # progress callback converts file-local percent -> overall percent
                            def _pc(pct, _idx=idx, _total=total):
                                try:
                                    overall = ((_idx + (pct / 100.0)) / _total) * 100.0
                                    self._queue.put(f"__PROG__:{overall}")
                                except Exception:
                                    pass

                            convert_with_handbrake(
                                f,
                                out,
                                use_ffmpeg_tonemap=self.use_tonemap.get(),
                                skip_handbrake=self.skip_handbrake.get(),
                                encoder=self.encoder_var.get(),
                                quality=float(self.quality_var.get()),
                                overwrite=self.overwrite_var.get(),
                                logger=logger,
                                stop_event=self._stop_event,
                                prefer_gpu=self.prefer_gpu_var.get(),
                                progress_callback=_pc,
                            )
                        except Exception as e:
                            logger(f"Error converting {f}: {e}")
                        # ensure per-file completion registers
                        try:
                            percent = min(100.0, max(0.0, ((idx + 1) / total) * 100.0))
                            self._queue.put(f"__PROG__:{percent}")
                        except Exception:
                            pass
                finally:
                    logger("Done")
                    # ensure progress shows 100% when finished
                    try:
                        self._queue.put("__PROG__:100.0")
                    except Exception:
                        pass
                    self.after(0, self._on_done)

            self._thread = threading.Thread(target=worker, daemon=True)
            self._thread.start()

        def stop(self):
            self._stop_event.set()
            self.status_var.set("Cancelling...")

        def _on_done(self):
            self.start_btn.config(state=tk.NORMAL)
            self.stop_btn.config(state=tk.DISABLED)
            self.status_var.set("Idle")

    app = App()
    app.mainloop()


def main(argv=None):
    parser = argparse.ArgumentParser(description="Simple HandBrake wrapper to convert video (optionally ffmpeg tonemap HDR->SDR first).")
    parser.add_argument("path", nargs='?', default=None, help="Input file or directory. If omitted, uses ./input folder.")
    parser.add_argument("-o", "--outdir", help="Output directory")
    parser.add_argument("--use-ffmpeg-tonemap", action="store_true", help="Run ffmpeg tonemap before HandBrake to ensure HDR->SDR tone-mapping")
    parser.add_argument("--skip-handbrake", action="store_true", help="Do not call HandBrake; useful to only run ffmpeg tonemap or when HandBrake is not installed")
    parser.add_argument("--encoder", choices=("x264", "x265"), default="x264", help="HandBrake encoder name")
    parser.add_argument("-q", "--quality", type=float, default=0.0, help="HandBrake quality value (-q). Lower is higher quality")
    parser.add_argument("--prefer-gpu", action="store_true", help="Prefer GPU encoding (nvenc/qsv/amf) when available")
    parser.add_argument("--overwrite", action="store_true")

    args = parser.parse_args(argv)

    # Default folders when path not provided
    cwd = Path.cwd()
    default_input = cwd / "input"
    default_output = cwd / "output"

    if args.path is None:
        p = default_input
        # create input dir if missing so users can drop files in
        p.mkdir(parents=True, exist_ok=True)
        # default outdir unless explicitly passed
        outdir = Path(args.outdir) if args.outdir else default_output
        if outdir and not outdir.exists():
            outdir.mkdir(parents=True, exist_ok=True)
    else:
        p = Path(args.path)
        outdir = Path(args.outdir) if args.outdir else None

    if p.is_file():
        inputs = [p]
    elif p.is_dir():
        inputs = list(find_videos_in_dir(p))
    else:
        print("Input path not found:", p)
        sys.exit(2)

    if not inputs:
        print("No supported video files found in the path.")
        sys.exit(0)

    for inp in inputs:
        od = outdir or inp.parent
        try:
            convert_with_handbrake(inp, od, use_ffmpeg_tonemap=args.use_ffmpeg_tonemap, skip_handbrake=args.skip_handbrake, encoder=args.encoder, quality=args.quality, overwrite=args.overwrite, prefer_gpu=args.prefer_gpu)
        except Exception as e:
            print("Error converting", inp, "->", e)


if __name__ == "__main__":
    # Launch GUI by default if no CLI args provided and tkinter is available,
    # or when --gui flag is passed. Otherwise run CLI mode.
    if (len(sys.argv) == 1 or "--gui" in sys.argv) and tk is not None:
        launch_gui()
    else:
        main()
