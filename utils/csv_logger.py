import csv
from datetime import datetime
from pathlib import Path
import shutil
from typing import Dict, List


class CsvLogger:
    def __init__(self, file_path: str, fieldnames: List[str]):
        self.file_path = Path(file_path)
        self.fieldnames = fieldnames
        self.file_path.parent.mkdir(parents=True, exist_ok=True)
        self.ensure_header()

    def write_row(self, row: Dict[str, object]) -> None:
        with self.file_path.open("a", newline="") as csv_file:
            writer = csv.DictWriter(csv_file, fieldnames=self.fieldnames)
            writer.writerow(row)

    def ensure_header(self) -> None:
        if self.file_path.exists() and self.file_path.stat().st_size > 0:
            with self.file_path.open("r", newline="") as csv_file:
                reader = csv.DictReader(csv_file)
                existing_header = reader.fieldnames or []
                existing_rows = list(reader)

            if existing_header == self.fieldnames:
                return

            backup_path = self.file_path.with_name(
                f"{self.file_path.stem}_before_schema_update_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
                f"{self.file_path.suffix}"
            )
            shutil.copy2(self.file_path, backup_path)

            with self.file_path.open("w", newline="") as csv_file:
                writer = csv.DictWriter(csv_file, fieldnames=self.fieldnames, extrasaction="ignore")
                writer.writeheader()
                writer.writerows(existing_rows)
            return

        with self.file_path.open("w", newline="") as csv_file:
            writer = csv.DictWriter(csv_file, fieldnames=self.fieldnames)
            writer.writeheader()


def format_float(value: float) -> str:
    return f"{value:.8f}"
