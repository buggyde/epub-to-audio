"""Audiobook details and library layout: what players and audiobook apps show.

Tags inside each .m4b (title, author, narrator, series and part, description, year) plus the
side files Audiobookshelf and Calibre read (desc.txt, reader.txt, metadata.opf, cover.jpg), in
a folder per part: <library>/<Author>/<Series>/Part 01 - Chapters 1-100/.
"""
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import escape

import audio

DEFAULT_NARRATOR = "Kokoro and Chatterbox (AI voices)"


@dataclass
class BookInfo:
    title: str
    author: str
    narrator: str = DEFAULT_NARRATOR
    series: str = ""
    description: str = ""
    year: str = ""
    language: str = "en"
    translator: str = ""

    @property
    def series_name(self):
        return self.series or self.title


def part_label(part, part_count, first, last):
    """'Part 01 - Chapters 1-100' (a single chapter: 'Chapter 7'); no part number for a one-part book."""
    chapters = f"Chapter {first}" if first == last else f"Chapters {first}-{last}"
    if part_count <= 1:
        return chapters
    return f"Part {part:0{max(2, len(str(part_count)))}d} - {chapters}"


def book_tags(info, part, part_count, first, last):
    """FFMETADATA global tags for one part. composer is the narrator (Audible and Audiobookshelf's
    convention); grouping carries the series and its number."""
    tags = {
        "title": f"{info.title} - {part_label(part, part_count, first, last)}" if part_count > 1 else info.title,
        "album": info.title,
        "artist": info.author,
        "album_artist": info.author,
        "composer": info.narrator,
        "genre": "Audiobook",
        "grouping": f"{info.series_name} #{part}" if part_count > 1 else info.series_name,
        "track": f"{part}/{part_count}",
    }
    if info.year:
        tags["date"] = info.year
    if info.description:
        tags["comment"] = tags["description"] = info.description
    return tags


def safe_name(text):
    """A file or folder name that works on Windows, Mac, Linux and Google Drive."""
    return re.sub(r"\s+", " ", re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", text)).strip(" .") or "Unknown"


def library_folder(root, info, part, part_count, first, last):
    """<root>/<Author>/<Series>/<Part NN - Chapters a-b>, the layout Audiobookshelf expects."""
    return (Path(root) / safe_name(info.author) / safe_name(info.series_name)
            / safe_name(part_label(part, part_count, first, last)))


def opf_text(info, part, part_count):
    """Calibre-style metadata.opf: title, author, narrator, series and its number, description."""
    meta = [f"<dc:title>{escape(info.title)}</dc:title>",
            f'<dc:creator opf:role="aut">{escape(info.author)}</dc:creator>',
            f'<dc:contributor opf:role="nrt">{escape(info.narrator)}</dc:contributor>',
            f"<dc:language>{escape(info.language)}</dc:language>",
            f'<meta name="calibre:series" content="{escape(info.series_name)}"/>',
            f'<meta name="calibre:series_index" content="{part if part_count > 1 else 1}"/>']
    if info.translator:
        meta.append(f'<dc:contributor opf:role="trl">{escape(info.translator)}</dc:contributor>')
    if info.year:
        meta.append(f"<dc:date>{escape(info.year)}</dc:date>")
    if info.description:
        meta.append(f"<dc:description>{escape(info.description)}</dc:description>")
    return ('<?xml version="1.0" encoding="utf-8"?>\n'
            '<package xmlns="http://www.idpf.org/2007/opf" version="2.0">\n'
            '  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:opf="http://www.idpf.org/2007/opf">\n'
            + "".join(f"    {line}\n" for line in meta)
            + "  </metadata>\n</package>\n")


def write_side_files(folder, info, part, part_count, cover=None):
    """desc.txt, reader.txt, metadata.opf and cover image next to the audiobook."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "metadata.opf").write_text(opf_text(info, part, part_count), encoding="utf-8")
    (folder / "reader.txt").write_text(info.narrator + "\n", encoding="utf-8")
    if info.description:
        (folder / "desc.txt").write_text(info.description + "\n", encoding="utf-8")
    if cover:
        ext, data = cover
        (folder / f"cover{'.jpg' if ext == '.jpeg' else ext}").write_bytes(data)


def retag(m4b, tags, out):
    """Copy `m4b` to `out` with new global tags; audio, chapter marks and cover are copied as they are."""
    meta = out.with_name(out.stem + ".ffmeta")
    audio.write_ffmetadata(tags, [], meta)
    tmp = out.with_name(out.stem + ".tmp.m4b")
    # audio and cover only: the chapter text track is rebuilt from the chapter marks (-map_chapters)
    audio.run_ffmpeg("-i", str(m4b), "-i", str(meta), "-map", "0:a", "-map", "0:v?", "-map_metadata", "1",
                     "-map_chapters", "0", "-c", "copy", "-disposition:v", "attached_pic",
                     "-movflags", "+faststart", str(tmp))
    tmp.replace(out)
    meta.unlink()


def find_parts(out_dir, stem):
    """{part number: .m4b} for the finished parts of a book in `out_dir` (whole parts, not test ranges)."""
    parts = {}
    for path in Path(out_dir).glob(f"{glob_escape(stem)}*.m4b"):
        if path.name == f"{stem}.m4b":
            parts[1] = path
        elif match := re.fullmatch(re.escape(stem) + r" - Part (\d+)\.m4b", path.name):
            parts[int(match[1])] = path
    return dict(sorted(parts.items()))


def glob_escape(text):
    return re.sub(r"([*?\[])", r"[\1]", text)


def copy_into_library(m4b, folder, tags, file_name):
    """Re-tag `m4b` into `folder/file_name`; returns the new path."""
    folder.mkdir(parents=True, exist_ok=True)
    out = folder / file_name
    retag(m4b, tags, out)
    return out


def copy_file(source, folder):
    if source and Path(source).exists():
        shutil.copy(source, folder / Path(source).name)
