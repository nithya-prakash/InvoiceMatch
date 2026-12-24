"""Validate the generated e-invoices with the official KoSIT validator and XRechnung rules. Needs Java 11 or newer.

Only invoices whose planted error breaks a rule of the standard itself may be rejected."""

import hashlib
import io
import json
import re
import subprocess
import tempfile
import urllib.request
import zipfile
from pathlib import Path

from pypdf import PdfReader

ROOT = Path(__file__).resolve().parent.parent
GITHUB = "https://github.com/itplr-kosit"
TOOL = (f"{GITHUB}/validator/releases/download/v1.6.3/validator-1.6.3-standalone.jar",
        "799e64befca97d4080e03608c80b85dd5a5ecc5f4ae4f35d1116ec2855b9a7c9")  # fmt: skip
RULES = (f"{GITHUB}/validator-configuration-xrechnung/releases/download/v2026-08-31/"
         "xrechnung-3.0.2-validator-configuration-2026-08-31.zip",
         "2530cd107c414511c5d0462ec10f886910395abfca820db82e83d70bf01221a8")  # fmt: skip
BREAKS_STANDARD = {"amount", "gross", "tax_id"}  # planted errors the standard's own rules forbid


def download(url: str, sha256: str) -> bytes:
    with urllib.request.urlopen(url, timeout=60) as response:  # noqa: S310 - fixed https address
        data: bytes = response.read()
    if hashlib.sha256(data).hexdigest() != sha256:
        raise SystemExit(f"Unexpected content from {url}")
    return data


def main() -> None:
    truths = [json.loads(p.read_text("utf-8")) for p in sorted((ROOT / "data/truth").glob("*.json"))]
    expected, rejected = set(), set()
    with tempfile.TemporaryDirectory() as name:
        folder = Path(name)
        (folder / "validator.jar").write_bytes(download(*TOOL))
        zipfile.ZipFile(io.BytesIO(download(*RULES))).extractall(folder / "rules")
        for truth in truths:
            if truth["channel"] in ("digital", "scan"):
                continue
            path = ROOT / "data/inbox" / truth["file"]
            xml = path.read_bytes() if path.suffix == ".xml" else PdfReader(path).attachments["factur-x.xml"][0]
            (folder / f"{path.stem}.xml").write_bytes(xml)
            if truth["planted_error"] and truth["planted_error"]["variant"] in BREAKS_STANDARD:
                expected.add(path.stem)
        files = sorted(folder.glob("*.xml"))
        subprocess.run(["java", "-jar", folder / "validator.jar", "-s", folder / "rules/scenarios.xml",  # noqa: S603, S607
                        "-r", folder / "rules", "-o", folder / "out", *files], capture_output=True)  # fmt: skip
        for file in files:
            report = (folder / "out" / f"{file.stem}-report.xml").read_text("utf-8")
            if not re.search(r"<\w+:accept\b", report):
                rejected.add(file.stem)
                print(file.stem, "rejected:", *sorted(set(re.findall(r'code="(BR[^"]*|CII[^"]*|UBL[^"]*)"', report))))
    print(f"{len(files) - len(rejected)} of {len(files)} e-invoices accepted, {len(rejected)} rejected")
    if rejected != expected:
        raise SystemExit(f"Rejected without a planted reason, or the other way round: {sorted(rejected ^ expected)}")


if __name__ == "__main__":
    main()
