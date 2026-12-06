"""Build and run MiniMax H3 Ref2VA with the public Pika H3 Flex LoRA on Apple Silicon.

The pruned Ref2VA checkpoint is quantized locally. Pika's separately licensed adapter uses
the same MLX layout and sampler as the FL2VA port, with its own Ref2VA weights.
"""""
from __future__ import annotations

import fcntl
import hashlib
import json
import math
import os
import re
import shutil
import signal
import subprocess
import threading
import time
import urllib.request
from pathlib import Path

from scripts import fetch_h3_flex


def _hf_urlopen(req, timeout=60):
    """urllib.request.urlopen for a pinned-checksum Hugging Face download, with the China
    mirror rule (scripts/hf_source.py, 5.0.76): the mirror when huggingface.co cannot be
    reached, never a login sent there. Plain urlopen when the helper is missing."""
    import importlib
    import os as _os
    import sys as _sys
    try:
        hs = importlib.import_module("scripts.hf_source")      # inside the panel (one copy)
    except ImportError:
        d = _os.path.dirname(_os.path.abspath(__file__))
        d = d if _os.path.basename(d) == "scripts" else _os.path.join(d, "scripts")
        if d not in _sys.path:
            _sys.path.append(d)                                 # never ahead of the panel's own modules
        try:
            hs = importlib.import_module("hf_source")
        except ImportError:
            return urllib.request.urlopen(req, timeout=timeout)
    return hs.urlopen(req, timeout)

NAME = "References"
MAX_PICTURES = 9
PACK_DIRNAME = "h3-ref2va-q8"
ADAPTER_DIRNAME = "h3-ref2va"
SOURCE_DIRNAME = "h3-ref2va-source"
# 41.4 GB source + ~21 GB pack while the build runs, then the source goes.
DISK_NEED_GB = 66.0
# Source and converted adapter coexist during conversion.
ADAPTER_ONLY_NEED_GB = 5.3
MIN_RAM_GB = 32.0
DOWNLOAD_GB_DEFAULT = 44.2
KEEP_GB_DEFAULT = 23.7
SPEC_KEYS = ("source", "adapter", "adapter_file", "scale", "argv", "steps")
MODES = ("t2v",)

PUBLIC_SPEC = {
    "source": {
        "repo": "DeepBeepMeep/MiniMax-H3",
        "revision": "723c8f701466a72d676b76bc4215b6c2b5ba01e5",
        "file": "MiniMax-H3-Ref2VA-pruned_bf16.safetensors",
        "bytes": 41399442656,
        "sha256": "608055a84a9a4deab203bcd3646c8b7e0a9bcd4c2daf876fefedd2ba69e0758a",
    },
    "adapter": {
        "repo": fetch_h3_flex.SOURCE_REPO,
        "revision": fetch_h3_flex.SOURCE_REVISION,
        "file": "ref2va/adapter.safetensors",
        "bytes": 2767274120,
        "sha256": "eef684ba1258f0cdbbbda6128188ad2688417f2eb17ff875375e74a32b6d61b5",
    },
    "adapter_file": "pika_h3_flex_ref2va_phosphene.safetensors",
    "scale": 1.0,
    "argv": ["--pika-flex"],
    "steps": 7,  # Seven sigma knots, six model evaluations.
    "qkv_permute": False,  # The converter writes QKV in the runner's per-head order.
    "credit": "Pika H3 Flex (Mellis, Inc.) · Powered by MiniMax H3",
    "license": "MiniMax H3 Community License Agreement",
    "gb": KEEP_GB_DEFAULT,
    "download_gb": DOWNLOAD_GB_DEFAULT,
}
ADAPTER_DOWNLOAD = "pika_ref2va_adapter.safetensors.download"
ADAPTER_SIDE_FILES = {
    "ref2va/manifest.json": (1040, "758497d3b316ea1a956a5b460d6c02ef380ecb5bf95f16f29e932d438c3ccff8"),
    "LICENSE": (17604, fetch_h3_flex.SIDE_FILES["LICENSE"]),
    "NOTICE": (397, fetch_h3_flex.SIDE_FILES["NOTICE"]),
}

_lock = threading.Lock()
_state: dict = {"status": "idle", "step": "", "mb": 0, "total_mb": 0, "error": None}


# ---- the pinned public assets ---------------------------------------------------------------------

def spec_ok(spec) -> bool:
    if not isinstance(spec, dict) or not all(spec.get(k) for k in SPEC_KEYS):
        return False
    for part in ("source", "adapter"):
        p = spec.get(part)
        if not isinstance(p, dict) or not all(p.get(k) for k in ("repo", "revision", "file", "sha256", "bytes")):
            return False
    return isinstance(spec.get("argv"), list)


def _url(part: dict) -> str:
    return f"https://huggingface.co/{part['repo']}/resolve/{part['revision']}/{part['file']}"


# ---- where it lives ----------------------------------------------------------------------------

def min_ram_gb(spec) -> float:
    try:
        return max(16.0, float((spec or {}).get("min_ram_gb") or MIN_RAM_GB))
    except (TypeError, ValueError):
        return MIN_RAM_GB


def plan(models_root, spec, free_gb=None, ram_gb=None) -> dict:
    """What Get References will take on THIS Mac, before it starts: the download, what stays, the
    free disk it needs while it builds (less when part of it is already here), and whether the
    Mac's memory and disk are enough. Shown in the Studio next to the button."""
    spec = spec if isinstance(spec, dict) else {}
    download_gb = float(spec.get("download_gb") or DOWNLOAD_GB_DEFAULT)
    keep_gb = float(spec.get("gb") or KEEP_GB_DEFAULT)
    have_gb = 0.0
    built = False
    adapter_have = False
    if models_root is not None and spec_ok(spec):
        root = Path(models_root)
        built = pack_complete(root / PACK_DIRNAME)
        adapter_have = adapter_ok(root / ADAPTER_DIRNAME / str(spec["adapter_file"]), spec)
        try:
            part = (root / ADAPTER_DIRNAME / ADAPTER_DOWNLOAD if built
                    else root / SOURCE_DIRNAME / spec["source"]["file"])
            have_gb = part.stat().st_size / 1e9 if part.is_file() else 0.0
        except OSError:
            have_gb = 0.0
    if built:
        download_gb = 0.0 if adapter_have else spec["adapter"]["bytes"] / 1e9
    need_gb = (0.0 if adapter_have and built
               else max(1.0, (ADAPTER_ONLY_NEED_GB if built else DISK_NEED_GB) - have_gb))
    floor = min_ram_gb(spec)
    return {
        "pack_ready": built, "download_gb": round(download_gb, 1), "keep_gb": round(keep_gb, 1),
        "disk_need_gb": round(need_gb), "have_gb": round(have_gb, 1),
        "free_gb": None if free_gb is None else round(float(free_gb)),
        "disk_ok": free_gb is None or float(free_gb) >= need_gb,
        "min_ram_gb": int(floor), "ram_gb": None if ram_gb is None else round(float(ram_gb)),
        "ram_ok": ram_gb is None or float(ram_gb) + 0.5 >= floor,
    }


def pack_complete(d: Path) -> bool:
    """A built pack: config + quant recipe + every shard its index names + the build receipt."""
    try:
        if not ((d / "config.json").is_file() and (d / "quant_config.json").is_file()
                and (d / ".built_ok").is_file()):
            return False
        index = json.loads((d / "model.safetensors.index.json").read_text("utf-8"))
        shards = set((index.get("weight_map") or {}).values())
        return bool(shards) and all((d / s).is_file() and (d / s).stat().st_size > 0 for s in shards)
    except (OSError, ValueError):
        return False


def adapter_ok(path: Path, spec: dict) -> bool:
    receipt = path.with_suffix(path.suffix + ".ok")
    try:
        doc = json.loads(receipt.read_text("utf-8"))
        return (path.is_file() and str(doc.get("source_sha256")) == str(spec["adapter"]["sha256"])
                and int(doc.get("bytes") or -1) == path.stat().st_size)
    except (OSError, ValueError, TypeError, KeyError):
        return False


def paths(models_root, spec) -> dict:
    """{pack, adapter, files_ok, missing} under the H3 models root."""
    root = Path(models_root) if models_root else None
    if root is None or not spec_ok(spec):
        return {"pack": None, "adapter": None, "files_ok": False,
                "missing": ["the Hailuo H3 pack" if root is None else "the Ref2VA configuration"]}
    pack = root / PACK_DIRNAME
    adapter = root / ADAPTER_DIRNAME / str(spec["adapter_file"])
    missing = []
    if not pack_complete(pack):
        missing.append(f"the reference model (about {spec.get('gb') or 23:g} GB on disk once built)")
    if not adapter_ok(adapter, spec):
        missing.append("its speed adapter")
    return {"pack": pack, "adapter": adapter, "files_ok": not missing, "missing": missing}


# ---- pictures and prompt -----------------------------------------------------------------------

def match_size(w: int, h: int, canvas_w: int, canvas_h: int) -> tuple[int, int]:
    """The size a picture is encoded at: its own shape, the canvas's pixel area, never upscaled,
    on the 32-pixel grid (the sizing the reference adapter was distilled with)."""
    if w <= 0 or h <= 0:
        raise ValueError(f"a reference picture must have a positive size, got {w}x{h}")
    if max(w, h) > 4 * min(w, h):
        raise ValueError(f"a reference picture must be within 1:4 and 4:1, got {w}x{h}")
    s = min(1.0, math.sqrt(canvas_w * canvas_h / float(w * h)))
    return max(32, round(w * s / 32) * 32), max(32, round(h * s / 32) * 32)


def picture_shape_error(path, n: int) -> str:
    """"" when picture n can be sized by match_size, else the plain sentence. Checked by the
    worker before any model loads (review 19 Nov: a very wide picture used to fail minutes in,
    inside the runner, with a ValueError)."""
    try:
        from PIL import Image, ImageOps
        with Image.open(path) as im:
            w, h = ImageOps.exif_transpose(im).size
    except Exception:  # noqa: BLE001 - h3_reference_image_error owns "cannot be read"
        return ""
    if w <= 0 or h <= 0 or max(w, h) > 4 * min(w, h):
        return (f"Picture {n} is too long and thin for References ({w}x{h}). Use a picture no more than "
                "4 times wider than it is tall (or taller than it is wide), or crop it.")
    return ""


CORE_FIELDS = ("integrated_multimodal_description", "overall_soundscape", "non_diegetic_music")


def _fields(text: str) -> dict:
    """The H3 prompt's own sections ({field: body}); {} when the text has none."""
    pat = re.compile(r"(?m)^\s*(" + "|".join(CORE_FIELDS) + r")\s*:\s*")
    hits = list(pat.finditer(text))
    out = {}
    for k, m in enumerate(hits):
        end = hits[k + 1].start() if k + 1 < len(hits) else len(text)
        out[m.group(1)] = text[m.end():end].strip()
    return out


def _first_sentence(text: str) -> str:
    """Up to the first sentence end that is not inside a quoted line of dialogue."""
    quoted = False
    for i, ch in enumerate(text):
        if ch in "\"\u201c\u201d":
            quoted = not quoted
        elif ch in ".!?" and not quoted and (i + 1 == len(text) or text[i + 1].isspace()):
            return text[:i + 1]
    return text


def parse_media(raw) -> dict | None:
    """The editor keeps parked slots too. IDs belong to pictures, not positions."""
    if raw is None or raw == "":
        return None
    data = json.loads(raw) if isinstance(raw, str) else raw
    if not isinstance(data, dict) or data.get("v") != 1:
        raise ValueError("Unknown H3 media recipe.")
    slots, count = data.get("refs"), data.get("count")
    if (not isinstance(slots, list) or type(count) is not int
            or not 0 <= count <= len(slots) <= MAX_PICTURES):
        raise ValueError("Choose 0–9 reference slots.")

    def path(value):
        if not isinstance(value, str) or "\x00" in value or len(value) > 4096:
            raise ValueError("Invalid H3 media path.")
        return value.strip()

    refs, ids = [], set()
    for slot in slots:
        key = slot.get("id") if isinstance(slot, dict) else None
        if type(key) is not int or not 1 <= key <= MAX_PICTURES or key in ids:
            raise ValueError("Each reference needs its own ID from 1 to 9.")
        ids.add(key)
        refs.append({"id": key, "path": path(slot.get("path", ""))})
    video = path(data.get("video", ""))
    try:
        begin, end = float(data.get("in", 0)), float(data.get("out", 0))
    except (TypeError, ValueError, OverflowError):
        raise ValueError("Invalid previs trim points.") from None
    if not (math.isfinite(begin) and math.isfinite(end) and begin >= 0):
        raise ValueError("Invalid previs trim points.")
    if video and not 1.999 <= end - begin <= 15.001:
        raise ValueError("Select 2–15 seconds of previs.")
    media = {"v": 1, "refs": refs, "count": count, "start": path(data.get("start", "")),
             "end": path(data.get("end", "")), "video": video, "in": begin, "out": end}
    clips = data.get("audio", [])
    if not isinstance(clips, list) or len(clips) > 3:
        raise ValueError("Choose up to three dialogue files.")
    ids = set()
    for clip in clips:
        key = clip.get("id") if isinstance(clip, dict) else None
        if type(key) is not int or not 1 <= key <= 3 or key in ids:
            raise ValueError("Each dialogue clip needs its own ID from 1 to 3.")
        ids.add(key)
        src = path(clip.get("path", ""))
        try:
            lo, hi, at = (float(clip[k]) for k in ("in", "out", "at"))
        except (KeyError, TypeError, ValueError, OverflowError):
            raise ValueError(f"@audio{key}: set the trim and placement in seconds.") from None
        if not src or not (0 <= lo < hi <= 86400 and hi - lo >= .0499 and 0 <= at <= 124 / 24):
            raise ValueError(f"@audio{key}: invalid dialogue file or timing.")
        media.setdefault("audio", []).append({"id": key, "path": src, "in": lo, "out": hi, "at": at})
    return media


AUDIO_FORMATS = {".mp3": "mp3", ".wav": "wav", ".m4a": "mov", ".flac": "flac"}


def audio_duration(src, ffprobe):
    fmt = AUDIO_FORMATS.get(Path(src).suffix.lower())
    if not fmt:
        raise ValueError("Choose WAV, MP3, M4A or FLAC.")
    try:
        info = json.loads(subprocess.check_output([
            str(ffprobe), "-v", "error", "-protocol_whitelist", "file,pipe", "-f", fmt,
            "-select_streams", "a:0", "-show_entries", "stream=duration:format=duration",
            "-of", "json", str(src)], timeout=15, stderr=subprocess.DEVNULL))
        duration = float(info["streams"][0].get("duration") or info["format"]["duration"])
        if .05 <= duration <= 86400:
            return duration
    except (OSError, subprocess.SubprocessError, KeyError, IndexError, ValueError):
        pass
    raise ValueError("Choose a readable audio file at least 0.05 seconds long.")


def mix_dialogue(clips, frames, dest, ffmpeg):
    """One held H3 soundtrack. Keep pauses and speed, attenuate only to avoid clipping."""
    import wave
    import numpy as np
    rate = 32000
    mix = np.zeros((round(frames * rate / 24), 2), dtype=np.float32)
    for c in clips:
        duration = c["out"] - c["in"]
        offset = round(c["at"] * rate)
        if offset + round(duration * rate) > len(mix) + 32:
            raise ValueError(f"@audio{c['id']} extends past the clip. Trim it first.")
        try:
            raw = subprocess.check_output([
                str(ffmpeg), "-nostdin", "-v", "error", "-protocol_whitelist", "file,pipe",
                "-f", AUDIO_FORMATS[Path(c["path"]).suffix.lower()], "-ss", str(c["in"]),
                "-i", c["path"], "-t", str(duration), "-map", "0:a:0", "-vn",
                "-ar", str(rate), "-ac", "2", "-f", "f32le", "-"],
                timeout=20, stderr=subprocess.DEVNULL)
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError(f"Cannot decode @audio{c['id']}. Try a PCM WAV.") from exc
        samples = np.frombuffer(raw, dtype="<f4").reshape(-1, 2)
        n = min(len(samples), len(mix)-offset, round(rate*duration))
        if n <= 0 or n/rate < duration-.1 or not np.isfinite(samples).all():
            raise ValueError(f"@audio{c['id']}: check the selected interval.")
        mix[offset:offset+n] += samples[:n]
    mix /= max(1.0, float(np.abs(mix).max()))
    with wave.open(str(dest), "wb") as output:
        output.setparams((2, 2, rate, 0, "NONE", ""))
        output.writeframes(np.rint(mix*32767).astype("<i2").tobytes())


def active_refs(media):
    return [slot for slot in media["refs"][:media["count"]] if slot["path"]]


def resolve_tags(text, media):
    tags = [key for key in ("start", "end") if media[key]]
    tags.extend(f"image{s['id']}" for s in active_refs(media))
    mapping = {tag: f"<Picture {i}>" for i, tag in enumerate(tags, 1)}
    if media["video"]:
        mapping["video1"] = "<Video 1>"
    for c in media.get("audio", []):
        stop = c["at"] + c["out"] - c["in"]
        mapping[f"audio{c['id']}"] = f"the recorded line from {c['at']:.3f} to {stop:.3f} seconds"

    def resolve(match):
        key = match[1].lower()
        if key not in mapping:
            raise ValueError(f"{match[0]} has no active file. Restore the slot or edit the prompt.")
        return mapping[key]

    return re.sub(r"(?<![\w@])@(start|end|image\d+|video\d+|audio\d+)\b", resolve, text, flags=re.I | re.ASCII)


def previs_args(media):
    if media and media["video"]:
        return ["--previs", media["video"], str(media["in"]), str(media["out"])]
    return []


def prompt(user_prompt: str, n: int, media=None) -> str:
    """The reference model's prompt layout (subject_definitions, summary, retention_analysis,
    detailed_description, overall_soundscape, non_diegetic_music) around what the user typed, one
    subject per picture. H3's usual sections carry over: the description becomes the detailed
    description, sound and music stay; a description may name the pictures (<Picture 2>). A prompt
    already in the reference layout (it has subject_definitions) is the user's own and stays."""
    text = (user_prompt or "").strip()
    anchors = sum(bool(media[k]) for k in ("start", "end")) if media else 0
    video = bool(media and media["video"])
    if re.search(r"(?mi)^\s*subject_definitions\s*:", text) or (n < 1 and not video):
        return text
    f = _fields(text)
    detail = f.get("integrated_multimodal_description")
    if detail is None:
        # Plain text above "overall_soundscape:" is the description (it was dropped, 21 Nov).
        head = re.search(r"(?m)^\s*(" + "|".join(CORE_FIELDS) + r")\s*:", text)
        detail = text[:head.start()].strip() if head else text
    subjects = "\n".join(
        f"<Subject {i}> is the subject of <Picture {i + anchors}> (a person, a thing or a place), "
        f"preserving exactly how it looks there." for i in range(1, n + 1))
    keep = "\n".join(
        f"<Subject {i}> (appears throughout): fully_preserved - keep the same look as in <Picture {i + anchors}>."
        for i in range(1, n + 1))
    if video:
        subjects += "\n<Video 1> guides the camera, action and timing."
        keep += "\n<Video 1>: follow its motion. Use the pictures and description for appearance."
    plain = re.sub(r"\[Shot \d+[^\]]*\]\s*", "", detail).strip()
    first = _first_sentence(plain) if plain else "A shot with the subjects."
    out = (f"subject_definitions:\n{subjects}\n\nsummary:\n[reference generation] {first}\n\n"
           f"retention_analysis:\n{keep}\n\ndetailed_description:\n{detail}")
    for k in ("overall_soundscape", "non_diegetic_music"):
        if f.get(k):
            out += f"\n\n{k}:\n{f[k]}"
    return out


def argv(resolved: dict, spec: dict, pictures) -> list[str]:
    """The Pika sampler, its separate adapter, and the reference images."""
    out = [str(a) for a in spec["argv"]]
    out += ["--lora", f"{resolved['adapter']}:{float(spec['scale']):g}"]
    if spec.get("qkv_permute", True):
        out.append("--lora-qkv-permute")
    for p in pictures:
        out += ["--reference", str(p)]
    return out


# ---- fetch and build on this Mac ---------------------------------------------------------------

def state() -> dict:
    with _lock:
        return dict(_state)


def _set(**kw) -> None:
    with _lock:
        _state.update(kw)


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(8 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _download(part: dict, dest: Path, stop: threading.Event | None = None) -> None:
    """Fetch one pinned file (resuming a partial), then check its size and sha256."""
    total = int(part["bytes"])
    have = dest.stat().st_size if dest.is_file() else 0
    if have > total:
        dest.unlink()
        have = 0
    _set(mb=have >> 20, total_mb=total >> 20)
    if have < total:
        headers = {"User-Agent": "Phosphene"}
        if have:
            headers["Range"] = f"bytes={have}-"
        req = urllib.request.Request(_url(part), headers=headers)
        with _hf_urlopen(req, 60) as resp, open(dest, "ab" if have else "wb") as fh:
            if have and resp.status != 206:
                fh.seek(0)
                fh.truncate()
                have = 0
            while True:
                if stop is not None and stop.is_set():
                    raise RuntimeError("stopped")
                chunk = resp.read(4 << 20)
                if not chunk:
                    break
                fh.write(chunk)
                have += len(chunk)
                _set(mb=have >> 20)
    if dest.stat().st_size != total:
        raise RuntimeError(f"the download stopped at {dest.stat().st_size / 1e9:.1f} of {total / 1e9:.1f} GB. "
                           "What arrived is kept: Get References again carries on from there.")
    _set(step="check")
    if _sha256(dest) != str(part["sha256"]):
        dest.unlink()
        raise RuntimeError("the downloaded file did not match the publisher's copy, so it was removed. "
                           "Get References again downloads it fresh.")


def _build_pika_adapter(adapter: Path, spec: dict, stop=None) -> None:
    adapter.parent.mkdir(parents=True, exist_ok=True)
    receipt = adapter.with_suffix(adapter.suffix + ".ok")
    release = spec["adapter"]
    raw = adapter.parent / ADAPTER_DOWNLOAD
    with (adapter.parent / ".pika_ref2va.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if adapter_ok(adapter, spec):
            return
        for remote, (size, digest) in ADAPTER_SIDE_FILES.items():
            _download({**release, "file": remote, "bytes": size, "sha256": digest},
                      adapter.parent / ("pika_" + remote.replace("/", "_")), stop)
        _set(step="adapter_download")
        _download(release, raw, stop)
        _set(step="adapter_build")
        metadata = {
            **fetch_h3_flex.METADATA,
            "converted_from": f"{release['repo']}@{release['revision']}:{release['file']}",
            "source_sha256": release["sha256"],
            "modification_notice": (
                "Pika H3 Flex Ref2VA weights converted to BF16 and fused per-head QKV for MLX. "
                "Original: Copyright (c) 2026 Mellis, Inc. Model Derivative of MiniMax H3 "
                "under the MiniMax H3 Community License Agreement."
            ),
        }
        partial = adapter.with_suffix(adapter.suffix + ".partial")
        pending_receipt = receipt.with_suffix(".ok.partial")
        try:
            with partial.open("wb") as out:
                fetch_h3_flex.convert(raw, out.write, metadata=metadata)
            pending_receipt.write_text(json.dumps({"source_sha256": release["sha256"],
                                                   "bytes": partial.stat().st_size}), "utf-8")
            partial.replace(adapter)
            pending_receipt.replace(receipt)
        finally:
            partial.unlink(missing_ok=True)
            pending_receipt.unlink(missing_ok=True)
        raw.unlink(missing_ok=True)


# ---- the build child: its own process group, stopped with the Studio ---------------------------

BUILD_PIDFILE = PACK_DIRNAME + ".partial.pid"
_child: dict = {"proc": None}


def _quantize_pid_alive(pid: int) -> bool:
    """That pid runs and is a quantize_stream.py build (pids are recycled: the command line decides)."""
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        pass
    try:
        out = subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True,
                             timeout=5).stdout.decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError):
        return True          # cannot tell: treat it as alive, waiting is the safe side
    return "quantize_stream.py" in out


def live_build_pid(models_root) -> int | None:
    """The pid of a build child still writing the .partial folder, or None."""
    try:
        pid = int((Path(models_root) / BUILD_PIDFILE).read_text("utf-8").split()[0])
    except (OSError, ValueError, IndexError):
        return None
    return pid if _quantize_pid_alive(pid) else None


def _wait_for_live_build(models_root, push=print, stop: threading.Event | None = None,
                         poll: float = 5.0) -> None:
    said = False
    while live_build_pid(models_root) is not None:
        if stop is not None and stop.is_set():
            raise RuntimeError("stopped")
        if not said:
            push("[h3-refs] an earlier References build is still finishing on this Mac - waiting for it")
            _set(step="wait_build")
            said = True
        time.sleep(poll)


def run_build_child(cmd, cwd=None, pidfile: Path | None = None):
    """Run the quantize child in its own process group (so stop_child takes all of it), with its
    pid written beside the .partial folder while it runs."""
    proc = subprocess.Popen(cmd, cwd=cwd, start_new_session=True)
    _child["proc"] = proc
    try:
        if pidfile is not None:
            try:
                Path(pidfile).write_text(f"{proc.pid}\n", "utf-8")
            except OSError:
                pass
        proc.wait()
        return proc
    finally:
        _child["proc"] = None
        if pidfile is not None:
            try:
                Path(pidfile).unlink()
            except OSError:
                pass


def stop_child(timeout: float = 10.0) -> None:
    """Stop a running build child and everything it started (the Studio's atexit)."""
    proc = _child.get("proc")
    if proc is None or proc.poll() is not None:
        return
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(proc.pid, sig)
        except (OSError, ProcessLookupError):
            return
        try:
            proc.wait(timeout=timeout)
            return
        except subprocess.TimeoutExpired:
            continue


def build_running() -> bool:
    """True while the build step (the heavy quantize child) holds Hailuo H3 renders."""
    with _lock:
        return _state.get("status") == "running" and _state.get("step") == "build"


def mark_build() -> None:
    """The gate's claim (called under the Studio's queue lock)."""
    _set(step="build")


def build(models_root: Path, spec: dict, h3_root: Path, python: Path, push=print,
          stop: threading.Event | None = None, run=None, gate=None) -> None:
    """Fetch the reference model and its adapter, build the 8-bit pack, drop the source.
    Every step is skipped when its result is already there, so a stopped build resumes.
    `gate` (the Studio's) blocks until no Hailuo H3 render runs, then marks step "build"."""
    run = run or run_build_child
    models_root = Path(models_root)
    pack = models_root / PACK_DIRNAME
    adapter = models_root / ADAPTER_DIRNAME / str(spec["adapter_file"])
    if not pack_complete(pack):
        src_dir = models_root / SOURCE_DIRNAME
        src_dir.mkdir(parents=True, exist_ok=True)
        src = src_dir / str(spec["source"]["file"])
        _set(step="download")
        push(f"[h3-refs] downloading the reference model ({int(spec['source']['bytes']) / 1e9:.1f} GB, once)")
        _download(spec["source"], src, stop)
        tmp = models_root / (PACK_DIRNAME + ".partial")
        # A build a Studio before this one started (it was killed, or another Studio on this Mac
        # shares the models folder) may still be writing tmp: wait for it, never delete under it.
        _wait_for_live_build(models_root, push, stop)
        # The build and a Hailuo H3 render never run together (review 19 Nov: on a 32 GB Mac
        # both at once swap or fail). The Studio's gate waits for a running H3 render and marks
        # step "build" under its queue lock, so the queue holds H3 clips from that moment on.
        if gate is not None:
            _set(step="wait_render")
            gate()
        else:
            _set(step="build")
        push("[h3-refs] building the 8-bit model on this Mac (about 5-10 minutes)")
        shutil.rmtree(tmp, ignore_errors=True)
        r = run([str(python), str(Path(h3_root) / "scripts" / "quantize_stream.py"),
                 "--src", str(src), "--out", str(tmp)], cwd=str(h3_root),
                pidfile=models_root / BUILD_PIDFILE)
        if getattr(r, "returncode", 1) != 0:
            raise RuntimeError("building it on this Mac did not finish. The download is kept: Get References again builds it without downloading.")
        (tmp / ".built_ok").write_text(json.dumps({"source_sha256": spec["source"]["sha256"],
                                                   "at": time.time()}), "utf-8")
        if not pack_complete(tmp):
            raise RuntimeError("building it on this Mac did not finish. The download is kept: Get References again builds it without downloading.")
        shutil.rmtree(pack, ignore_errors=True)
        os.replace(tmp, pack)
        try:
            src.unlink()
            src_dir.rmdir()
        except OSError:
            pass
    if not adapter_ok(adapter, spec):
        push("[h3-refs] getting the public Pika H3 Flex Ref2VA adapter")
        _build_pika_adapter(adapter, spec, stop)
    push(f"[h3-refs] {NAME} is ready")


def start(models_root, spec, h3_root, python, push=print, free_gb=None, ram_gb=None, gate=None) -> dict:
    """Start the one background build; {ok, started|already_installed|error}."""
    if not spec_ok(spec):
        return {"ok": False, "error": "The Ref2VA configuration is unavailable."}
    if models_root is None or python is None:
        return {"ok": False, "error": "Install Hailuo H3 first."}
    if paths(models_root, spec)["files_ok"]:
        return {"ok": True, "started": False, "already_installed": True}
    pl = plan(models_root, spec, free_gb, ram_gb)
    if not pl["ram_ok"]:
        return {"ok": False, "too_small": True,
                "error": f"{NAME} needs a Mac with {pl['min_ram_gb']} GB of memory or more; "
                         f"this Mac has {pl['ram_gb']} GB. Nothing was downloaded."}
    if not pl["disk_ok"]:
        return {"ok": False, "no_space": True,
                "error": f"{NAME} needs about {pl['disk_need_gb']} GB free on the models disk while it builds "
                         f"(about {pl['keep_gb']:g} GB stay). That disk has {pl['free_gb']} GB free. "
                         "Nothing was downloaded."}
    with _lock:
        if _state.get("status") == "running":
            return {"ok": False, "already_running": True, "error": f"the {NAME} download is already running"}
        _state.clear()
        _state.update(status="running", step="starting", mb=0, total_mb=0, error=None)

    def work():
        try:
            build(Path(models_root), spec, Path(h3_root), Path(python), push, gate=gate)
            _set(status="done", step="ready")
        except Exception as exc:  # noqa: BLE001 - the panel shows it and offers Try again
            msg = str(exc)
            if isinstance(exc, OSError) and getattr(exc, "errno", None) == 28:   # ENOSPC
                msg = ("the models disk filled up. What arrived is kept: free some space, then Get "
                       "References again carries on from there.")
            elif isinstance(exc, OSError) and not isinstance(exc, FileNotFoundError):
                # urllib/socket errors read as code ("<urlopen error ...>"): say what happened.
                msg = ("the download stopped (the connection dropped or the publisher did not answer). "
                       "What arrived is kept: Get References again carries on from there.")
            _set(status="failed", error=msg[:300])
            push(f"[h3-refs] {NAME} download stopped: {str(exc)[:200]}")
    threading.Thread(target=work, daemon=True, name="h3-refs-build").start()
    return {"ok": True, "started": True}
