"""Silent Ref2VA video conditioning, scoped to a single MLX runner process."""
import math
import subprocess


def install(runner, path, start, end):
    import mlx.core as mx
    import numpy as np
    from PIL import Image
    from minimax_h3_mlx import memory_plan
    from minimax_h3_mlx.packing import video_latent_num_frames

    if not (math.isfinite(end) and 0 <= start < end and 1.999 <= end - start <= 15.001):
        raise ValueError("Select 2–15 seconds of previs.")
    original_plan = memory_plan.plan_for_request
    original_rows = memory_plan.packed_rows
    original_admit = memory_plan.admit

    def plan(args, device, frames, chain, anchors, prompts):
        if chain != 1 or frames > 124:
            raise ValueError("Previs requires one H3 window of up to 5 seconds.")
        # One virtual picture turns on the vision tower even for video alone.
        # Replace its row allowance with the actual temporal grid and VL pairs.
        refs = args.reference
        args.reference = [*(refs or []), path]
        pairs = math.ceil(frames / 24)
        per_frame = (args.width // 32) * (args.height // 32)

        def rows(*a, **kw):
            return (original_rows(*a, **kw) - memory_plan.REFERENCE_ROWS
                    + video_latent_num_frames(frames) * per_frame + (pairs - 1) * 1400)

        def admit(p, mem, budget):
            # The encoder processes one 17-frame clip at a time. Include host
            # buffers and the observed process footprint on the resident path.
            area = args.width * args.height / (640 * 384)
            p.passes["media_encode"] = round(8 + 14 * area, 2)
            if p.mode == "resident":
                p.passes["previs"] = round(30.5 + 6.5 * area, 2)
            p.peak_pass = max(p.passes, key=p.passes.get)
            p.peak_gib = p.passes[p.peak_pass]
            return original_admit(p, mem, budget)

        memory_plan.packed_rows, memory_plan.admit = rows, admit
        try:
            return original_plan(args, device, frames, chain, anchors, prompts)
        finally:
            args.reference = refs
            memory_plan.packed_rows, memory_plan.admit = original_rows, original_admit

    memory_plan.plan_for_request = plan
    render = runner["render_window"]
    pairs = []

    def render_video(args, record, **kw):
        w, h, count = args.width, args.height, kw["frames"]
        # Map the selected interval onto the output clock. Never read the
        # entire source into memory, even for a long uploaded film.
        vf = (f"setpts=(PTS-STARTPTS)*{count / (24 * (end-start)):.12f},"
              f"fps=24,scale={w}:{h}:force_original_aspect_ratio=increase:flags=lanczos,"
              f"crop={w}:{h},tpad=stop_mode=clone:stop_duration=1")
        raw = subprocess.check_output([
            "ffmpeg", "-v", "error", "-protocol_whitelist", "file,pipe",
            "-ss", str(start), "-t", str(end-start), "-i", path, "-map", "0:v:0",
            "-vf", vf, "-frames:v", str(count), "-an", "-pix_fmt", "rgb24", "-f", "rawvideo", "-",
        ])
        if len(raw) != count * h * w * 3:
            raise ValueError("Could not decode the selected previs interval. Check the trim points.")
        pixels = np.frombuffer(raw, np.uint8).reshape(count, h, w, 3)
        # The runner packs history before the target with the same temporal
        # positions and noise level as a silent Ref2VA video block.
        kw["cond"].history_frames = pixels
        for i in range(0, count, 24):
            j = i + 12 if i + 12 < count else i
            pairs.append((Image.fromarray(pixels[i]), Image.fromarray(pixels[j]), (i+j)/48))
        record.data["previs"] = dict(file=path, start=start, end=end, frames=count, pairs=len(pairs))
        return render(args, record, **kw)

    class VideoEncoder(runner["MiniMaxH3TextEncoder"]):
        def __init__(self, *a, **kw):
            kw["load_vision"] = True
            super().__init__(*a, **kw)

        def build_request(self, prompt, images=None, label_format="<Picture {n}>: "):
            stills = list(images or [])

            class Labels:
                def format(self, n):
                    if n <= len(stills):
                        return label_format.format(n=n)
                    k = n - len(stills) - 1
                    return ("<Video 1>: " if k == 0 else "") + f"<{pairs[k][2]:.1f} seconds>"

            # Each pair gets its own 1×H×W grid. The encoder replaces all pad
            # embeddings with vision features and uses the same spatial RoPE
            # positions for an image and a single temporal patch.
            ids, tags, (values, grids) = super().build_request(
                prompt, stills + [a for a, _, _ in pairs], Labels())
            values = values.copy()
            offset = sum(int(g.prod()) for g in grids[:len(stills)])
            for grid, (_, second, _) in zip(grids[len(stills):], pairs):
                other = self.processor.image_processor(images=[second], return_tensors="np")
                size = int(grid.prod())
                both = values[offset:offset+size].reshape(size, 3, 2, -1)
                if (not np.array_equal(grid, other["image_grid_thw"][0])
                        or not np.array_equal(both[:, :, 0], both[:, :, 1])):
                    raise ValueError("Unsupported H3 vision patch layout.")
                both[:, :, 1] = np.asarray(other["pixel_values"]).reshape(both.shape)[:, :, 1]
                offset += size
            return ids, tags, (values, grids)

    encode = runner["encode_video_rows"]

    def encode_clips(vae, frames, patch, *, sample):
        # Keep the runner's posterior sampling and normalization. Bound VAE
        # activations by evaluating each clip before constructing the next.
        class Clips:
            config = vae.config

            def encode(self, pixels):
                x = pixels.transpose(0, 2, 3, 4, 1)
                length = self.config.clip_length
                pad = (-len(frames)) % length
                x = mx.concatenate([x, mx.broadcast_to(x[:, -1:], (1, pad, *x.shape[2:]))], axis=1)
                clips = []
                for i in range(0, x.shape[1], length):
                    clip = vae._encode_clip(x[:, i:i+length])
                    mx.eval(clip)
                    clips.append(clip)
                return mx.concatenate(clips, axis=1)[:, :video_latent_num_frames(len(frames))].transpose(0, 4, 1, 2, 3)

        previous = mx.set_cache_limit(2 * 1024**3)
        try:
            return encode(Clips(), frames, patch, sample=sample)
        finally:
            mx.set_cache_limit(previous)

    runner.update(render_window=render_video, MiniMaxH3TextEncoder=VideoEncoder, encode_video_rows=encode_clips)
