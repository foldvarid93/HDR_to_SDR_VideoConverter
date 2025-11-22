# VideoConverter

Utilities to convert iPhone HDR-recorded videos to SDR to avoid oversaturation.

Two scripts are included:

- `VideoConverter.py` — a direct ffmpeg-based HDR->SDR tone-mapping wrapper.
- `HandBrakeScript.py` — a lightweight HandBrakeCLI wrapper which can optionally
   run an ffmpeg tonemap step first and then call HandBrake to encode.

Requirements
- ffmpeg available on PATH (https://ffmpeg.org) if you want to use tone-mapping or ffmpeg-only fallback.
- HandBrakeCLI on PATH to use HandBrake mode (optional).
- Python 3.7+

HandBrakeScript.py (recommended workflow)

By default `HandBrakeScript.py` uses the current workspace `input` and `output`
folders when no path is provided. Create `input` and drop videos there, then run
the script to produce SDR outputs in `output`.

Default run (process files placed in ./input -> ./output):

```powershell
python .\HandBrakeScript.py
```

Example: run ffmpeg tonemap first, then HandBrake encode:

```powershell
python .\HandBrakeScript.py --use-ffmpeg-tonemap
```

Example: skip HandBrake and do ffmpeg-only tonemap/encode:

```powershell
python .\HandBrakeScript.py --skip-handbrake --use-ffmpeg-tonemap
```

Custom input/output paths:

```powershell
python .\HandBrakeScript.py "C:\\path\\to\\videos" -o "C:\\path\\to\\out"
```

Available flags (HandBrakeScript.py)
- `--use-ffmpeg-tonemap`: run ffmpeg tone-mapping (zscale+tonemap) before HandBrake.
- `--skip-handbrake`: do not call HandBrake; useful if you only want the ffmpeg stage or HandBrake is not installed.
- `--encoder`: `x264` or `x265` (HandBrake encoder), default `x264`.
- `-q`, `--quality`: HandBrake quality value (lower = better), default 20.0.
- `--overwrite`: overwrite existing outputs.

Notes
- Make sure your ffmpeg build includes `zscale` and `tonemap` filters for best results. If those filters are missing, tone-mapping won't run.
- If HandBrakeCLI is missing the script will fall back to ffmpeg-only mode when possible; if both are missing the script will exit with a clear error.
- `VideoConverter.py` is provided for a direct ffmpeg-only workflow (single-file or directory) if you prefer not to use HandBrake.

Troubleshooting
- Verify ffmpeg is on PATH:

```powershell
ffmpeg -version
ffmpeg -filters | Select-String tonemap
ffmpeg -filters | Select-String zscale
```

- Verify HandBrakeCLI is on PATH:

```powershell
HandBrakeCLI --version
```

