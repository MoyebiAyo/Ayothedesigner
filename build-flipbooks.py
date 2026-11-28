#!/usr/bin/env python3
"""
Build self-hosted WebP flipbooks, thumbnails, TOC, and search indexes from PDFs.

Usage:
  python build-flipbooks.py
  python build-flipbooks.py --pdf path/to/file.pdf --category "Magazine" --title "My Magazine"
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
from pathlib import Path

import fitz  # PyMuPDF
from PIL import Image

ROOT = Path(__file__).resolve().parent
BASE_DIR = ROOT / "projects" / "ebooks-magazines"
PDFS_DIR = BASE_DIR / "pdfs"
BOOKS_JSON = BASE_DIR / "books.json"

PAGE_MAX_HEIGHT = 1400
THUMB_MAX_HEIGHT = 300
PAGE_WEBP_QUALITY = 80
THUMB_WEBP_QUALITY = 72
PDF_EXPORT_DPI = 135
PDF_JPEG_QUALITY = 78


def slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return slug or "publication"


def humanize_title(stem: str) -> str:
    cleaned = re.sub(r"[-_]+", " ", stem).strip()
    return re.sub(r"\s+", " ", cleaned).title() or "Untitled Publication"


def render_pixmap_to_webp(pix: fitz.Pixmap, dest: Path, max_height: int, quality: int) -> tuple[int, int]:
    mode = "RGBA" if pix.alpha else "RGB"
    img = Image.frombytes(mode, (pix.width, pix.height), pix.samples)
    if mode == "RGBA":
        bg = Image.new("RGB", img.size, (255, 255, 255))
        bg.paste(img, mask=img.split()[3])
        img = bg
    if img.height > max_height:
        ratio = max_height / img.height
        img = img.resize((max(1, round(img.width * ratio)), max_height), Image.Resampling.LANCZOS)
    dest.parent.mkdir(parents=True, exist_ok=True)
    img.save(dest, format="WEBP", quality=quality, method=6)
    return img.width, img.height


def process_pdf(
    pdf_path: Path,
    slug: str | None = None,
    title: str | None = None,
    category: str = "Magazine",
    description: str = "",
    year: str = "",
    allow_download: bool = True,
    copy_pdf: bool = True,
) -> dict:
    if not pdf_path.exists():
        raise FileNotFoundError(f"PDF not found: {pdf_path}")

    PDFS_DIR.mkdir(parents=True, exist_ok=True)
    book_slug = slug or slugify(pdf_path.stem)
    book_dir = BASE_DIR / book_slug
    pages_dir = book_dir / "pages"
    thumbs_dir = book_dir / "thumbs"
    pages_dir.mkdir(parents=True, exist_ok=True)
    thumbs_dir.mkdir(parents=True, exist_ok=True)

    pdf_rel_path = None
    target_pdf = PDFS_DIR / f"{book_slug}.pdf"

    doc = fitz.open(pdf_path)
    page_count = len(doc)
    if page_count == 0:
        raise ValueError(f"PDF has 0 pages: {pdf_path}")

    meta = doc.metadata or {}
    resolved_title = title or (meta.get("title") or "").strip() or humanize_title(pdf_path.stem)
    resolved_year = year or ((meta.get("creationDate") or "")[2:6] if len(meta.get("creationDate") or "") >= 6 else "")

    toc_entries = []
    for item in doc.get_toc(simple=True):
        lvl, label, page_num = item
        if label and page_num >= 1:
            toc_entries.append({"level": int(lvl), "title": str(label).strip(), "page": int(page_num)})

    page_width = 0
    page_height = 0
    search_pages = []
    page_files = []
    thumb_files = []

    portable_doc = fitz.open() if allow_download else None

    for idx in range(page_count):
        page = doc.load_page(idx)
        rect = page.rect
        scale = PAGE_MAX_HEIGHT / max(rect.height, 1.0)
        scale = min(max(scale, 1.0), 2.5)
        pix = page.get_pixmap(matrix=fitz.Matrix(scale, scale), colorspace=fitz.csRGB, alpha=False)

        filename = f"p{idx + 1:03d}.webp"
        w, h = render_pixmap_to_webp(pix, pages_dir / filename, PAGE_MAX_HEIGHT, PAGE_WEBP_QUALITY)
        render_pixmap_to_webp(pix, thumbs_dir / filename, THUMB_MAX_HEIGHT, THUMB_WEBP_QUALITY)

        if portable_doc is not None:
            from io import BytesIO
            pdf_scale = PDF_EXPORT_DPI / 72.0
            pdf_pix = page.get_pixmap(matrix=fitz.Matrix(pdf_scale, pdf_scale), colorspace=fitz.csRGB, alpha=False)
            pdf_img = Image.frombytes("RGB", (pdf_pix.width, pdf_pix.height), pdf_pix.samples)
            buf = BytesIO()
            pdf_img.save(buf, format="JPEG", quality=PDF_JPEG_QUALITY, optimize=True)
            out_page = portable_doc.new_page(width=rect.width, height=rect.height)
            out_page.insert_image(rect, stream=buf.getvalue())

        if idx == 0:
            page_width, page_height = w, h

        page_files.append(f"{book_slug}/pages/{filename}")
        thumb_files.append(f"{book_slug}/thumbs/{filename}")

        pw = max(rect.width, 1.0)
        ph = max(rect.height, 1.0)
        words_raw = page.get_text("words")
        words = []
        tokens = []
        for x0, y0, x1, y1, word, *_ in words_raw:
            clean = str(word).strip()
            if not clean:
                continue
            tokens.append(clean)
            words.append([
                round(x0 / pw, 4),
                round(y0 / ph, 4),
                round(max(x1 - x0, 0.0) / pw, 4),
                round(max(y1 - y0, 0.0) / ph, 4),
                clean,
            ])

        search_pages.append({
            "page": idx + 1,
            "text": " ".join(tokens),
            "words": words,
        })

    doc.close()

    if portable_doc is not None:
        portable_doc.set_metadata({"title": resolved_title, "author": "Ayodele"})
        portable_doc.save(target_pdf, garbage=4, deflate=True)
        portable_doc.close()
        pdf_rel_path = f"pdfs/{target_pdf.name}"

    searchable = any(bool(p["text"]) for p in search_pages)

    book_detail = {
        "slug": book_slug,
        "title": resolved_title,
        "category": category,
        "description": description or f"Interactive {category.lower()} edition ({page_count} pages).",
        "year": resolved_year,
        "pageCount": page_count,
        "pageWidth": page_width,
        "pageHeight": page_height,
        "searchable": searchable,
        "cover": thumb_files[0],
        "coverFull": page_files[0],
        "pdf": pdf_rel_path,
        "toc": toc_entries,
        "pages": page_files,
        "thumbs": thumb_files,
    }

    (book_dir / "book.json").write_text(json.dumps(book_detail, indent=2), encoding="utf-8")
    if searchable:
        (book_dir / "search.json").write_text(json.dumps({"pages": search_pages}, separators=(",", ":")), encoding="utf-8")
    elif (book_dir / "search.json").exists():
        (book_dir / "search.json").unlink()

    return {
        "slug": book_slug,
        "title": resolved_title,
        "category": category,
        "description": book_detail["description"],
        "year": resolved_year,
        "pageCount": page_count,
        "pageWidth": page_width,
        "pageHeight": page_height,
        "cover": page_files[0],
        "thumb": thumb_files[0],
        "pdf": pdf_rel_path,
    }


def load_catalog() -> list[dict]:
    if not BOOKS_JSON.exists():
        return []
    try:
        data = json.loads(BOOKS_JSON.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except json.JSONDecodeError:
        return []


def upsert_catalog(entries: list[dict], new_entry: dict, preserve_existing: bool = True) -> list[dict]:
    for idx, existing in enumerate(entries):
        if existing.get("slug") == new_entry["slug"]:
            merged = {**new_entry}
            if preserve_existing:
                for key in ("title", "category", "description", "year"):
                    if existing.get(key):
                        merged[key] = existing[key]
            entries[idx] = merged
            return entries
    entries.append(new_entry)
    return entries


def main() -> None:
    parser = argparse.ArgumentParser(description="Build self-hosted WebP flipbooks from PDFs.")
    parser.add_argument("--pdf", type=Path, help="Specific PDF file to process.")
    parser.add_argument("--slug", help="Optional URL slug for --pdf.")
    parser.add_argument("--title", help="Optional publication title.")
    parser.add_argument("--category", default=None, help="Category badge (e.g. E-Book, Magazine, Policy Brief).")
    parser.add_argument("--description", default="", help="Short summary shown in the gallery.")
    parser.add_argument("--year", default="", help="Publication year.")
    parser.add_argument("--no-download", action="store_true", help="Do not copy/expose source PDF for download.")
    args = parser.parse_args()

    BASE_DIR.mkdir(parents=True, exist_ok=True)
    PDFS_DIR.mkdir(parents=True, exist_ok=True)

    catalog = load_catalog()

    if args.pdf:
        summary = process_pdf(
            args.pdf,
            slug=args.slug,
            title=args.title,
            category=args.category or "Magazine",
            description=args.description,
            year=args.year,
            allow_download=not args.no_download,
            copy_pdf=not args.no_download,
        )
        has_explicit_meta = any([args.title, args.category, args.description, args.year])
        catalog = upsert_catalog(catalog, summary, preserve_existing=not has_explicit_meta)
        print(f"Built '{summary['title']}' ({summary['pageCount']} pages) -> {summary['slug']}")
    else:
        pdfs = sorted(PDFS_DIR.glob("*.pdf"))
        if not pdfs:
            print(f"No PDFs found in {PDFS_DIR}. Drop .pdf files there or pass --pdf <path>.")
        for pdf_file in pdfs:
            summary = process_pdf(
                pdf_file,
                category=args.category or "Magazine",
                allow_download=not args.no_download,
                copy_pdf=False,
            )
            catalog = upsert_catalog(catalog, summary, preserve_existing=True)
            print(f"Built '{summary['title']}' ({summary['pageCount']} pages) -> {summary['slug']}")

    BOOKS_JSON.write_text(json.dumps(catalog, indent=2), encoding="utf-8")
    print(f"Catalog updated: {BOOKS_JSON} ({len(catalog)} publication(s))")


if __name__ == "__main__":
    main()
