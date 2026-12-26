"""Search PDF, Markdown and text files by page. Example: doc search ./notes --any "exam 2" midterm"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile


def extract(path, cache):
    if path.suffix.lower() != ".pdf":
        return path.read_text(errors="replace", encoding="utf-8")
    if cache:
        with path.open("rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        cache.mkdir(mode=0o700, parents=True, exist_ok=True)
        target = cache / (digest + ".txt")
        if target.is_file():
            return target.read_text(encoding="utf-8")
    result = subprocess.run(["pdftotext", "-layout", "-enc", "UTF-8", str(path), "-"],
                            stdout=subprocess.PIPE, check=True, timeout=90)
    text = result.stdout.decode("utf-8", errors="replace")
    if cache:
        with tempfile.NamedTemporaryFile(dir=cache, delete=False) as tmp:
            tmp.write(result.stdout)
        os.replace(tmp.name, target)
    return text


def matches(path, text, patterns, any_term, context):
    for page, raw in enumerate(text.split("\f"), 1):
        content = " ".join(raw.split())
        hits = [p.search(content) for p in patterns]
        if not (any(hits) if any_term else all(hits)):
            continue
        first = min((m for m in hits if m), key=lambda m: m.start())
        yield dict(path=str(path), page=page, matched=[m[0] for m in hits if m],
                   excerpt=content[max(0, first.start()-context):first.end()+context])


def files(root):
    if not root.is_dir():
        yield root
        return
    def fail(error):
        raise error
    for directory, dirs, names in os.walk(root, onerror=fail):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for name in sorted(names):
            path = Path(directory) / name
            if (not name.startswith(".") and not path.is_symlink() and path.is_file()
                    and path.suffix.lower() in {".pdf", ".md", ".txt"}):
                yield path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    search = parser.add_subparsers(required=True).add_parser("search", help="recursive page search")
    search.add_argument("path", type=Path)
    search.add_argument("terms", nargs="*", help="literal phrases required on the same page")
    search.add_argument("--any", nargs="+", metavar="PHRASE")
    search.add_argument("--context", type=int, default=160, help="characters on each side")
    search.add_argument("--limit", type=int, default=25)
    search.add_argument("--all", action="store_true")
    search.add_argument("--no-cache", action="store_true")
    search.add_argument("--jsonl", action="store_true")
    search.add_argument("--fields", default="path,page,matched,excerpt")
    args = parser.parse_args()
    terms = [" ".join(t.split()) for t in (args.any or args.terms)]
    if not terms or not all(terms) or (args.any and args.terms):
        parser.error("supply search phrases or --any PHRASE ...")
    if args.limit < 1 or args.context < 0:
        parser.error("limit must be positive and context nonnegative")
    fields = [key.strip() for key in args.fields.split(",")]
    if set(fields) - {"path", "page", "matched", "excerpt"}:
        parser.error("fields available: path,page,matched,excerpt")
    patterns = [re.compile(re.escape(t), re.I) for t in terms]
    cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home()/".cache") / "homelab-doc-v1"
    rows = []
    failed = False
    try:
        for path in files(args.path.resolve()):
            if not path.is_file():
                raise OSError(f"Not a file: {path}")
            try:
                text = extract(path, None if args.no_cache else cache)
            except (OSError, subprocess.SubprocessError) as error:
                print(f"{path}: {error}", file=sys.stderr)
                failed = True
                continue
            if not text.strip() and path.suffix.lower() == ".pdf":
                print(f"{path}: no extractable text; may need OCR", file=sys.stderr)
                failed = True
            for row in matches(path, text, patterns, args.any, args.context):
                if not args.all and len(rows) == args.limit:
                    print("More hits available; use --all or raise --limit", file=sys.stderr)
                    break
                rows.append({field: row[field] for field in fields})
            else:
                continue
            break
    except OSError as error:
        print(error, file=sys.stderr)
        failed = True
    if args.jsonl:
        for row in rows:
            print(json.dumps(row, ensure_ascii=False))
    else:
        print(json.dumps(rows, ensure_ascii=False))
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
