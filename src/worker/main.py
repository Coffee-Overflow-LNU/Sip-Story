"""File Scan Worker.

Зараз: перевіряє всі EPUB у папці (python main.py <папка>) тією ж функцією, що й майбутній воркер.
Заплановано (docs/06-concurrency, сценарій 10.2): читати події FileUploaded з черги RabbitMQ
за схемою Competing Consumers (prefetch=1, ack після обробки), брати файл з MinIO
і оновлювати scan_status через Reader Service.
"""
from __future__ import annotations

import json
import logging
import sys
from dataclasses import asdict
from pathlib import Path

from epub_check import check_epub

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("file-scan-worker")


def scan_folder(folder: Path) -> list[dict]:
    results = []
    for path in sorted(folder.glob("*.epub")):
        result = check_epub(path.read_bytes())
        log.info("%s → %s %s", path.name, result.status, result.reason or "")
        results.append({"file": path.name, **asdict(result)})
    return results


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("Використання: python main.py <папка з EPUB>", file=sys.stderr)
        return 2
    results = scan_folder(Path(argv[1]))
    print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0 if all(r["status"] == "READY" for r in results) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
