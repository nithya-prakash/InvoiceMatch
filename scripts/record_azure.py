"""Record Azure answers for every PDF without embedded XML. Resumable: a file is never sent twice."""

import argparse
import json
import time
from pathlib import Path

from pypdf import PdfReader

from app.config import ROOT, load_config
from app.extract_azure import fixture, live, slim
from app.files import write_atomic
from app.ingest import load, route

RAW = ROOT / "data/azure_raw"  # git-ignored full answers, so a new mapping never needs a second request


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--max-pages", type=int, default=5, help="stop before sending more pages than this")
    limit, size = parser.parse_args().max_pages, load_config().max_file_mb
    todo, pages = [], 0
    for path in sorted((ROOT / "data/inbox").glob("*.pdf")):
        document = load(path, size)
        if route(document, size)[0] == "scan" and not fixture(document.data).exists():
            count = len(PdfReader(path).pages)
            if pages + count > limit:
                break
            todo.append(document)
            pages += count
    analyze, start = live(), time.monotonic()
    for i, document in enumerate(todo):  # one by one: the free tier takes 20 files a minute and 1 status check a second
        time.sleep(max(0.0, start + i * 3.2 - time.monotonic()))
        raw = RAW / f"{Path(document.name).stem}.json"
        if not raw.exists():
            write_atomic(raw, json.dumps(analyze(document.data), ensure_ascii=False).encode())
        content = json.dumps(slim(json.loads(raw.read_text("utf-8"))), ensure_ascii=False, indent=1)
        write_atomic(fixture(document.data), (content + "\n").encode())
    print(f"{len(todo)} files, {pages} pages in {time.monotonic() - start:.0f} s")


if __name__ == "__main__":
    main()
