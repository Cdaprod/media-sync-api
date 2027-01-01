"""Synthetic MP4 range and fragment qualification. Requires ffmpeg and ffprobe."""
import json
import struct
import subprocess
import tempfile
from pathlib import Path


def run(args):
    return subprocess.run(args, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE).stdout


def boxes(data):
    offset = 0
    while offset < len(data):
        size, kind = struct.unpack_from(">I4s", data, offset)
        if size == 1:
            size = struct.unpack_from(">Q", data, offset + 8)[0]
        elif size == 0:
            size = len(data) - offset
        if size < 8 or offset + size > len(data):
            raise ValueError("Invalid MP4 box")
        yield kind.decode("ascii"), offset, offset + size
        offset += size


def packets(path):
    raw = run(["ffprobe", "-v", "error", "-show_packets", "-show_entries",
               "packet=stream_index,pts_time,dts_time,pos,size,flags", "-of", "json", str(path)])
    return json.loads(raw)["packets"]


def frames(path):
    result = run(["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:v:0", "-an",
                  "-f", "framemd5", "-"])
    return [line.rsplit(b",", 1)[-1].strip() for line in result.splitlines() if not line.startswith(b"#")]


def audio(path):
    return run(["ffmpeg", "-v", "error", "-i", str(path), "-map", "0:a:0", "-vn",
                "-f", "s16le", "-"])


def main():
    with tempfile.TemporaryDirectory() as temp:
        folder = Path(temp)
        canonical, fragmented = folder / "canonical.mp4", folder / "fragmented.mp4"
        run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=24",
             "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000", "-t", "12",
             "-map", "0:v", "-map", "1:a", "-c:v", "libx264", "-preset", "veryfast",
             "-pix_fmt", "yuv420p", "-g", "24", "-keyint_min", "24", "-sc_threshold", "0",
             "-bf", "0", "-c:a", "aac", "-movflags", "+faststart", str(canonical)])
        run(["ffmpeg", "-v", "error", "-i", str(canonical), "-map", "0", "-c", "copy",
             "-movflags", "+frag_keyframe+empty_moov+default_base_moof", str(fragmented)])
        original, frag = canonical.read_bytes(), fragmented.read_bytes()
        original_boxes, frag_boxes = list(boxes(original)), list(boxes(frag))
        assert next(p for k, p, _ in original_boxes if k == "moov") < next(
            p for k, p, _ in original_boxes if k == "mdat")
        packet_list = packets(canonical)
        full_frames, full_audio = frames(canonical), audio(canonical)
        frag_frames, frag_audio = frames(fragmented), audio(fragmented)
        assert full_frames == frag_frames
        starts = [p for kind, p, _ in frag_boxes if kind == "moof"]
        assert len(starts) >= 5
        results = []
        for seconds in (1, 2, 3, 5):
            # Align to a complete fragment whose following fragment starts at the target.
            boundary = starts[seconds]
            prefix = frag[:boundary]
            frag_prefix = folder / "prefix.mp4"
            frag_prefix.write_bytes(prefix)
            prefix_frames, prefix_audio = frames(frag_prefix), audio(frag_prefix)
            assert prefix_frames == frag_frames[:len(prefix_frames)]
            assert frag_audio.startswith(prefix_audio)
            restored = folder / "restored.mp4"
            restored.write_bytes(prefix + frag[boundary:])
            assert restored.read_bytes() == frag and frames(restored) == frag_frames
            # Fast-start MP4 uses packet offsets in the original file without re-encoding.
            end = max(int(p["pos"]) + int(p["size"]) for p in packet_list
                      if float(p.get("dts_time", p.get("pts_time", "0"))) < seconds)
            direct_prefix = folder / "direct-prefix.mp4"
            direct_prefix.write_bytes(original[:end])
            direct_frames = frames(direct_prefix)
            assert direct_frames == full_frames[:len(direct_frames)]
            assert full_audio.startswith(audio(direct_prefix))
            results.append({"seconds": seconds, "faststart_prefix_bytes": end,
                            "fragment_prefix_bytes": boundary, "fragment_video_frames": len(prefix_frames),
                            "faststart_video_frames": len(direct_frames),
                            "fragment_audio_prefix_bytes": len(prefix_audio),
                            "fragment_continuation_exact": True})
        scenarios = []
        first_packets = [next(p for p in packet_list if p["stream_index"] == i) for i in (0, 1)]
        first_bytes = max(int(p["pos"]) + int(p["size"]) for p in first_packets)
        for rtt_ms, rate_mib in ((20, 50), (100, 10), (250, 2), (1200, .25), (1500, .1), (2500, .1)):
            needed = rtt_ms / 1000 + .25 / rate_mib + .25
            chosen = next((r["seconds"] for r in results if r["seconds"] >= needed), None)
            scenarios.append({"rtt_ms": rtt_ms, "rate_mib_s": rate_mib,
                              "continuation_headroom_s": .25, "modeled_required_s": round(needed, 4),
                              "direct_first_packets_ms": round(rtt_ms + first_bytes / (rate_mib * 1024**2) * 1000, 3),
                              "smallest_tested_prefix_s": chosen})
        print(json.dumps({"evidence": "synthetic decoded frames and audio, no presented-frame measurement",
                          "ffmpeg": run(["ffmpeg", "-version"]).decode().splitlines()[0],
                          "duration_seconds": 12, "canonical_bytes": len(original),
                          "fragmented_bytes": len(frag), "prefixes": results,
                          "modeled_network_scenarios": scenarios}, indent=2))


if __name__ == "__main__":
    main()
