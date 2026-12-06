"""Local Ref2VA tools. Studio owns validation, admission and all render outputs."""
import json
import math
from pathlib import Path
from urllib.parse import urlparse

from phosphene_client import PhospheneError

PATH = {"type": "string", "description": "Absolute path to an existing local media file."}
TIME = {"type": "number", "minimum": 0}
DRAFT = {"type": "string", "enum": ["draft", "standard", "high"], "default": "draft"}
CHECK = {"type": "boolean", "default": False, "description": "Check feasibility without queuing a render."}
SEPARATE = {"type": "boolean", "default": True,
            "description": "Keep guide dialogue out of the video. Set false only to request mixed audio."}
ORIENTATION = {"type": "string", "enum": ["landscape", "portrait"], "default": "landscape"}
COMMON = {"prompt": {"type": "string", "minLength": 1}, "seed": {"type": "integer"},
          "label": {"type": "string"}}


def obj(required, **props):
    return {"type": "object", "required": required, "properties": props, "additionalProperties": False}


def array(cap, item):
    return {"type": "array", "maxItems": cap, "items": item}


def tool(name, title, desc, required, **props):
    return {"name": "phosphene_" + name, "title": title, "description": desc,
            "inputSchema": obj(required, wait={"type": "boolean", "default": False}, **props)}


TRIM = {"path": PATH, "in": TIME, "out": TIME}
TOOLS = [
    tool("h3_ref2va", "Render H3 references and dialogue",
         "One native H3 shot. Ordered pictures map to @image1–@image9, endpoint frames to @start and @end. "
         "@video1 guides motion from 2–15 seconds of previs. Name each speaker in the prompt, e.g. "
         "'@image1 says @audio1'. Dialogue uses source in/out and shot at, in seconds. Omitted out uses "
         "the file end, omitted at follows the previous line. With dialogue, video is silent by default. "
         "Without dialogue H3 generates its own sound. check_only uploads inputs and estimates memory. "
         "Use high for 1024×576 landscape. Multi-speaker sync and combined references are experimental.",
         ["prompt"], **COMMON, references=array(9, PATH), start_frame=PATH, end_frame=PATH,
         previs=obj(["path"], **TRIM), dialogue=array(3, obj(["path"], **TRIM, at=TIME)),
         seconds={"type": "integer", "enum": [3, 5], "default": 5}, quality=DRAFT,
         orientation=ORIENTATION, separate_audio=SEPARATE, check_only=CHECK),
    tool("lip_sync", "Animate a recorded line",
         "Drive LTX or H3 with a recorded voice and optional portrait. Silent MP4 by default. "
         "LTX scene_prompt adds a separate, prompt-based ambience WAV. For picture-matched sound "
         "use phosphene_add_sound afterwards. H3 follows the track up to 30 seconds. Use high for "
         "1024×576 landscape. The guide starts at audio_start in seconds.",
         ["prompt", "audio"], **COMMON, audio=PATH, image=PATH, audio_start=TIME,
         engine={"type": "string", "enum": ["ltx", "h3"], "default": "ltx"},
         seconds={"type": "number", "minimum": 1, "maximum": 30, "default": 5},
         quality=DRAFT, scene_prompt={"type": "string"}, separate_audio=SEPARATE,
         allow_trim={"type": "boolean", "default": False,
                     "description": "Allow the end of a long recording to be cut to the shot length."}),
    tool("add_sound", "Generate picture-matched scene audio",
         "Score a selected local clip up to 60 s with H3. By default keep its picture in a silent MP4 "
         "and export ambience/effects to a separate stereo 48 kHz .scene.wav. Listen for stray voices. "
         "Works on external clips too. Originals remain untouched.",
         ["prompt", "video"], **COMMON, video=PATH, quality=DRAFT,
         separate_audio={"type": "boolean", "default": True, "description": "False requests a mixed video."}),
    tool("face_fix", "Upscale and fix faces",
         "LTX Upscale & Face Fix of a local clip. check_only returns the Mac's size and frame limits "
         "and preflight result. A silent source stays silent. 1024×576 becomes 2048×1152.",
         ["video"], video=PATH, check_only=CHECK),
    tool("h3_image", "Generate or edit H3 images",
         "Use MiniMax H3 Image explicitly, optionally with up to six reference pictures. "
         "Check phosphene_status for the installed edit limit.",
         ["prompt"], **COMMON, references=array(6, PATH), quality=DRAFT,
         aspect={"type": "string", "enum": ["16:9", "9:16", "1:1", "4:3", "3:4", "21:9"]},
         n={"type": "integer", "minimum": 1, "maximum": 8, "default": 1}),
]


def validate(value, schema, name):
    """Validate the small schema subset above even for clients that bypass schema checks."""
    kind = schema["type"]
    types = {"object": (dict,), "array": (list,), "string": (str,), "integer": (int,),
             "number": (float, int), "boolean": (bool,)}
    if type(value) not in types[kind]:
        raise ValueError(f"{name} must be a {kind}.")
    if "enum" in schema and value not in schema["enum"]:
        raise ValueError(f"{name} must be one of {schema['enum']}.")
    if kind == "object":
        props = schema["properties"]
        bad = (set(schema["required"]) - value.keys()) | (value.keys() - props.keys())
        if bad:
            raise ValueError(f"Missing or unknown fields in {name}: {', '.join(sorted(bad))}")
        for k, v in value.items():
            validate(v, props[k], name + "." + k)
    elif kind == "array":
        if len(value) > schema["maxItems"]:
            raise ValueError(f"{name} accepts at most {schema['maxItems']} items.")
        for i, v in enumerate(value):
            validate(v, schema["items"], f"{name}[{i}]")
    elif kind in ("integer", "number"):
        if not math.isfinite(value) or not schema.get("minimum", -math.inf) <= value <= schema.get("maximum", math.inf):
            raise ValueError(f"{name} is out of range.")
    elif kind == "string" and not value.strip():
        raise ValueError(f"{name} cannot be empty.")


def local_file(path, kind):
    p = Path(path).expanduser()
    if not p.is_absolute() or not p.is_file():
        raise ValueError(f"Expected an existing absolute local path: {path}")
    formats = {"dialogue": ".wav .mp3 .m4a .flac", "previs": ".mp4 .mov .webm .m4v",
               "video": ".mp4 .mov .webm .m4v .mkv", "image": ".jpg .jpeg .png .webp .heic .heif .tiff .tif .bmp"}
    if p.suffix.lower() not in formats[kind].split():
        raise ValueError(f"Choose a {kind} file ({formats[kind]}).")
    if kind != "video" and (p.stat().st_size >= 64 * 1024**2 or any(c in p.name for c in '\r\n"')):
        raise ValueError("Uploads must be under 64 MiB with no quotes or line breaks in the filename.")
    return str(p)


def upload(ph, path, kind="image"):
    return ph.post("/upload", files={kind: local_file(path, kind)}, timeout=120)


def trimmed(ph, clip, kind):
    asset = upload(ph, clip["path"], kind)
    lo, hi = clip.get("in", 0), clip.get("out", asset["duration_sec"])
    if not 0 <= lo < hi <= asset["duration_sec"] + .001:
        raise ValueError(f"Invalid {kind} trim for {clip['path']}.")
    return {"path": asset["path"], "in": lo, "out": hi}


class Ref2VATools:
    def ref2va(self):
        ph = self.ph()
        if urlparse(ph.url).hostname not in ("localhost", "127.0.0.1", "::1"):
            raise PhospheneError("Ref2VA media tools require a local Studio.")
        if ph.info().get("ref2va", {}).get("api") != 1:
            raise PhospheneError("Open the updated Phosphene Ref2VA app. This Studio cannot guarantee separate audio.")
        return ph

    def phosphene_h3_ref2va(self, prompt, references=(), start_frame=None, end_frame=None, previs=None,
                            dialogue=(), seconds=5, quality="draft", orientation="landscape",
                            separate_audio=True, check_only=False, seed=None, label=None, wait=False):
        ph = self.ref2va()
        if not (references or start_frame or end_frame or previs or dialogue):
            raise ValueError("Supply at least one reference, endpoint, previs clip or dialogue line.")
        refs = [{"id": i, "path": upload(ph, p)["path"]} for i, p in enumerate(references, 1)]
        media = {"v": 1, "count": len(refs), "refs": refs, "audio": []}
        for key, path in (("start", start_frame), ("end", end_frame)):
            if path:
                media[key] = upload(ph, path)["path"]
        if previs:
            clip = trimmed(ph, previs, "previs")
            media.update(video=clip.pop("path"), **clip)
        cursor = 0
        for i, line in enumerate(dialogue, 1):
            clip = trimmed(ph, line, "dialogue")
            at = line.get("at", cursor)
            media["audio"].append(dict(clip, id=i, at=at))
            cursor = at + clip["out"] - clip["in"]
        if check_only:
            return ph.post("/h3/references/estimate", json_body={
                "prompt": prompt, "h3_media": media, "h3_orientation": orientation,
                "h3_tier": f"{quality}_{seconds}s"}, timeout=180)
        doc = ph.video(prompt, engine="h3", quality=quality, seconds=seconds, seed=seed, label=label,
                       extra={"h3_media": json.dumps(media), "h3_orientation": orientation,
                              "h3_upscale": "off", "separate_audio": int(separate_audio)})
        return self._queued(doc["id"], wait)

    def phosphene_lip_sync(self, prompt, audio, image=None, engine="ltx", seconds=5, audio_start=0,
                           quality="draft", separate_audio=True, scene_prompt=None, allow_trim=False,
                           seed=None, label=None, wait=False):
        ph = self.ref2va()
        if engine == "h3" and scene_prompt:
            raise ValueError("For H3 use phosphene_add_sound for the effects.")
        if engine == "ltx" and seconds > (20 if quality == "draft" else 10):
            raise ValueError("Choose up to 20 seconds for LTX draft, 10 for standard or high.")
        src = upload(ph, audio, "dialogue")
        remaining = src["duration_sec"] - audio_start
        if remaining <= 0 or (not allow_trim and remaining > seconds + .001):
            raise ValueError("Adjust audio_start or seconds. Set allow_trim to cut off the end of the guide.")
        extra = {"audio": src["path"], "audio_start_time": audio_start, "audio_stem_auto": "off",
                 "separate_audio": int(separate_audio), "h3_audio_trim_confirmed": int(allow_trim),
                 "a2v_scene_sound": "on" if scene_prompt else "off", "a2v_scene_prompt": scene_prompt or "",
                 "h3_upscale": "off", "upscale": "off"}
        if image:
            extra["image"] = upload(ph, image)["path"]
        if engine == "ltx":
            quality = "quick" if quality == "draft" else quality
            if quality == "high":
                extra.update(width=1024, height=576)
        else:
            # H3 uses the cell for resolution and the form's frame count for audio duration.
            extra["frames"] = round(seconds * 24)
            seconds = 5
        doc = ph.video(prompt, mode="a2v", engine=engine, quality=quality, seconds=seconds,
                       seed=seed, label=label, extra=extra)
        return self._queued(doc["id"], wait)

    def phosphene_add_sound(self, prompt, video, quality="draft", separate_audio=True,
                            seed=None, label=None, wait=False):
        doc = self.ref2va().video(prompt, mode="v2a", engine="h3", quality=quality, seed=seed, label=label,
                                  extra={"video_path": local_file(video, "video"),
                                         "separate_audio": int(separate_audio), "h3_upscale": "off"})
        return self._queued(doc["id"], wait)

    def phosphene_face_fix(self, video, check_only=False, wait=False):
        ph = self.ref2va()
        path = local_file(video, "video")
        if check_only:
            return ph.post("/queue/facefix/plan", form={"source_path": path})
        doc = ph.post("/queue/facefix", form={"path": path})
        return self._queued(doc["id"], wait)

    def phosphene_h3_image(self, prompt, references=(), quality="draft", aspect="16:9", n=1,
                           seed=None, label=None, wait=False):
        ph = self.ref2va()
        if not ph.info()["ref2va"].get("h3_image_installed"):
            raise PhospheneError("Complete the MiniMax H3 Image installation in Studio before rendering.",
                                 400, {"code": "pack_missing"})
        refs = [upload(ph, p)["path"] for p in references]
        doc = ph.post("/queue/add", form={"mode": "image", "prompt": prompt, "refs": json.dumps(refs),
                      "engine_override": f"h3image_{quality}_inline", "require_image_engine": "1", "aspect": aspect,
                      "n": n, "seed": seed, "preset_label": label})
        return self._queued(doc["id"], wait)
