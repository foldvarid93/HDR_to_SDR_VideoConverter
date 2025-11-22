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


def check_exe(names):
    """Return path to first executable found from names or None."""
    for n in names:
        p = shutil.which(n)
        if p:
            return p
    return None


def ffmpeg_tonemap(src: Path, dst: Path, crf: int = 18, codec: str = "libx264"):
    """Run ffmpeg tone-mapping filter to convert HDR -> SDR into dst file.

    This uses zscale + tonemap + zscale + format=yuv420p like the other script.
    Requires ffmpeg with zscale/tonemap filters.
    """
    filt = (
        "zscale=transfer=smpte2084:t=linear,"
        "tonemap=tonemap=reinhard:desat=0,"
        "zscale=transfer=bt709,format=yuv420p"
    )
    cmd = [
        "ffmpeg",
        "-y",
        "-hide_banner",
        "-loglevel",
        "info",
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
        str(dst),
    ]
    print("Running ffmpeg tonemap:", " ".join(cmd))
    proc = subprocess.run(cmd)
    if proc.returncode != 0:
        raise RuntimeError(f"ffmpeg tonemap failed with exit code {proc.returncode}")


def handbrake_encode(handbrake_cli: str, src: Path, dst: Path, encoder: str = "x264", quality: float = 20.0, preset: str = None):
    """Run HandBrakeCLI to encode src -> dst.

    encoder: "x264" or "x265" (HandBrake names). quality: HandBrake -q value.
    """
    cmd = [handbrake_cli, "-i", str(src), "-o", str(dst), "-e", encoder, "-q", str(quality), "-a", "1", "-E", "copy"]
    if preset:
        # HandBrakeCLI supports --preset-import-file and -Z for named presets; keep optional minimal.
        cmd += ["-Z", preset]

    print("Running HandBrakeCLI:", " ".join(cmd))
    proc = subprocess.run(cmd)
    if proc.returncode != 0:
        raise RuntimeError(f"HandBrakeCLI failed with exit code {proc.returncode}")


def convert_with_handbrake(path: Path, outdir: Path = None, use_ffmpeg_tonemap: bool = False, skip_handbrake: bool = False, encoder: str = "x264", quality: float = 20.0, overwrite: bool = False):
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
        if use_ffmpeg_tonemap:
            if not ff:
                raise RuntimeError("ffmpeg not found on PATH; required for --use-ffmpeg-tonemap")
            tmp_dir = Path(tempfile.mkdtemp(prefix="hb_tonemap_"))
            temp_output = tmp_dir / (path.stem + "_tonemapped.mp4")
            ffmpeg_tonemap(path, temp_output, crf=18, codec="libx264")
            temp_input = temp_output

        out_file = outdir / (path.stem + "_HB.mp4")
        if out_file.exists() and not overwrite:
            print(f"Skipping existing output {out_file} (use --overwrite to replace)")
            return out_file

        if hb and not skip_handbrake:
            handbrake_encode(hb, temp_input, out_file, encoder=encoder, quality=quality)
        elif not hb and not skip_handbrake:
            print("HandBrakeCLI not found; falling back to ffmpeg-only (already tonemapped if requested)")
            if not ff:
                raise RuntimeError("ffmpeg not found on PATH; install ffmpeg or pass --skip-handbrake with a pre-tonemapped file")
            if temp_input == path:
                # No tonemap done; do a direct ffmpeg copy/encode.
                ffmpeg_tonemap(path, out_file, crf=18, codec="libx264")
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
                ffmpeg_tonemap(path, out_file, crf=18, codec="libx264")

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


def main(argv=None):
    parser = argparse.ArgumentParser(description="Simple HandBrake wrapper to convert video (optionally ffmpeg tonemap HDR->SDR first).")
    parser.add_argument("path", nargs='?', default=None, help="Input file or directory. If omitted, uses ./input folder.")
    parser.add_argument("-o", "--outdir", help="Output directory")
    parser.add_argument("--use-ffmpeg-tonemap", action="store_true", help="Run ffmpeg tonemap before HandBrake to ensure HDR->SDR tone-mapping")
    parser.add_argument("--skip-handbrake", action="store_true", help="Do not call HandBrake; useful to only run ffmpeg tonemap or when HandBrake is not installed")
    parser.add_argument("--encoder", choices=("x264", "x265"), default="x264", help="HandBrake encoder name")
    parser.add_argument("-q", "--quality", type=float, default=20.0, help="HandBrake quality value (-q). Lower is higher quality")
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
            convert_with_handbrake(inp, od, use_ffmpeg_tonemap=args.use_ffmpeg_tonemap, skip_handbrake=args.skip_handbrake, encoder=args.encoder, quality=args.quality, overwrite=args.overwrite)
        except Exception as e:
            print("Error converting", inp, "->", e)


if __name__ == "__main__":
    main()
