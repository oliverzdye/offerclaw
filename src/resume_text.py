"""Read one account's uploaded document locally in a short-lived process."""
import subprocess
import sys
from pathlib import Path


def read_resume(path: str) -> str:
    if not path:
        return ""
    try:
        result = subprocess.run(
            [sys.executable, "-I", __file__, str(Path(path).resolve())],
            capture_output=True, timeout=8, check=True,
        )
        return result.stdout.decode("utf-8").strip()
    except (OSError, subprocess.SubprocessError, UnicodeError):
        return ""


def extract(path: Path) -> str:
    if path.stat().st_size > 10 * 1024 * 1024:
        return ""
    if path.suffix.lower() == ".pdf":
        import pymupdf
        with pymupdf.open(path) as pdf:
            if not pdf.is_pdf or pdf.needs_pass:
                return ""
            return "\n".join(pdf[i].get_text()[:12000] for i in range(min(20, len(pdf))))
    if path.suffix.lower() == ".docx":
        from zipfile import ZipFile
        from xml.etree import ElementTree
        with ZipFile(path) as doc:
            name = "word/document.xml"
            if doc.getinfo(name).file_size > 5_000_000:
                return ""
            root = ElementTree.fromstring(doc.read(name))
            return "\n".join("".join(t.text or "" for t in p.iterfind(".//{*}t"))
                             for p in root.iterfind(".//{*}p"))
    if path.suffix.lower() == ".doc" and path.read_bytes().startswith(bytes.fromhex("d0cf11e0a1b11ae1")):
        command = (["/usr/bin/textutil", "-noload", "-format", "doc", "-convert", "txt",
                    "-encoding", "UTF-8", "-stdout"] if sys.platform == "darwin" else ["antiword"])
        return subprocess.check_output([*command, str(path)], timeout=5).decode("utf-8")
    return ""


if __name__ == "__main__":
    sys.stdout.buffer.write(extract(Path(sys.argv[1]))[:60000].encode("utf-8"))
