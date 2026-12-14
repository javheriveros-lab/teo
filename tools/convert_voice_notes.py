"""Convierte los MP3 de `Teo Audios/` a notas de voz de WhatsApp (OGG/Opus, mono) en `voice_notes/`.

Se corre EN LOCAL (necesita ffmpeg); producción solo usa los .ogg ya versionados, sin ffmpeg.

    python tools/convert_voice_notes.py          # convierte lo nuevo o cambiado y borra .ogg huérfanos
    python tools/convert_voice_notes.py --check  # no convierte: sale con 1 si algún .ogg falta o está desactualizado

Cada .ogg se nombra con el hash SHA-256 del MP3 fuente (`<sha16>.ogg`): si reemplazas un MP3 (aunque conserve el
nombre), su hash cambia y se reconvierte; si no cambió, no se toca. `voice_notes/manifest.json` registra
{archivo fuente: {sha256, ogg, duracion_s, bytes}} para que voice_notes.py y las pruebas lo verifiquen.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE_DIR = ROOT / "Teo Audios"
OUT_DIR = ROOT / "voice_notes"
MANIFEST = OUT_DIR / "manifest.json"
# Referencia pedida: -c:a libopus -b:a 32k -ac 1 -ar 48000. Además: sin video/portada (-vn) y sin metadatos.
FFMPEG_ARGS = ["-vn", "-map_metadata", "-1", "-c:a", "libopus", "-b:a", "32k", "-ac", "1", "-ar", "48000"]

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def ogg_name(source_sha: str) -> str:
    return f"{source_sha[:16]}.ogg"


def sources() -> list[Path]:
    return sorted(p for p in SOURCE_DIR.glob("*") if p.suffix.lower() == ".mp3")


def probe(path: Path) -> dict:
    """codec, canales, frecuencia y duración del archivo (ffprobe)."""
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,channels,sample_rate:format=duration,format_name",
         "-of", "json", str(path)], capture_output=True, text=True, check=True)
    data = json.loads(out.stdout)
    stream = (data.get("streams") or [{}])[0]
    fmt = data.get("format") or {}
    return {"codec": stream.get("codec_name"), "channels": stream.get("channels"),
            "sample_rate": int(stream.get("sample_rate") or 0), "format": fmt.get("format_name"),
            "duration": round(float(fmt.get("duration") or 0), 2)}


def convert(src: Path, dst: Path) -> None:
    tmp = dst.with_suffix(".tmp.ogg")
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(src), *FFMPEG_ARGS, str(tmp)],
                   check=True)
    info = probe(tmp)
    if info["codec"] != "opus" or info["channels"] != 1 or "ogg" not in (info["format"] or ""):
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"Salida inesperada para {src.name}: {info}")
    tmp.replace(dst)


def build_manifest(check_only: bool) -> tuple[dict, list[str]]:
    manifest, problems = {}, []
    for src in sources():
        name = unicodedata.normalize("NFC", src.name)
        digest = sha256(src)
        dst = OUT_DIR / ogg_name(digest)
        if not dst.exists():
            if check_only:
                problems.append(f"{name!r}: falta {dst.name} (MP3 nuevo o cambiado)")
                continue
            convert(src, dst)
            print(f"  convertido {name!r} → {dst.name}")
        else:
            print(f"  sin cambios {name!r} → {dst.name}")
        info = probe(dst) if shutil.which("ffprobe") else {}
        manifest[name] = {"sha256": digest, "ogg": dst.name, "duracion_s": info.get("duration"),
                          "bytes": dst.stat().st_size}
    return manifest, problems


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    check_only = "--check" in argv
    if not check_only and not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        print("✘ ffmpeg/ffprobe no encontrados. Instálalo: Windows `winget install Gyan.FFmpeg`, "
              "macOS `brew install ffmpeg`, Debian/Ubuntu `sudo apt install ffmpeg`.")
        return 2
    OUT_DIR.mkdir(exist_ok=True)
    manifest, problems = build_manifest(check_only)
    if problems:
        print("✘ " + "\n✘ ".join(problems) + "\nCorre: python tools/convert_voice_notes.py")
        return 1
    if check_only:
        old = json.loads(MANIFEST.read_text(encoding="utf-8")) if MANIFEST.exists() else {}
        if {k: v["sha256"] for k, v in old.items()} != {k: v["sha256"] for k, v in manifest.items()}:
            print("✘ manifest.json desactualizado. Corre: python tools/convert_voice_notes.py")
            return 1
        print(f"✔ {len(manifest)} notas de voz al día.")
        return 0
    MANIFEST.write_text(json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    keep = {v["ogg"] for v in manifest.values()}
    for stale in OUT_DIR.glob("*.ogg"):
        if stale.name not in keep:
            stale.unlink()
            print(f"  borrado huérfano {stale.name}")
    print(f"✔ {len(manifest)} notas de voz en {OUT_DIR.relative_to(ROOT)}/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
