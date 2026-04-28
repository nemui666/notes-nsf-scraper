"""Notes (NSF) web scraper.

Usage:
    python scraper.py [urls.txt]

- URL list file: one URL per line. Lines starting with '#' are ignored.
- Logs in once on the first page that presents the login form; subsequent
  pages reuse the same browser context (cookies persist).
- For each URL, saves HTML / text / title / screenshot / inline images
  under output/<doc_id>/.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Iterable
from urllib.parse import unquote, urlparse

from playwright.sync_api import Page, sync_playwright

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

LOGIN_USER = os.environ["NOTES_USER"]
LOGIN_PASS = os.environ["NOTES_PASS"]

OUTPUT_DIR = Path("output")
DEFAULT_URLS_FILE = Path("urls.txt")
NAV_TIMEOUT_MS = 30_000
SKIP_ICONS = True  # /icons/*.gif はレイアウト素材なのでスキップ

# 添付ファイル判定用の拡張子（大文字小文字不問）
ATTACHMENT_EXTS = [
    ".xls", ".xlsx", ".xlsm",
    ".pdf",
    ".doc", ".docx",
    ".ppt", ".pptx",
    ".csv", ".txt",
    ".zip", ".7z", ".rar",
]


def load_urls(path: Path) -> list[str]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return [ln.strip() for ln in lines if ln.strip() and not ln.strip().startswith("#")]


def extract_doc_id(url: str) -> str:
    m = re.search(r"/([0-9A-Fa-f]{24,})(?:\?|$)", url)
    if m:
        return m.group(1)
    return hashlib.md5(url.encode()).hexdigest()[:16]


def is_login_page(page: Page) -> bool:
    return page.locator('input[name="Username"]').count() > 0


def login(page: Page) -> None:
    print("  -> logging in")
    page.locator('input[name="Username"]').fill(LOGIN_USER)
    page.locator('input[name="Password"]').fill(LOGIN_PASS)
    page.get_by_role("button", name="サインイン").click()
    page.wait_for_load_state("domcontentloaded")


def ext_from_content_type(ct: str) -> str:
    ct = (ct or "").lower()
    if "gif" in ct:
        return ".gif"
    if "png" in ct:
        return ".png"
    if "jpeg" in ct or "jpg" in ct:
        return ".jpg"
    if "svg" in ct:
        return ".svg"
    if "webp" in ct:
        return ".webp"
    return ".bin"


def sanitize_filename(name: str) -> str:
    name = name.strip().replace("\\", "_").replace("/", "_")
    name = re.sub(r'[<>:"|?*\x00-\x1f]', "_", name)
    return name[:180] or "unnamed"


def sniff_extension(body: bytes) -> str:
    """マジックバイトからファイル拡張子を推定。"""
    if len(body) < 4:
        return ""
    if body.startswith(b"%PDF-"):
        return ".pdf"
    if body.startswith(b"PK\x03\x04"):
        # zip族: xlsx/docx/pptx/zip の区別は中身を見る必要があるため.zipで返す
        # （ここに到達するのは拡張子も無い稀ケースのみ）
        return ".zip"
    if body[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        return ".xls"  # OLE2 (旧Officeの.doc/.xls/.ppt 共通)
    if body[:2] == b"\xff\xd8":
        return ".jpg"
    if body[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if body[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif"
    return ""


def filename_from_response(resp, url: str) -> str:
    """Content-Disposition → URL末尾 の優先順でファイル名を決める。"""
    cd = resp.headers.get("content-disposition", "")
    # RFC 5987 filename*=UTF-8''...
    m = re.search(r"filename\*=(?:UTF-8'')?([^;]+)", cd, re.IGNORECASE)
    if m:
        return sanitize_filename(unquote(m.group(1).strip('"')))
    m = re.search(r'filename="?([^";]+)"?', cd, re.IGNORECASE)
    if m:
        return sanitize_filename(unquote(m.group(1)))
    # URL末尾から復元（$FILE/<name> 形式）
    path = urlparse(url).path
    last = path.rsplit("/", 1)[-1]
    return sanitize_filename(unquote(last)) or "unnamed"


def collect_attachment_links(page: Page) -> list[dict]:
    """ページ内の添付ファイルリンクを抽出。NSFの $FILE/ パターン + 既知拡張子。"""
    return page.evaluate(
        """
        (exts) => {
          const seen = new Set();
          const out = [];
          for (const a of document.querySelectorAll('a[href]')) {
            const href = a.href;
            if (!href || seen.has(href)) continue;
            const lower = href.toLowerCase();
            const isFileAttach = /\\/\\$file\\//i.test(href);
            const hasExt = exts.some(e => lower.includes(e));
            if (isFileAttach || hasExt) {
              seen.add(href);
              out.push({ href, text: (a.innerText || a.title || '').trim().slice(0, 80) });
            }
          }
          return out;
        }
        """,
        ATTACHMENT_EXTS,
    )


def save_attachments(page: Page, out_dir: Path) -> list[dict]:
    links = collect_attachment_links(page)
    if not links:
        return []
    files_dir = out_dir / "files"
    files_dir.mkdir(parents=True, exist_ok=True)
    manifest: list[dict] = []
    name_counter: dict[str, int] = {}
    for i, link in enumerate(links):
        url = link["href"]
        try:
            resp = page.context.request.get(url, timeout=NAV_TIMEOUT_MS)
            if not resp.ok:
                manifest.append({"url": url, "status": resp.status, "saved": None})
                continue
            fname = filename_from_response(resp, url)
            body = resp.body()
            # 拡張子が無い / .bin のような無意味な場合はマジックバイトで補完
            if "." not in fname or fname.rsplit(".", 1)[-1].lower() in ("bin", ""):
                sniffed = sniff_extension(body)
                if sniffed:
                    fname = fname + sniffed
            # 同名ファイル回避
            base_key = fname.lower()
            n = name_counter.get(base_key, 0)
            name_counter[base_key] = n + 1
            if n > 0:
                stem, dot, ext = fname.rpartition(".")
                fname = f"{stem}_{n}.{ext}" if dot else f"{fname}_{n}"
            (files_dir / fname).write_bytes(body)
            manifest.append({
                "url": url,
                "link_text": link.get("text", ""),
                "status": 200,
                "saved": fname,
                "content_type": resp.headers.get("content-type", ""),
                "size": len(body),
            })
        except Exception as e:
            manifest.append({"url": url, "error": str(e)})
    return manifest


def save_images(page: Page, out_dir: Path) -> list[dict]:
    img_dir = out_dir / "images"
    img_dir.mkdir(parents=True, exist_ok=True)
    srcs: list[str] = page.evaluate(
        "() => Array.from(document.images).map(i => i.src).filter(Boolean)"
    )
    seen: set[str] = set()
    manifest: list[dict] = []
    for i, src in enumerate(srcs):
        if src in seen:
            continue
        seen.add(src)
        if SKIP_ICONS and "/icons/" in src:
            manifest.append({"src": src, "skipped": "icon"})
            continue
        try:
            resp = page.context.request.get(src, timeout=NAV_TIMEOUT_MS)
            if not resp.ok:
                manifest.append({"src": src, "status": resp.status, "saved": None})
                continue
            ct = resp.headers.get("content-type", "")
            ext = ext_from_content_type(ct)
            h = hashlib.md5(src.encode()).hexdigest()[:8]
            fname = f"{i:03d}_{h}{ext}"
            (img_dir / fname).write_bytes(resp.body())
            manifest.append(
                {"src": src, "status": 200, "saved": fname, "content_type": ct}
            )
        except Exception as e:
            manifest.append({"src": src, "error": str(e)})
    return manifest


def scrape_one(page: Page, url: str, out_root: Path, logged_in: list[bool]) -> None:
    print(f"[{datetime.now():%H:%M:%S}] GET {url}")
    page.goto(url, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)

    # ログインフォームが出たら入力。初回はもちろん、セッション切れ時もここで再ログイン
    if is_login_page(page):
        login(page)
        logged_in[0] = True
        # ログイン後は同じURLを再取得（Notes の認証は POST 後にアプリへ戻る挙動）
        if page.url != url or is_login_page(page):
            page.goto(url, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)

    page.wait_for_load_state("networkidle", timeout=NAV_TIMEOUT_MS)

    doc_id = extract_doc_id(url)
    out_dir = out_root / doc_id
    out_dir.mkdir(parents=True, exist_ok=True)

    html = page.content()
    text: str = page.evaluate("() => document.body.innerText")
    title = page.title()

    (out_dir / "page.html").write_text(html, encoding="utf-8")
    (out_dir / "page.txt").write_text(text, encoding="utf-8")
    page.screenshot(path=str(out_dir / "screenshot.png"), full_page=True)

    images = save_images(page, out_dir)
    attachments = save_attachments(page, out_dir)

    meta = {
        "url": url,
        "final_url": page.url,
        "title": title,
        "doc_id": doc_id,
        "fetched_at": datetime.now().isoformat(timespec="seconds"),
        "text_length": len(text),
        "image_count": sum(1 for m in images if m.get("saved")),
        "attachment_count": sum(1 for m in attachments if m.get("saved")),
        "images": images,
        "attachments": attachments,
    }
    (out_dir / "meta.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(
        f"  -> {out_dir} (text={len(text)} chars, "
        f"imgs={meta['image_count']}, files={meta['attachment_count']})"
    )


def run(urls: Iterable[str]) -> None:
    OUTPUT_DIR.mkdir(exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(locale="ja-JP")
        page = context.new_page()
        page.set_default_timeout(NAV_TIMEOUT_MS)
        logged_in = [False]
        for url in urls:
            try:
                scrape_one(page, url, OUTPUT_DIR, logged_in)
            except Exception as e:
                print(f"  !! ERROR: {e}")
        context.close()
        browser.close()


def main() -> None:
    urls_file = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_URLS_FILE
    if not urls_file.exists():
        print(f"URL list not found: {urls_file}", file=sys.stderr)
        sys.exit(1)
    urls = load_urls(urls_file)
    if not urls:
        print("No URLs to process.", file=sys.stderr)
        sys.exit(1)
    print(f"Loaded {len(urls)} URL(s) from {urls_file}")
    run(urls)


if __name__ == "__main__":
    main()
